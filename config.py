"""
config.py — Application configuration.

Reads environment variables (from .env via python-dotenv if present).
All other modules import from here; nothing else reads os.environ directly.

SECRET_KEY policy
-----------------
The app ALWAYS starts, in every mode.

- If SECRET_KEY is set in the environment AND is not a known placeholder value,
  use it as-is (silent).
- Otherwise (missing, empty, or equals any placeholder) generate a random
  per-process key with secrets.token_hex(32) and print one WARNING line to
  stderr. Sessions are invalidated on restart; this is acceptable for local
  development and demo runs. For persistent sessions set SECRET_KEY in .env.

Known placeholders that are treated as "not set":
  "CHANGE_ME_IN_PRODUCTION"
  "dev-secret-change-me"

Debug mode
----------
FLASK_DEBUG defaults to OFF (0). Set FLASK_DEBUG=1 in .env or the environment
for development. It does NOT affect the key policy above.
"""

import os
import secrets
import sys
from dotenv import load_dotenv

# Load .env file if present; silently skip if not.
load_dotenv()

# ── Flask ─────────────────────────────────────────────────────────────────────
FLASK_DEBUG: bool = os.environ.get("FLASK_DEBUG", "0") == "1"

_PLACEHOLDERS = {"", "CHANGE_ME_IN_PRODUCTION", "dev-secret-change-me"}
_raw_key = os.environ.get("SECRET_KEY", "")

if _raw_key not in _PLACEHOLDERS:
    # Explicit, non-placeholder key — use it without noise.
    SECRET_KEY: str = _raw_key
else:
    # No usable key: generate a random one and warn.
    SECRET_KEY = secrets.token_hex(32)
    print(
        "[WARNING] SECRET_KEY is not set or is a placeholder. "
        "Using a random per-process key — sessions will not survive a restart. "
        "Set SECRET_KEY in .env for persistent sessions.",
        file=sys.stderr,
        flush=True,
    )

# ── Database ──────────────────────────────────────────────────────────────────
DATABASE_PATH: str = os.environ.get("DATABASE_PATH", "campuspool.db")

# ── Auth / registration ───────────────────────────────────────────────────────
ALLOWED_EMAIL_DOMAIN: str = os.environ.get("ALLOWED_EMAIL_DOMAIN", "srmist.edu.in")

# ── OTP ───────────────────────────────────────────────────────────────────────
MAIL_ENABLED: bool = os.environ.get("MAIL_ENABLED", "false").lower() == "true"
MAIL_SERVER: str   = os.environ.get("MAIL_SERVER", "")
MAIL_PORT: int     = int(os.environ.get("MAIL_PORT", "587"))
MAIL_USERNAME: str = os.environ.get("MAIL_USERNAME", "")
MAIL_PASSWORD: str = os.environ.get("MAIL_PASSWORD", "")
MAIL_FROM: str     = os.environ.get("MAIL_FROM", "noreply@srmist.edu.in")

OTP_EXPIRY_MINUTES: int = int(os.environ.get("OTP_EXPIRY_MINUTES", "10"))
OTP_MAX_ATTEMPTS: int   = int(os.environ.get("OTP_MAX_ATTEMPTS", "5"))

# ── Cancellation / reliability ────────────────────────────────────────────────
LATE_CANCEL_WINDOW_MINUTES: int = int(os.environ.get("LATE_CANCEL_WINDOW_MINUTES", "60"))
RELIABILITY_PENALTY: float      = float(os.environ.get("RELIABILITY_PENALTY", "0.1"))

AUTOFLAG_REPORT_THRESHOLD: int = int(os.environ.get("AUTOFLAG_REPORT_THRESHOLD", "3"))
AUTOFLAG_CANCEL_THRESHOLD: int = int(os.environ.get("AUTOFLAG_CANCEL_THRESHOLD", "5"))

# ── Ride publishing ───────────────────────────────────────────────────────────
RIDE_PUBLISH_DAILY_LIMIT: int = int(os.environ.get("RIDE_PUBLISH_DAILY_LIMIT", "3"))

# ── Ride code ─────────────────────────────────────────────────────────────────
RIDE_CODE_MAX_ATTEMPTS: int  = int(os.environ.get("RIDE_CODE_MAX_ATTEMPTS", "3"))
SHARE_LINK_LIFETIME_HOURS: int = int(os.environ.get("SHARE_LINK_LIFETIME_HOURS", "2"))

# ── Search ranking weights (must sum to 1.0) ─────────────────────────────────
SCORE_WEIGHTS: dict[str, float] = {
    "shared_km":   float(os.environ.get("SCORE_WEIGHT_SHARED_KM",   "0.60")),
    "time_fit":    float(os.environ.get("SCORE_WEIGHT_TIME_FIT",    "0.25")),
    "reliability": float(os.environ.get("SCORE_WEIGHT_RELIABILITY", "0.15")),
}

# ── Optional NL search ────────────────────────────────────────────────────────
NL_SEARCH_ENABLED: bool = os.environ.get("NL_SEARCH_ENABLED", "false").lower() == "true"
OPENAI_API_KEY: str     = os.environ.get("OPENAI_API_KEY", "")

# ── Inbox ranking weights (must sum to 1.0) ───────────────────────────────────
INBOX_SCORE_WEIGHTS: dict[str, float] = {
    "overlap":     float(os.environ.get("INBOX_WEIGHT_OVERLAP",     "0.75")),
    "reliability": float(os.environ.get("INBOX_WEIGHT_RELIABILITY", "0.25")),
}

# ── Road-distance factor ──────────────────────────────────────────────────────
ROAD_FACTOR: float = float(os.environ.get("ROAD_FACTOR", "1.3"))

# ── Server binding (read by app.py __main__) ──────────────────────────────────
HOST: str = os.environ.get("HOST", "127.0.0.1")
PORT: int = int(os.environ.get("PORT", "5000"))
