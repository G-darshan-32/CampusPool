"""
routes/auth.py — Authentication Blueprint.

Endpoints:
    GET/POST  /register   — create account (email + reg_number)
    GET/POST  /verify-otp — submit OTP sent to email
    GET/POST  /login      — email + password login
    GET       /logout     — clear session

OTP delivery:
    MAIL_ENABLED=false (default): OTP is printed to the terminal.
    MAIL_ENABLED=true: sent via SMTP (configure MAIL_* vars in .env).

Security:
    - Passwords hashed with Werkzeug's pbkdf2:sha256.
    - OTP stored as SHA-256 hash in otp_tokens.token_hash.
    - Session uses Flask's signed cookie (SECRET_KEY).
"""

import hashlib
import hmac
import random
import smtplib
import string
from datetime import datetime, timezone, timedelta
from email.message import EmailMessage

from flask import (
    Blueprint, flash, redirect, render_template,
    request, session, url_for, current_app,
)
from werkzeug.security import generate_password_hash, check_password_hash

import config
from db import get_db

auth_bp = Blueprint("auth", __name__)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _now_utc_str() -> str:
    """Current UTC time as 'YYYY-MM-DDTHH:MM:SSZ'."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _utc_str(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _hash_otp(otp: str) -> str:
    """HMAC-SHA256(SECRET_KEY, otp) hex digest. Never stores the raw OTP."""
    return hmac.new(
        config.SECRET_KEY.encode(),
        otp.encode(),
        hashlib.sha256,
    ).hexdigest()


def _generate_otp(length: int = 6) -> str:
    """Generate a numeric OTP of the given length."""
    return "".join(random.choices(string.digits, k=length))


def _send_otp(email: str, otp: str) -> None:
    """
    Deliver the OTP.
    Dev mode (MAIL_ENABLED=false): print to terminal.
    Prod mode: send via SMTP.
    """
    if not config.MAIL_ENABLED:
        # Visible in the terminal where `python app.py` is running.
        print(f"\n[DEV] OTP for {email}: {otp}\n", flush=True)
        return

    msg = EmailMessage()
    msg["Subject"] = "CampusPool — Your verification code"
    msg["From"]    = config.MAIL_FROM
    msg["To"]      = email
    msg.set_content(
        f"Your CampusPool verification code is: {otp}\n\n"
        f"It expires in {config.OTP_EXPIRY_MINUTES} minutes.\n"
        f"Do not share this code with anyone."
    )
    with smtplib.SMTP(config.MAIL_SERVER, config.MAIL_PORT) as smtp:
        smtp.starttls()
        smtp.login(config.MAIL_USERNAME, config.MAIL_PASSWORD)
        smtp.send_message(msg)


def _create_otp_token(db, user_id: int) -> str:
    """
    Generate a new OTP, store its hash, return the raw OTP for delivery.
    Invalidates any previous unexpired tokens for this user.
    """
    # Expire existing tokens for this user so only one is valid at a time.
    db.execute(
        "UPDATE otp_tokens SET used = 1 WHERE user_id = ? AND used = 0",
        (user_id,),
    )

    otp = _generate_otp()
    token_hash = _hash_otp(otp)
    expires_at = _utc_str(
        datetime.now(timezone.utc) + timedelta(minutes=config.OTP_EXPIRY_MINUTES)
    )
    db.execute(
        "INSERT INTO otp_tokens (user_id, token_hash, expires_at) VALUES (?, ?, ?)",
        (user_id, token_hash, expires_at),
    )
    db.commit()
    return otp


def _verify_otp_token(db, user_id: int, otp_input: str) -> str | None:
    """
    Verify the submitted OTP for a user.

    Returns None on success (token marked used).
    Returns an error string on failure.
    """
    now = _now_utc_str()
    row = db.execute(
        """
        SELECT id, token_hash, attempts, expires_at, used
        FROM otp_tokens
        WHERE user_id = ? AND used = 0
        ORDER BY id DESC LIMIT 1
        """,
        (user_id,),
    ).fetchone()

    if not row:
        return "No active OTP found. Please request a new one."

    if row["expires_at"] < now:
        db.execute("UPDATE otp_tokens SET used = 1 WHERE id = ?", (row["id"],))
        db.commit()
        return "OTP has expired. Please request a new one."

    if row["attempts"] >= config.OTP_MAX_ATTEMPTS:
        return "Too many failed attempts. Please request a new OTP."

    if not hmac.compare_digest(row["token_hash"], _hash_otp(otp_input)):
        db.execute(
            "UPDATE otp_tokens SET attempts = attempts + 1 WHERE id = ?",
            (row["id"],),
        )
        db.commit()
        return "Incorrect OTP. Please try again."

    # Success — mark token as used.
    db.execute("UPDATE otp_tokens SET used = 1 WHERE id = ?", (row["id"],))
    db.commit()
    return None


# ── Routes ────────────────────────────────────────────────────────────────────

@auth_bp.route("/register", methods=["GET", "POST"])
def register():
    if "user_id" in session:
        return redirect(url_for("main.dashboard"))

    if request.method == "GET":
        return render_template("auth/register.html")

    # ── Validate inputs ───────────────────────────────────────────────────────
    name       = request.form.get("name", "").strip()
    email      = request.form.get("email", "").strip().lower()
    reg_number = request.form.get("reg_number", "").strip().upper()
    phone      = request.form.get("phone", "").strip()
    password   = request.form.get("password", "")
    confirm    = request.form.get("confirm_password", "")

    errors = []
    if not name:
        errors.append("Name is required.")
    if not email.endswith("@" + config.ALLOWED_EMAIL_DOMAIN):
        errors.append(f"Email must be a @{config.ALLOWED_EMAIL_DOMAIN} address.")
    if not reg_number:
        errors.append("Registration number is required.")
    if not phone:
        errors.append("Phone number is required.")
    if len(password) < 8:
        errors.append("Password must be at least 8 characters.")
    if password != confirm:
        errors.append("Passwords do not match.")

    if errors:
        for e in errors:
            flash(e, "error")
        return render_template("auth/register.html",
                               name=name, email=email,
                               reg_number=reg_number, phone=phone)

    db = get_db()

    # Check for duplicate email or reg_number.
    if db.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone():
        flash("An account with that email already exists.", "error")
        return render_template("auth/register.html",
                               name=name, email=email,
                               reg_number=reg_number, phone=phone)
    if db.execute("SELECT id FROM users WHERE reg_number = ?", (reg_number,)).fetchone():
        flash("That registration number is already registered.", "error")
        return render_template("auth/register.html",
                               name=name, email=email,
                               reg_number=reg_number, phone=phone)

    # Create account (is_verified=0 until OTP confirmed).
    pw_hash = generate_password_hash(password)
    cur = db.execute(
        """
        INSERT INTO users (email, reg_number, name, phone, password_hash)
        VALUES (?, ?, ?, ?, ?)
        """,
        (email, reg_number, name, phone, pw_hash),
    )
    db.commit()
    user_id = cur.lastrowid

    # Send OTP.
    otp = _create_otp_token(db, user_id)
    _send_otp(email, otp)

    # Store user_id in session for OTP verification step.
    session["pending_verify_user_id"] = user_id
    flash("Account created! Check your email (or terminal) for the OTP.", "info")
    return redirect(url_for("auth.verify_otp"))


@auth_bp.route("/verify-otp", methods=["GET", "POST"])
def verify_otp():
    user_id = session.get("pending_verify_user_id")
    if not user_id:
        return redirect(url_for("auth.login"))

    if request.method == "GET":
        return render_template("auth/otp.html")

    otp_input = request.form.get("otp", "").strip()
    db = get_db()

    error = _verify_otp_token(db, user_id, otp_input)
    if error:
        flash(error, "error")
        return render_template("auth/otp.html")

    # Mark user as verified.
    db.execute("UPDATE users SET is_verified = 1 WHERE id = ?", (user_id,))
    db.commit()

    # Move from pending to fully logged-in.
    session.pop("pending_verify_user_id", None)
    session["user_id"] = user_id
    flash("Email verified! Welcome to CampusPool.", "success")
    return redirect(url_for("main.dashboard"))


@auth_bp.route("/resend-otp", methods=["POST"])
def resend_otp():
    user_id = session.get("pending_verify_user_id")
    if not user_id:
        return redirect(url_for("auth.login"))

    db = get_db()
    user = db.execute("SELECT email FROM users WHERE id = ?", (user_id,)).fetchone()
    if not user:
        return redirect(url_for("auth.login"))

    otp = _create_otp_token(db, user_id)
    _send_otp(user["email"], otp)
    flash("A new OTP has been sent.", "info")
    return redirect(url_for("auth.verify_otp"))


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if "user_id" in session:
        return redirect(url_for("main.dashboard"))

    if request.method == "GET":
        return render_template("auth/login.html")

    email    = request.form.get("email", "").strip().lower()
    password = request.form.get("password", "")
    ip       = request.remote_addr or "unknown"

    db = get_db()

    # A7: Check login throttle — 5 failures per email+IP in 10 minutes → 10 min block
    _THROTTLE_MAX     = 5
    _THROTTLE_WINDOW  = 10   # minutes
    window_start = _utc_str(
        datetime.now(timezone.utc) - timedelta(minutes=_THROTTLE_WINDOW)
    )
    recent_failures = db.execute(
        """SELECT COUNT(*) FROM login_attempts
           WHERE email = ? AND ip_address = ? AND attempted_at >= ?""",
        (email, ip, window_start),
    ).fetchone()[0]

    if recent_failures >= _THROTTLE_MAX:
        flash(
            "Too many failed login attempts. Please try again in 10 minutes.",
            "error",
        )
        return render_template("auth/login.html", email=email)

    user = db.execute(
        "SELECT id, password_hash, is_verified, is_flagged, name FROM users WHERE email = ?",
        (email,),
    ).fetchone()

    if not user or not check_password_hash(user["password_hash"], password):
        # Record the failure
        db.execute(
            "INSERT INTO login_attempts (email, ip_address) VALUES (?, ?)",
            (email, ip),
        )
        db.commit()
        flash("Invalid email or password.", "error")
        return render_template("auth/login.html", email=email)

    if not user["is_verified"]:
        # Re-send OTP and redirect to verify.
        otp = _create_otp_token(db, user["id"])
        _send_otp(email, otp)
        session["pending_verify_user_id"] = user["id"]
        flash("Please verify your email first. A new OTP has been sent.", "warning")
        return redirect(url_for("auth.verify_otp"))

    # A3: Flagged users can still log in; restrictions are enforced per-action.
    # A banner is shown via the dashboard/template using user.is_flagged.

    session["user_id"] = user["id"]
    # Clear login failure counter on successful login (no user enumeration via absence)
    db.execute(
        "DELETE FROM login_attempts WHERE email = ? AND ip_address = ?",
        (email, ip),
    )
    db.commit()
    flash(f"Welcome back, {user['name']}!", "success")
    return redirect(url_for("main.dashboard"))


@auth_bp.route("/logout")
def logout():
    session.clear()
    flash("You have been logged out.", "info")
    return redirect(url_for("auth.login"))
