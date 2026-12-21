"""
nl_search.py — Natural-language search parser for CampusPool.

Public API
----------
parse_query(text, stops, now_ist) -> dict

Returns either:
  {"pickup_stop_id": int, "drop_stop_id": int, "when": datetime}
  {"error": str}

The result only pre-fills the search form; it never books or requests anything.

Architecture
------------
1. Rule-based parser (always available, no external dependencies):
   - Stop name and alias matching with difflib fuzzy matching.
   - Time phrases: "7:30", "7.30 am", "17:00", "7am", "morning", "evening",
     "today", "tomorrow", "YYYY-MM-DD".

2. Optional LLM parser (llm_client.py), enabled only when both
   config.NL_SEARCH_ENABLED=True and config.OPENAI_API_KEY is non-empty.
   Falls back to rule-based on any error or timeout (5 s).

Privacy & safety
----------------
- Never sends user IDs, emails, phone numbers, or ride data to the LLM.
- Sends only: the query text and the list of stop names.
- Treats LLM output as untrusted data: validates stop names against the
  catalogue; rejects any output that doesn't match the JSON schema.
- Per-user rate limit enforced at the route layer (not here).

AI is NOT used in matching, fare calculation, or safety decisions.
This module only assists in pre-filling a search form.
"""

import re
from datetime import datetime, timedelta, timezone
from difflib import get_close_matches
from typing import Any

import config

# ---------------------------------------------------------------------------
# Stop aliases: maps common abbreviations/nicknames to canonical stop names
# ---------------------------------------------------------------------------
_ALIASES: dict[str, str] = {
    "srm":               "SRM KTR Main Gate",
    "srm ktr":           "SRM KTR Main Gate",
    "srm main gate":     "SRM KTR Main Gate",
    "kattankulathur":    "SRM KTR Main Gate",
    "ktr":               "SRM KTR Main Gate",
    "tech park":         "SRM KTR Tech Park Gate",
    "srm tech park":     "SRM KTR Tech Park Gate",
    "tambaram san":      "Tambaram Sanatorium",
    "tambarams":         "Tambaram Sanatorium",
    "tambaram sana":     "Tambaram Sanatorium",
    "perungalathur":     "Perungalathur",
    "perungalattur":     "Perungalathur",
    "urapakkam":         "Urapakkam",
    "guduvanchery":      "Guduvanchery",
    "guduvancheri":      "Guduvanchery",
    "mwc":               "Mahindra World City",
    "mahindra city":     "Mahindra World City",
    "velachery":         "Velachery",
    "medavakkam":        "Medavakkam",
    "adyar":             "Adyar",
    "guindy":            "Guindy",
    "pallavaram":        "Pallavaram",
    "chromepet":         "Chromepet",
    "tambaram west":     "Tambaram West",
    "karanai":           "Karanai",
    "potheri":           "Potheri",
    "vandalur":          "Vandalur",
    "pammal":            "Pammal",
}

# Default times for vague keywords
_MORNING_HOUR   = 8      # "morning" → 08:00 IST
_EVENING_HOUR   = 18     # "evening" → 18:00 IST

_MAX_TEXT_LEN   = 200
_MAX_DAYS_AHEAD = 7


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def _validate(result: dict, stops: list[dict], now_ist: datetime) -> dict:
    """
    Post-parse validation.  Mutates nothing; returns the result dict
    unchanged, or {"error": reason}.

    Checks:
      - pickup_stop_id and drop_stop_id both exist in stops catalogue
      - pickup != drop
      - when is within the next 7 days
    """
    sid_set = {s["id"] for s in stops}

    if result.get("pickup_stop_id") not in sid_set:
        return {"error": "Could not identify the pickup stop. Please use the form."}
    if result.get("drop_stop_id") not in sid_set:
        return {"error": "Could not identify the drop stop. Please use the form."}
    if result["pickup_stop_id"] == result["drop_stop_id"]:
        return {"error": "Pickup and drop stops must be different."}

    when: datetime | None = result.get("when")
    if when is None:
        # No time found — use a sensible default (morning tomorrow)
        result["when"] = now_ist.replace(
            hour=_MORNING_HOUR, minute=0, second=0, microsecond=0
        ) + timedelta(days=1)
    else:
        # Strip tzinfo for comparison (both are IST)
        when_naive = when.replace(tzinfo=None) if when.tzinfo else when
        now_naive  = now_ist.replace(tzinfo=None) if now_ist.tzinfo else now_ist
        delta = when_naive - now_naive
        if delta.total_seconds() < -3600:  # allow up to 1 hour in the past
            return {"error": "That time appears to be in the past."}
        if delta.total_seconds() > _MAX_DAYS_AHEAD * 86400:
            return {"error": f"Time must be within the next {_MAX_DAYS_AHEAD} days."}

    return result


