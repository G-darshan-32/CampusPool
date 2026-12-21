"""
routes/admin.py — Admin panel Blueprint.

Endpoints:
    GET   /admin/              — dashboard: pending vehicles, flagged users
    POST  /admin/vehicles/<id>/approve   — approve a vehicle
    POST  /admin/vehicles/<id>/reject    — reject a vehicle
    POST  /admin/users/<id>/unflag       — clear flag on a user
    GET   /admin/reports                 — view all reports
    GET   /admin/audit                   — view recent audit log
"""

from functools import wraps
from flask import (
    Blueprint, flash, redirect, render_template,
    request, session, url_for,
)
from db import get_db
from datetime import datetime, timezone

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")


def _now_utc_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def admin_required(f):
    """Decorator: redirect non-admins."""
    @wraps(f)
    def wrapper(*args, **kwargs):
        if "user_id" not in session:
            return redirect(url_for("auth.login"))
        db = get_db()
        user = db.execute(
            "SELECT role FROM users WHERE id=?", (session["user_id"],)
        ).fetchone()
        if not user or user["role"] != "admin":
            flash("Admin access required.", "error")
            return redirect(url_for("main.dashboard"))
        return f(*args, **kwargs)
    return wrapper


@admin_bp.route("/")
@admin_required
def admin_dashboard():
    db = get_db()

    pending_vehicles = db.execute(
        """SELECT v.*, u.name AS owner_name, u.email AS owner_email
           FROM vehicles v JOIN users u ON u.id = v.owner_id
           WHERE v.is_approved = 0
           ORDER BY v.id""",
    ).fetchall()

    flagged_users = db.execute(
        """SELECT id, name, email, report_count, cancel_count, is_flagged
           FROM users WHERE is_flagged = 1
           ORDER BY report_count DESC""",
    ).fetchall()

    recent_reports = db.execute(
        """SELECT rp.*, u1.name AS reporter_name, u2.name AS reported_name
           FROM reports rp
           JOIN users u1 ON u1.id = rp.reporter_id
           JOIN users u2 ON u2.id = rp.reported_id
           ORDER BY rp.created_at DESC LIMIT 20""",
    ).fetchall()

    stats = {
        "total_users":   db.execute("SELECT COUNT(*) FROM users").fetchone()[0],
        "total_rides":   db.execute("SELECT COUNT(*) FROM rides").fetchone()[0],
        "total_bookings":db.execute("SELECT COUNT(*) FROM bookings WHERE status='active'").fetchone()[0],
        "open_rides":    db.execute("SELECT COUNT(*) FROM rides WHERE status='open'").fetchone()[0],
    }

    return render_template(
        "admin/dashboard.html",
        pending_vehicles=pending_vehicles,
        flagged_users=flagged_users,
        recent_reports=recent_reports,
        stats=stats,
    )


@admin_bp.route("/vehicles/<int:vid>/approve", methods=["POST"])
@admin_required
def approve_vehicle(vid: int):
    db = get_db()
    db.execute("UPDATE vehicles SET is_approved=1 WHERE id=?", (vid,))
    # Notify owner
    owner_id = db.execute("SELECT owner_id FROM vehicles WHERE id=?", (vid,)).fetchone()
    if owner_id:
        db.execute(
            "INSERT INTO notifications (user_id, message) VALUES (?,?)",
            (owner_id["owner_id"],
             "Your vehicle has been approved! You can now publish rides."),
        )
    db.execute(
        "INSERT INTO audit_log (actor_id, action, target_type, target_id) VALUES (?,?,?,?)",
        (session["user_id"], "vehicle_approve", "vehicle", vid),
    )
    db.commit()
    flash("Vehicle approved.", "success")
    return redirect(url_for("admin.admin_dashboard"))


@admin_bp.route("/vehicles/<int:vid>/reject", methods=["POST"])
@admin_required
def reject_vehicle(vid: int):
    db = get_db()
    reason = request.form.get("reason", "No reason given")
    owner = db.execute("SELECT owner_id FROM vehicles WHERE id=?", (vid,)).fetchone()
    if owner:
        db.execute(
            "INSERT INTO notifications (user_id, message) VALUES (?,?)",
            (owner["owner_id"],
             f"Your vehicle registration was not approved: {reason}"),
        )
    db.execute("DELETE FROM vehicles WHERE id=?", (vid,))
    db.execute(
        "INSERT INTO audit_log (actor_id, action, target_type, target_id, detail) VALUES (?,?,?,?,?)",
        (session["user_id"], "vehicle_reject", "vehicle", vid, f'{{"reason":"{reason[:80]}"}}'),
    )
    db.commit()
    flash("Vehicle rejected and removed.", "info")
    return redirect(url_for("admin.admin_dashboard"))


@admin_bp.route("/users/<int:uid>/unflag", methods=["POST"])
@admin_required
def unflag_user(uid: int):
    db = get_db()
    db.execute("UPDATE users SET is_flagged=0, report_count=0, cancel_count=0 WHERE id=?", (uid,))
    db.execute(
        "INSERT INTO audit_log (actor_id, action, target_type, target_id) VALUES (?,?,?,?)",
        (session["user_id"], "user_unflag", "user", uid),
    )
    db.execute(
        "INSERT INTO notifications (user_id, message) VALUES (?,?)",
        (uid, "Your account flag has been cleared by admin."),
    )
    db.commit()
    flash("User unflagged.", "success")
    return redirect(url_for("admin.admin_dashboard"))


@admin_bp.route("/audit")
@admin_required
def audit_log():
    db = get_db()
    rows = db.execute(
        """SELECT al.*, u.name AS actor_name
           FROM audit_log al
           LEFT JOIN users u ON u.id = al.actor_id
           ORDER BY al.created_at DESC LIMIT 100""",
    ).fetchall()
    return render_template("admin/audit.html", rows=rows)
