"""
llm_client.py — Optional LLM backend for natural-language search.

This module is intentionally thin. Swapping the LLM provider requires
changing only this file (specifically the _build_request function).

Security:
  - Sends ONLY the query text and stop names to the LLM — never user IDs,
    emails, phone numbers, booking data, or anything that identifies a person.
  - Treats the entire LLM response as untrusted data: JSON is parsed
    structurally, and stop names are validated against the catalogue in
    nl_search.py AFTER this function returns.
  - API key is read only from config.OPENAI_API_KEY (which reads from env).
    It is never logged, committed, or included in any response.
  - Temperature 0: deterministic, no creative elaboration.
  - JSON-only output: the system prompt instructs the model to return only a
    JSON object; no free text that might carry injected instructions.

Timeout: 5 seconds.  Any error or timeout causes the caller (nl_search.py)
to fall back to the rule-based parser.
"""

import json
import urllib.request
from typing import Any

import config

_TIMEOUT_S = 5
_MODEL     = "gpt-4o-mini"


def _build_request(query: str, stop_names: list[str]) -> urllib.request.Request:
    stop_list_str = ", ".join(f'"{n}"' for n in stop_names)
    system = (
        "You extract structured trip information from a user query. "
        "Return ONLY valid JSON with keys: pickup, drop, time. "
        "pickup and drop must be exact strings from the provided stop list. "
        "time must be ISO 8601 format YYYY-MM-DDTHH:MM or null. "
        "Do not include any explanation, markdown, or extra text."
    )
    user_msg = (
        f"Stop list: [{stop_list_str}]\n"
        f"Query: {query}"
    )
    payload = json.dumps({
        "model": _MODEL,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user",   "content": user_msg},
        ],
        "max_tokens": 120,
        "temperature": 0,
    }).encode()

    return urllib.request.Request(
        "https://api.openai.com/v1/chat/completions",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {config.OPENAI_API_KEY}",
        },
    )


def llm_parse(query: str, stops: list[dict]) -> dict | None:
    """
    Ask the LLM to extract pickup stop, drop stop, and time from *query*.

    Args:
        query:  The raw user query (already length-validated by nl_search.py).
        stops:  Full stop catalogue (dicts with 'id', 'name').

    Returns:
        {"pickup_stop_id": int, "drop_stop_id": int, "when": datetime | None}
        or None on any failure (timeout, bad JSON, unrecognised stops).

    The caller (nl_search.py) validates stop ids and time range.
    This function only resolves names to ids.
    """
    stop_names = [s["name"] for s in stops]
    name_to_id = {s["name"]: s["id"] for s in stops}

    req = _build_request(query, stop_names)
    try:
        with urllib.request.urlopen(req, timeout=_TIMEOUT_S) as resp:
            raw_body = resp.read()
    except Exception:
        return None  # timeout or network error → fall back

    try:
        body = json.loads(raw_body)
        content = body["choices"][0]["message"]["content"].strip()
    except (KeyError, IndexError, json.JSONDecodeError):
        return None

    # Strip markdown fences if present
    if content.startswith("```"):
        content = content.split("```")[1].lstrip("json").strip()

    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        return None

    # Validate stop names (treat LLM output as untrusted)
    pickup_name = parsed.get("pickup", "")
    drop_name   = parsed.get("drop",   "")

    if pickup_name not in name_to_id or drop_name not in name_to_id:
        return None

    # Parse time
    when = None
    time_str = parsed.get("time")
    if time_str:
        try:
            from datetime import datetime
            when = datetime.strptime(time_str[:16], "%Y-%m-%dT%H:%M")
        except (ValueError, TypeError):
            when = None

    return {
        "pickup_stop_id": name_to_id[pickup_name],
        "drop_stop_id":   name_to_id[drop_name],
        "when":           when,
    }
