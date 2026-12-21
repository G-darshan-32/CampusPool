"""
routes/safety.py — SOS, report, block Blueprint.

Endpoints:
    GET/POST  /safety/sos/<ride_id>          — trigger SOS for a ride
    POST      /safety/report/<reported_id>   — report a user
    POST      /safety/block/<blocked_id>     — block a user
"""

from datetime import datetime, timezone

from flask import (
    Blueprint, flash, redirect, render_template,
    request, session, url_for,
)
from db import get_db

safety_bp = Blueprint("safety", __name__, url_prefix="/safety")


def _now_utc_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _login_required():
    if "user_id" not in session:
        return redirect(url_for("auth.login"))
    return None


@safety_bp.route("/sos/<int:ride_id>", methods=["GET", "POST"])
def sos(ride_id: int):
    redir = _login_required()
    if redir:
        return redir

    db = get_db()
    uid = session["user_id"]

    ride = db.execute(
        """SELECT r.*, u.name AS driver_name, u.phone AS driver_phone
           FROM rides r JOIN users u ON u.id = r.driver_id
           WHERE r.id = ?""",
        (ride_id,),
    ).fetchone()

    if not ride:
        flash("Ride not found.", "error")
        return redirect(url_for("main.dashboard"))

    # SOS is disabled once a ride is completed
    if ride["status"] == "completed":
        flash("SOS is not available for completed rides.", "info")
        return redirect(url_for("main.dashboard"))

    # Confirm user is the driver or an accepted passenger on this ride
    is_participant = (
        ride["driver_id"] == uid
        or db.execute(
            "SELECT 1 FROM bookings WHERE ride_id=? AND passenger_id=? AND status='active'",
            (ride_id, uid),
        ).fetchone()
    )
    if not is_participant:
        flash("You are not a participant on this ride.", "error")
        return redirect(url_for("main.dashboard"))

    ec = db.execute(
        "SELECT * FROM emergency_contacts WHERE user_id = ? LIMIT 1", (uid,)
    ).fetchone()

    if request.method == "POST":
        notes = request.form.get("notes", "").strip()
        now = _now_utc_str()

        db.execute(
            "INSERT INTO sos_events (user_id, ride_id, notes) VALUES (?,?,?)",
            (uid, ride_id, notes or None),
        )
        db.execute(
            """INSERT INTO audit_log (actor_id, action, target_type, target_id, detail)
               VALUES (?, 'sos_trigger', 'ride', ?, ?)""",
            (uid, ride_id, f'{{"notes":"{notes}"}}'),
        )
        db.commit()
        flash("🆘 SOS logged. Stay safe — share the ride details with someone you trust.", "error")
        # Re-render page with ride + emergency contact info visible
        return render_template(
            "safety/sos.html",
            ride=ride, ec=ec, triggered=True,
        )

    return render_template("safety/sos.html", ride=ride, ec=ec, triggered=False)


@safety_bp.route("/report/<int:reported_id>", methods=["GET", "POST"])
def report_user(reported_id: int):
    redir = _login_required()
    if redir:
        return redir

    uid = session["user_id"]
    if reported_id == uid:
        flash("You cannot report yourself.", "error")
        return redirect(url_for("main.dashboard"))

    db = get_db()
    reported = db.execute("SELECT name FROM users WHERE id=?", (reported_id,)).fetchone()
    if not reported:
        flash("User not found.", "error")
        return redirect(url_for("main.dashboard"))

    if request.method == "POST":
        reason  = request.form.get("reason", "").strip()
        ride_id = request.form.get("ride_id", type=int)
        if not reason:
            flash("Please describe the issue.", "error")
            return render_template("safety/report.html", reported=reported,
                                   reported_id=reported_id)

        db.execute(
            "INSERT INTO reports (reporter_id, reported_id, ride_id, reason) VALUES (?,?,?,?)",
            (uid, reported_id, ride_id, reason),
        )
        # Increment report_count on reported user
        db.execute(
            "UPDATE users SET report_count = report_count + 1 WHERE id=?", (reported_id,)
        )
        # A3: Auto-flag only when DISTINCT reporters reach the threshold.
        import config
        distinct_reporters = db.execute(
            "SELECT COUNT(DISTINCT reporter_id) FROM reports WHERE reported_id=?",
            (reported_id,),
        ).fetchone()[0]
        db.execute(
            "UPDATE users SET report_count = ? WHERE id=?",
            (distinct_reporters, reported_id),
        )
        if distinct_reporters >= config.AUTOFLAG_REPORT_THRESHOLD:
            db.execute("UPDATE users SET is_flagged=1 WHERE id=?", (reported_id,))

        db.execute(
            """INSERT INTO audit_log (actor_id, action, target_type, target_id, detail)
               VALUES (?, 'report_user', 'user', ?, ?)""",
            (uid, reported_id, f'{{"reason":"{reason[:80]}"}}'),
        )
        db.commit()
        flash(f"Report submitted against {reported['name']}. Admin will review.", "info")
        return redirect(url_for("main.dashboard"))

    return render_template("safety/report.html", reported=reported, reported_id=reported_id)


@safety_bp.route("/block/<int:blocked_id>", methods=["POST"])
def block_user(blocked_id: int):
    redir = _login_required()
    if redir:
        return redir

    uid = session["user_id"]
    if blocked_id == uid:
        flash("You cannot block yourself.", "error")
        return redirect(url_for("main.dashboard"))

    db = get_db()
    # INSERT OR IGNORE respects the UNIQUE constraint
    db.execute(
        "INSERT OR IGNORE INTO blocks (blocker_id, blocked_id) VALUES (?,?)",
        (uid, blocked_id),
    )
    name = db.execute("SELECT name FROM users WHERE id=?", (blocked_id,)).fetchone()
    db.commit()
    flash(f"{name['name'] if name else 'User'} blocked. They will no longer appear in your searches.", "info")
    return redirect(request.referrer or url_for("main.dashboard"))