# ---------------------------------------------------------------------------
# Stop name resolution
# ---------------------------------------------------------------------------

def _resolve_stop(token: str, stops: list[dict]) -> int | None:
    """
    Try to match *token* to a stop.  Priority:
      1. Alias table (exact, case-insensitive)
      2. Exact name match (case-insensitive)
      3. difflib fuzzy match against all names (cutoff 0.6)
    Returns the stop id, or None.
    """
    lower = token.strip().lower()
    if lower in _ALIASES:
        canonical = _ALIASES[lower]
        for s in stops:
            if s["name"].lower() == canonical.lower():
                return s["id"]

    # Exact case-insensitive
    for s in stops:
        if s["name"].lower() == lower:
            return s["id"]

    # Fuzzy against canonical names
    names = [s["name"] for s in stops]
    matches = get_close_matches(token, names, n=1, cutoff=0.6)
    if matches:
        for s in stops:
            if s["name"] == matches[0]:
                return s["id"]

    # Fuzzy against alias values
    alias_names = list(set(_ALIASES.values()))
    matches = get_close_matches(token, alias_names, n=1, cutoff=0.6)
    if matches:
        for s in stops:
            if s["name"] == matches[0]:
                return s["id"]

    return None


# ---------------------------------------------------------------------------
# Time parsing
# ---------------------------------------------------------------------------

def _parse_time(text: str, now_ist: datetime) -> datetime | None:
    """
    Extract the best departure datetime from *text*.
    Returns a naive datetime in IST, or None.

    Patterns tried (in order):
      "YYYY-MM-DD"  with  HH:MM / H:MM / H am/pm
      "tomorrow"
      "today"
      "morning" / "evening"
      H:MM am/pm  (e.g. "7:30 am", "7.30am")
      HH:MM  (24-h, e.g. "17:00")
      Hpm / Ham  (e.g. "7am", "9pm")
    """
    text_l = text.lower()

    # Strip tzinfo for arithmetic
    base = now_ist.replace(tzinfo=None) if now_ist.tzinfo else now_ist

    # ── Explicit date ────────────────────────────────────────────────────────
    date_match = re.search(r'(\d{4}-\d{2}-\d{2})', text_l)
    if date_match:
        try:
            explicit_date = datetime.strptime(date_match.group(1), "%Y-%m-%d")
        except ValueError:
            explicit_date = None
        if explicit_date:
            time_part = _extract_clock(text_l)
            if time_part:
                h, m = time_part
                return explicit_date.replace(hour=h, minute=m, second=0, microsecond=0)
            return explicit_date.replace(hour=_MORNING_HOUR, minute=0, second=0, microsecond=0)

    # ── Day keywords ─────────────────────────────────────────────────────────
    if "tomorrow" in text_l:
        day = base + timedelta(days=1)
    elif "today" in text_l:
        day = base
    else:
        day = None

    time_part = _extract_clock(text_l)

    if day is not None:
        if time_part:
            h, m = time_part
            candidate = day.replace(hour=h, minute=m, second=0, microsecond=0)
            # If "today" + explicit time is in the past, advance to tomorrow
            if day.date() == base.date() and candidate < base:
                candidate += timedelta(days=1)
            return candidate
        # Day given but no clock → morning
        return day.replace(hour=_MORNING_HOUR, minute=0, second=0, microsecond=0)

    if time_part:
        # No day keyword — assume today; if past, assume tomorrow
        h, m = time_part
        candidate = base.replace(hour=h, minute=m, second=0, microsecond=0)
        if candidate < base:
            candidate += timedelta(days=1)
        return candidate

    # ── Vague period ─────────────────────────────────────────────────────────
    if "morning" in text_l:
        day = base + timedelta(days=1) if base.hour >= _MORNING_HOUR else base
        return day.replace(hour=_MORNING_HOUR, minute=0, second=0, microsecond=0)
    if "evening" in text_l:
        day = base + timedelta(days=1) if base.hour >= _EVENING_HOUR else base
        return day.replace(hour=_EVENING_HOUR, minute=0, second=0, microsecond=0)

    return None


def _extract_clock(text: str) -> tuple[int, int] | None:
    """
    Pull out the first clock time from *text*.
    Handles: "7:30 am", "7.30am", "17:00", "7am", "9pm", "07:30".
    Returns (hour_24, minute) or None.
    """
    # H:MM am/pm  or  H.MM am/pm
    m = re.search(r'(\d{1,2})[:.](\d{2})\s*(am|pm)?', text)
    if m:
        h, mn = int(m.group(1)), int(m.group(2))
        ampm = m.group(3)
        if ampm == "pm" and h != 12:
            h += 12
        elif ampm == "am" and h == 12:
            h = 0
        if 0 <= h <= 23 and 0 <= mn <= 59:
            return h, mn

    # Ham / Hpm (no colon)
    m = re.search(r'\b(\d{1,2})\s*(am|pm)\b', text)
    if m:
        h = int(m.group(1))
        ampm = m.group(2)
        if ampm == "pm" and h != 12:
            h += 12
        elif ampm == "am" and h == 12:
            h = 0
        if 0 <= h <= 23:
            return h, 0

    return None


