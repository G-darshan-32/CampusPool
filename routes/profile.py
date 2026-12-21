"""
routes/profile.py — User profile and vehicle management Blueprint.

Endpoints:
    GET/POST  /profile              — view/edit name, gender, same_gender_only
    GET/POST  /profile/emergency    — add/edit emergency contact
    GET/POST  /profile/vehicles     — list vehicles + add new vehicle
    POST      /profile/vehicles/<id>/delete — remove a vehicle
"""

import re
from flask import (
    Blueprint, flash, redirect, render_template,
    request, session, url_for,
)
from db import get_db
from routes.auth import _now_utc_str

profile_bp = Blueprint("profile", __name__)


def _login_required():
    """Return a redirect if not logged in, else None."""
    if "user_id" not in session:
        return redirect(url_for("auth.login"))
    return None


# Indian vehicle number plate: e.g. TN07BK1234, TN 07 BK 1234
_PLATE_RE = re.compile(r'^[A-Z]{2}\s?\d{2}\s?[A-Z]{1,3}\s?\d{1,4}$', re.IGNORECASE)


def _validate_plate(plate: str) -> bool:
    return bool(_PLATE_RE.match(plate.strip()))


@profile_bp.route("/profile", methods=["GET", "POST"])
def profile():
    redir = _login_required()
    if redir:
        return redir

    db = get_db()
    user = db.execute("SELECT * FROM users WHERE id = ?", (session["user_id"],)).fetchone()

    if request.method == "POST":
        name             = request.form.get("name", "").strip()
        gender           = request.form.get("gender") or None
        same_gender_only = 1 if request.form.get("same_gender_only") else 0
        phone            = request.form.get("phone", "").strip()

        errors = []
        if not name:
            errors.append("Name is required.")
        if gender and gender not in ("M", "F", "O"):
            errors.append("Invalid gender value.")
        if not phone:
            errors.append("Phone number is required.")
        # A2: same_gender_only requires gender to be set
        if same_gender_only and not gender:
            errors.append(
                "You must set your gender before enabling the same-gender-only filter."
            )

        if errors:
            for e in errors:
                flash(e, "error")
        else:
            db.execute(
                """UPDATE users SET name=?, gender=?, same_gender_only=?, phone=?
                   WHERE id=?""",
                (name, gender, same_gender_only, phone, session["user_id"]),
            )
            db.commit()
            flash("Profile updated.", "success")
            return redirect(url_for("profile.profile"))

    # Fetch vehicles for display
    vehicles = db.execute(
        "SELECT * FROM vehicles WHERE owner_id = ? ORDER BY id",
        (session["user_id"],),
    ).fetchall()

    # Fetch emergency contact
    ec = db.execute(
        "SELECT * FROM emergency_contacts WHERE user_id = ? LIMIT 1",
        (session["user_id"],),
    ).fetchone()

    return render_template("profile/profile.html", user=user, vehicles=vehicles, ec=ec)


@profile_bp.route("/profile/emergency", methods=["GET", "POST"])
def emergency_contact():
    redir = _login_required()
    if redir:
        return redir

    db = get_db()
    ec = db.execute(
        "SELECT * FROM emergency_contacts WHERE user_id = ? LIMIT 1",
        (session["user_id"],),
    ).fetchone()

    if request.method == "POST":
        name     = request.form.get("name", "").strip()
        phone    = request.form.get("phone", "").strip()
        relation = request.form.get("relation", "").strip() or None

        if not name or not phone:
            flash("Name and phone are required.", "error")
        else:
            if ec:
                db.execute(
                    "UPDATE emergency_contacts SET name=?, phone=?, relation=? WHERE id=?",
                    (name, phone, relation, ec["id"]),
                )
            else:
                db.execute(
                    "INSERT INTO emergency_contacts (user_id, name, phone, relation) VALUES (?,?,?,?)",
                    (session["user_id"], name, phone, relation),
                )
            db.commit()
            flash("Emergency contact saved.", "success")
            return redirect(url_for("profile.profile"))

    return render_template("profile/emergency.html", ec=ec)


@profile_bp.route("/profile/vehicles", methods=["GET", "POST"])
def vehicles():
    redir = _login_required()
    if redir:
        return redir

    db = get_db()

    if request.method == "POST":
        vtype    = request.form.get("type", "").strip()
        plate    = request.form.get("number_plate", "").strip().upper().replace(" ", "")
        seats    = request.form.get("seats", "").strip()
        mileage  = request.form.get("mileage_kmpl", "").strip()

        errors = []
        if vtype not in ("car", "bike"):
            errors.append("Vehicle type must be 'car' or 'bike'.")
        if not _validate_plate(plate):
            errors.append("Invalid number plate format (e.g. TN07BK1234).")
        try:
            seats_int = int(seats)
            if not (1 <= seats_int <= 6):
                raise ValueError
        except ValueError:
            errors.append("Seats must be between 1 and 6.")
            seats_int = 0
        try:
            mileage_f = float(mileage)
            if mileage_f <= 0:
                raise ValueError
        except ValueError:
            errors.append("Mileage must be a positive number.")
            mileage_f = 0.0

        # Check duplicate plate
        if not errors:
            if db.execute("SELECT id FROM vehicles WHERE number_plate = ?", (plate,)).fetchone():
                errors.append("That number plate is already registered.")

        if errors:
            for e in errors:
                flash(e, "error")
        else:
            db.execute(
                """INSERT INTO vehicles (owner_id, type, number_plate, seats, mileage_kmpl)
                   VALUES (?, ?, ?, ?, ?)""",
                (session["user_id"], vtype, plate, seats_int, mileage_f),
            )
            db.commit()
            flash("Vehicle added. Awaiting admin approval before you can publish rides.", "success")
            return redirect(url_for("profile.vehicles"))

    user_vehicles = db.execute(
        "SELECT * FROM vehicles WHERE owner_id = ? ORDER BY id",
        (session["user_id"],),
    ).fetchall()
    return render_template("profile/vehicles.html", vehicles=user_vehicles)


@profile_bp.route("/profile/vehicles/<int:vid>/delete", methods=["POST"])
def delete_vehicle(vid: int):
    redir = _login_required()
    if redir:
        return redir

    db = get_db()
    vehicle = db.execute(
        "SELECT * FROM vehicles WHERE id = ? AND owner_id = ?",
        (vid, session["user_id"]),
    ).fetchone()
    if not vehicle:
        flash("Vehicle not found.", "error")
        return redirect(url_for("profile.vehicles"))

    # Don't allow deletion if vehicle has open rides
    open_rides = db.execute(
        "SELECT id FROM rides WHERE vehicle_id = ? AND status IN ('open','in_progress')",
        (vid,),
    ).fetchone()
    if open_rides:
        flash("Cannot delete a vehicle with open or in-progress rides.", "error")
        return redirect(url_for("profile.vehicles"))

    db.execute("DELETE FROM vehicles WHERE id = ?", (vid,))
    db.commit()
    flash("Vehicle removed.", "success")
    return redirect(url_for("profile.vehicles"))