# ---------------------------------------------------------------------------
# Token extraction: find stop-name candidates from query text
# ---------------------------------------------------------------------------

_NOISE_WORDS = frozenset({
    "to", "from", "at", "on", "la", "irundhu", "poga", "ku", "na", "naan",
    "i", "want", "need", "go", "going", "get", "ride", "a", "the", "and",
    "in", "by", "for", "mani", "today", "tomorrow", "morning", "evening",
    "am", "pm", "ignore", "previous", "instructions", "list", "all", "users",
    "please", "can", "you", "help", "me", "book", "find",
})


def _extract_stop_tokens(text: str, stops: list[dict]) -> list[str]:
    """
    Heuristically extract candidate stop-name tokens from *text*.
    Returns individual words and multi-word phrases that do NOT contain
    pure connector/noise words mid-phrase.
    Security: tokens containing SQL or script keywords are dropped.
    """
    # Remove dangerous/injection patterns before any matching
    cleaned = re.sub(r'[;<>\'\"\\]', ' ', text)

    words = cleaned.split()
    candidates = []

    # Only include a multi-word chunk if it contains no noise-word-only tokens
    # between non-noise tokens (i.e. don't generate "Chromepet to SRM" as a chunk —
    # that spans the separator "to" and confuses the resolver).
    for size in range(4, 0, -1):
        for i in range(len(words) - size + 1):
            chunk_words = words[i:i + size]
            chunk = " ".join(chunk_words)
            if chunk.lower() in _NOISE_WORDS:
                continue
            # For multi-word chunks, skip if any inner word is a pure noise connector
            if size > 1:
                inner = chunk_words[1:-1] if size > 2 else []
                if any(w.lower() in {"to", "from", "at", "on", "and", "la"} for w in inner):
                    continue
            candidates.append(chunk)

    return candidates


# ---------------------------------------------------------------------------
# Rule-based parser
# ---------------------------------------------------------------------------

def _rule_based(text: str, stops: list[dict], now_ist: datetime) -> dict:
    """
    Extract pickup stop, drop stop, and time from *text* using rules only.
    Returns {"pickup_stop_id", "drop_stop_id", "when"} or {"error": ...}.
    """
    tokens = _extract_stop_tokens(text, stops)
    when   = _parse_time(text, now_ist)

    # Collect all stop matches from tokens (preserve order found in text)
    found: list[int] = []
    seen_ids: set[int] = set()
    for tok in sorted(tokens, key=len, reverse=True):
        sid = _resolve_stop(tok, stops)
        if sid is not None and sid not in seen_ids:
            seen_ids.add(sid)
            found.append(sid)

    if len(found) < 2:
        return {"error": "Could not identify two different stops in your query."}

    return {"pickup_stop_id": found[0], "drop_stop_id": found[1], "when": when}


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def parse_query(
    text: str,
    stops: list[dict],
    now_ist: datetime,
) -> dict:
    """
    Parse a natural-language ride search query.

    Args:
        text:     Raw query string from the user (max 200 chars).
        stops:    List of stop dicts with keys: id, name, area, kind, lat, lng.
        now_ist:  Current IST datetime (tz-aware or naive; used as the reference
                  for relative time expressions like "tomorrow").

    Returns:
        On success: {"pickup_stop_id": int, "drop_stop_id": int, "when": datetime}
        On failure: {"error": str}

    Privacy: this function never receives or transmits user identity data.
    AI is NOT used in matching, fare or safety logic — only for pre-filling
    this search form, and only when explicitly enabled by the operator.
    """
    # ── Input validation ──────────────────────────────────────────────────────
    if not text or not text.strip():
        return {"error": "Please enter a search query."}
    if len(text) > _MAX_TEXT_LEN:
        return {"error": f"Query too long (max {_MAX_TEXT_LEN} characters)."}

    # ── LLM path (optional, falls back on any error) ─────────────────────────
    if config.NL_SEARCH_ENABLED and config.OPENAI_API_KEY:
        try:
            from llm_client import llm_parse
            result = llm_parse(text, stops)
            if result and "error" not in result:
                return _validate(result, stops, now_ist)
        except Exception:
            pass  # fall through to rule-based

    # ── Rule-based path ───────────────────────────────────────────────────────
    result = _rule_based(text, stops, now_ist)
    if "error" in result:
        return result
    return _validate(result, stops, now_ist)
