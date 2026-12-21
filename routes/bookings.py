"""
routes/bookings.py — Driver request inbox, accept/reject, auto-fill, cancellations, completion.

Endpoints:
    GET       /rides/<id>/requests       — driver inbox (ranked, with Recommended badge)
    POST      /rides/<id>/requests/<req_id>/accept  — accept one request
    POST      /rides/<id>/requests/<req_id>/reject  — reject one request
    POST      /rides/<id>/autofill       — greedy auto-fill
    POST      /rides/<id>/complete       — driver marks ride as completed (A1)
    GET       /my-bookings               — passenger: all bookings + requests
    POST      /bookings/<id>/cancel      — cancel a booking (passenger or driver)
    POST      /rides/<id>/cancel         — driver cancels whole ride
    GET       /share/<token>             — public share-trip view (no login needed)
    GET       /rides/<id>/enter-code     — driver confirms boarding via 4-digit code
"""

import os
import secrets
from datetime import datetime, timezone, timedelta

from flask import (
    Blueprint, flash, redirect, render_template,
    request, session, url_for, abort,
)

import config
from db import get_db
from allocation import can_book, greedy_autofill
from matching import rank_requests
from fare import fare_breakdown

bookings_bp = Blueprint("bookings", __name__)


def _login_required():
    if "user_id" not in session:
        return redirect(url_for("auth.login"))
    return None


def _now_utc_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _utc_str(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _get_ride_stops(db, ride_id: int) -> list:
    return db.execute(
        """SELECT rs.stop_order, rs.cumulative_km, rs.stop_id,
                  s.name AS stop_name
           FROM ride_stops rs JOIN stops s ON s.id = rs.stop_id
           WHERE rs.ride_id = ?
           ORDER BY rs.stop_order""",
        (ride_id,),
    ).fetchall()


def _get_active_bookings(db, ride_id: int) -> list:
    return db.execute(
        "SELECT pickup_index, drop_index FROM bookings WHERE ride_id = ? AND status = 'active'",
        (ride_id,),
    ).fetchall()


def _make_booking(db, request_row, ride_row) -> dict:
    """
    Create a booking row from an accepted request.
    Returns the new booking's id.
    Uses BEGIN IMMEDIATE to prevent concurrent overbooking (DECISIONS.md).
    Caller must already be inside a transaction; this function does NOT commit.
    """
    ride_code    = f"{secrets.randbelow(10000):04d}"
    share_token  = secrets.token_hex(24)
    # Share link expires at departure + SHARE_LINK_LIFETIME_HOURS
    dep_dt = datetime.fromisoformat(ride_row["departure_time"].replace("Z", "+00:00"))
    expires_dt = dep_dt + timedelta(hours=config.SHARE_LINK_LIFETIME_HOURS)
    share_expires_at = _utc_str(expires_dt)

    # Compute fare estimate
    ride_stops = _get_ride_stops(db, ride_row["id"])
    active_bks = _get_active_bookings(db, ride_row["id"])
    pax_list = [
        {"passenger_id": f"existing_{b['pickup_index']}_{b['drop_index']}",
         "pickup_index": b["pickup_index"],
         "drop_index":   b["drop_index"]}
        for b in active_bks
    ] + [{
        "passenger_id": "new",
        "pickup_index": request_row["pickup_index"],
        "drop_index":   request_row["drop_index"],
    }]
    fare_bd = fare_breakdown(
        ride_stops=[{"stop_order": s["stop_order"], "cumulative_km": s["cumulative_km"]}
                     for s in ride_stops],
        passengers=pax_list,
        fuel_price_per_l=ride_row["fuel_price_per_l"],
        mileage_kmpl=db.execute(
            "SELECT mileage_kmpl FROM vehicles WHERE id = ?", (ride_row["vehicle_id"],)
        ).fetchone()["mileage_kmpl"],
    )
    fare_est = round(fare_bd["passenger_fares"].get("new", 0.0))

    cur = db.execute(
        """INSERT INTO bookings
               (request_id, ride_id, passenger_id, pickup_index, drop_index,
                ride_code, share_token, share_expires_at, fare_estimate)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            request_row["id"],
            ride_row["id"],
            request_row["passenger_id"],
            request_row["pickup_index"],
            request_row["drop_index"],
            ride_code,
            share_token,
            share_expires_at,
            fare_est,
        ),
    )
    return cur.lastrowid


# ── Driver inbox ──────────────────────────────────────────────────────────────

@bookings_bp.route("/rides/<int:ride_id>/requests")
def request_inbox(ride_id: int):
    redir = _login_required()
    if redir:
        return redir

    db = get_db()
    ride = db.execute("SELECT * FROM rides WHERE id = ?", (ride_id,)).fetchone()
    if not ride or ride["driver_id"] != session["user_id"]:
        flash("Not found or not your ride.", "error")
        return redirect(url_for("main.dashboard"))

    pending_rows = db.execute(
        """SELECT rr.*, u.name AS passenger_name, u.gender AS passenger_gender,
                  u.reliability_score AS pax_reliability,
                  s1.name AS pickup_name, s2.name AS drop_name
           FROM ride_requests rr
           JOIN users u  ON u.id  = rr.passenger_id
           JOIN stops s1 ON s1.id = rr.pickup_stop_id
           JOIN stops s2 ON s2.id = rr.drop_stop_id
           WHERE rr.ride_id = ? AND rr.status = 'pending'
           ORDER BY rr.created_at""",
        (ride_id,),
    ).fetchall()

    # Compute inbox score at read time (A4 / Item 3: not stored).
    # score = 0.75 * overlap_ratio + 0.25 * passenger_reliability
    from matching import score_inbox_request, segment_overlap_km, route_total_km
    ride_stops_for_score = _get_ride_stops(db, ride_id)
    r_km = route_total_km(ride_stops_for_score) if ride_stops_for_score else 1.0

    pending_dicts = []
    for row in pending_rows:
        d = dict(row)
        overlap = segment_overlap_km(
            ride_stops_for_score, row["pickup_index"], row["drop_index"]
        ) if ride_stops_for_score else 0.0
        d["score"] = round(
            score_inbox_request(overlap, r_km, row["pax_reliability"]), 4
        )
        pending_dicts.append(d)

    # Sort by computed score descending, tie-break by created_at ascending
    pending_dicts.sort(key=lambda r: (-r["score"], r["created_at"]))

    # Tag the top-scoring pending request as "Recommended"
    if pending_dicts:
        pending_dicts[0]["recommended"] = True

    accepted = db.execute(
        """SELECT rr.*, u.name AS passenger_name,
                  s1.name AS pickup_name, s2.name AS drop_name,
                  b.ride_code, b.fare_estimate
           FROM ride_requests rr
           JOIN users u    ON u.id    = rr.passenger_id
           JOIN stops s1   ON s1.id   = rr.pickup_stop_id
           JOIN stops s2   ON s2.id   = rr.drop_stop_id
           LEFT JOIN bookings b ON b.request_id = rr.id
           WHERE rr.ride_id = ? AND rr.status = 'accepted'
           ORDER BY rr.created_at""",
        (ride_id,),
    ).fetchall()

    active_bookings = _get_active_bookings(db, ride_id)
    ride_stops = _get_ride_stops(db, ride_id)

    return render_template(
        "bookings/inbox.html",
        ride=ride,
        pending=pending_dicts,
        accepted=list(accepted),
        active_bookings=active_bookings,
        ride_stops=ride_stops,
        total_seats=ride["total_seats"],
    )


# ── Accept one request ────────────────────────────────────────────────────────

@bookings_bp.route("/rides/<int:ride_id>/requests/<int:req_id>/accept", methods=["POST"])
def accept_request(ride_id: int, req_id: int):
    redir = _login_required()
    if redir:
        return redir

    db = get_db()

    # BEGIN IMMEDIATE: acquire write lock upfront to prevent concurrent overbooking.
    db.execute("BEGIN IMMEDIATE")

    ride = db.execute("SELECT * FROM rides WHERE id = ?", (ride_id,)).fetchone()
    if not ride or ride["driver_id"] != session["user_id"]:
        db.execute("ROLLBACK")
        flash("Not your ride.", "error")
        return redirect(url_for("main.dashboard"))

    # A3: Flagged drivers cannot accept requests
    driver_flagged = db.execute(
        "SELECT is_flagged FROM users WHERE id = ?", (session["user_id"],)
    ).fetchone()
    if driver_flagged and driver_flagged["is_flagged"]:
        db.execute("ROLLBACK")
        flash(
            "Your account has been flagged. You cannot accept requests until an admin "
            "reviews your account.",
            "error",
        )
        return redirect(url_for("bookings.request_inbox", ride_id=ride_id))

    req = db.execute(
        "SELECT * FROM ride_requests WHERE id = ? AND ride_id = ? AND status = 'pending'",
        (req_id, ride_id),
    ).fetchone()
    if not req:
        db.execute("ROLLBACK")
        flash("Request not found or already processed.", "warning")
        return redirect(url_for("bookings.request_inbox", ride_id=ride_id))

    # Re-check segment capacity inside the transaction.
    active_bks = _get_active_bookings(db, ride_id)
    if not can_book(active_bks, ride["total_seats"], req["pickup_index"], req["drop_index"]):
        db.execute("ROLLBACK")
        flash("No seats available on that segment (someone else was just accepted).", "error")
        return redirect(url_for("bookings.request_inbox", ride_id=ride_id))

    # Accept
    db.execute("UPDATE ride_requests SET status = 'accepted' WHERE id = ?", (req_id,))
    _make_booking(db, req, ride)

    # Notify passenger
    pax_name = db.execute("SELECT name FROM users WHERE id = ?",
                           (session["user_id"],)).fetchone()["name"]
    db.execute(
        "INSERT INTO notifications (user_id, message) VALUES (?, ?)",
        (req["passenger_id"],
         f"Your ride request was accepted! Check 'My Bookings' for your ride code."),
    )
    # Audit log
    db.execute(
        """INSERT INTO audit_log (actor_id, action, target_type, target_id)
           VALUES (?, 'booking_accept', 'ride_request', ?)""",
        (session["user_id"], req_id),
    )
    db.execute("COMMIT")
    flash("Request accepted.", "success")
    return redirect(url_for("bookings.request_inbox", ride_id=ride_id))


# ── Reject one request ────────────────────────────────────────────────────────

@bookings_bp.route("/rides/<int:ride_id>/requests/<int:req_id>/reject", methods=["POST"])
def reject_request(ride_id: int, req_id: int):
    redir = _login_required()
    if redir:
        return redir

    db = get_db()
    ride = db.execute("SELECT * FROM rides WHERE id = ?", (ride_id,)).fetchone()
    if not ride or ride["driver_id"] != session["user_id"]:
        flash("Not your ride.", "error")
        return redirect(url_for("main.dashboard"))

    req = db.execute(
        "SELECT * FROM ride_requests WHERE id = ? AND ride_id = ? AND status = 'pending'",
        (req_id, ride_id),
    ).fetchone()
    if not req:
        flash("Request not found.", "warning")
        return redirect(url_for("bookings.request_inbox", ride_id=ride_id))

    db.execute("UPDATE ride_requests SET status = 'rejected' WHERE id = ?", (req_id,))
    db.execute(
        "INSERT INTO notifications (user_id, message) VALUES (?, ?)",
        (req["passenger_id"],
         "Your ride request was not accepted this time. Try searching for other rides."),
    )
    db.commit()
    flash("Request rejected.", "info")
    return redirect(url_for("bookings.request_inbox", ride_id=ride_id))


# ── Auto-fill ─────────────────────────────────────────────────────────────────

@bookings_bp.route("/rides/<int:ride_id>/autofill", methods=["POST"])
def autofill(ride_id: int):
    """
    Greedy auto-fill: walk ranked pending requests and accept each one whose
    segments still have capacity.  This is a heuristic — see DECISIONS.md.
    """
    redir = _login_required()
    if redir:
        return redir

    db = get_db()

    db.execute("BEGIN IMMEDIATE")

    ride = db.execute("SELECT * FROM rides WHERE id = ?", (ride_id,)).fetchone()
    if not ride or ride["driver_id"] != session["user_id"]:
        db.execute("ROLLBACK")
        flash("Not your ride.", "error")
        return redirect(url_for("main.dashboard"))

    pending_rows = db.execute(
        """SELECT rr.*, u.reliability_score AS pax_reliability
           FROM ride_requests rr
           JOIN users u ON u.id = rr.passenger_id
           WHERE rr.ride_id = ? AND rr.status = 'pending'
           ORDER BY rr.created_at""",
        (ride_id,),
    ).fetchall()

    if not pending_rows:
        db.execute("ROLLBACK")
        flash("No pending requests to fill.", "info")
        return redirect(url_for("bookings.request_inbox", ride_id=ride_id))

    active_bks = _get_active_bookings(db, ride_id)

    # Compute inbox score at read time before passing to greedy_autofill
    from matching import score_inbox_request, segment_overlap_km, route_total_km
    ride_stops_af = _get_ride_stops(db, ride_id)
    r_km_af = route_total_km(ride_stops_af) if ride_stops_af else 1.0
    pending_dicts = []
    for row in pending_rows:
        d = dict(row)
        ov = segment_overlap_km(
            ride_stops_af, row["pickup_index"], row["drop_index"]
        ) if ride_stops_af else 0.0
        d["score"] = round(score_inbox_request(ov, r_km_af, row["pax_reliability"]), 4)
        pending_dicts.append(d)

    accepted_list, rejected_list = greedy_autofill(
        pending_dicts, active_bks, ride["total_seats"]
    )

    for req in accepted_list:
        db.execute("UPDATE ride_requests SET status = 'accepted' WHERE id = ?", (req["id"],))
        req_row = db.execute("SELECT * FROM ride_requests WHERE id = ?", (req["id"],)).fetchone()
        _make_booking(db, req_row, ride)
        db.execute(
            "INSERT INTO notifications (user_id, message) VALUES (?, ?)",
            (req["passenger_id"],
             "Your ride request was accepted (auto-fill)! Check 'My Bookings'."),
        )

    for req in rejected_list:
        db.execute("UPDATE ride_requests SET status = 'rejected' WHERE id = ?", (req["id"],))
        db.execute(
            "INSERT INTO notifications (user_id, message) VALUES (?, ?)",
            (req["passenger_id"],
             "Your ride request could not be accommodated (no seats on your segment)."),
        )

    db.execute(
        """INSERT INTO audit_log (actor_id, action, target_type, target_id, detail)
           VALUES (?, 'autofill', 'ride', ?, ?)""",
        (session["user_id"], ride_id,
         f'{{"accepted":{len(accepted_list)},"rejected":{len(rejected_list)}}}'),
    )
    db.execute("COMMIT")
    flash(f"Auto-fill complete: {len(accepted_list)} accepted, {len(rejected_list)} rejected.", "success")
    return redirect(url_for("bookings.request_inbox", ride_id=ride_id))


# ── Ride code entry (driver confirms passenger boarded) ───────────────────────

@bookings_bp.route("/rides/<int:ride_id>/enter-code", methods=["GET", "POST"])
def enter_code(ride_id: int):
    """
    Driver enters the 4-digit ride code shown to their passenger.
    On success: sets boarded_at, marks ride in_progress if first boarding.
    Locks after RIDE_CODE_MAX_ATTEMPTS failures.
    """
    redir = _login_required()
    if redir:
        return redir

    db = get_db()
    ride = db.execute("SELECT * FROM rides WHERE id=?", (ride_id,)).fetchone()
    if not ride or ride["driver_id"] != session["user_id"]:
        flash("Not your ride.", "error")
        return redirect(url_for("main.dashboard"))

    # Find accepted bookings not yet boarded
    pending_board = db.execute(
        """SELECT b.*, u.name AS pax_name
           FROM bookings b JOIN users u ON u.id = b.passenger_id
           WHERE b.ride_id=? AND b.status='active' AND b.boarded_at IS NULL""",
        (ride_id,),
    ).fetchall()

    if request.method == "GET":
        return render_template("bookings/enter_code.html",
                               ride=ride, pending_board=pending_board)

    booking_id = request.form.get("booking_id", type=int)
    code_input  = request.form.get("code", "").strip()

    bk = db.execute("SELECT * FROM bookings WHERE id=? AND ride_id=?",
                    (booking_id, ride_id)).fetchone()
    if not bk:
        flash("Booking not found.", "error")
        return redirect(url_for("bookings.enter_code", ride_id=ride_id))

    if bk["code_attempts"] >= config.RIDE_CODE_MAX_ATTEMPTS:
        flash("This booking is locked after too many wrong code attempts.", "error")
        return redirect(url_for("bookings.enter_code", ride_id=ride_id))

    if code_input != bk["ride_code"]:
        db.execute("UPDATE bookings SET code_attempts = code_attempts + 1 WHERE id=?",
                   (booking_id,))
        db.commit()
        remaining = config.RIDE_CODE_MAX_ATTEMPTS - bk["code_attempts"] - 1
        flash(f"Incorrect code. {remaining} attempt(s) remaining.", "warning")
        return redirect(url_for("bookings.enter_code", ride_id=ride_id))

    # Correct code — set boarded_at
    now = _now_utc_str()
    db.execute("UPDATE bookings SET boarded_at=? WHERE id=?", (now, booking_id))

    # Mark ride in_progress on first boarding
    if ride["status"] == "open":
        db.execute("UPDATE rides SET status='in_progress' WHERE id=?", (ride_id,))

    db.execute(
        "INSERT INTO audit_log (actor_id, action, target_type, target_id) VALUES (?,?,?,?)",
        (session["user_id"], "passenger_boarded", "booking", booking_id),
    )
    db.commit()

    pax_name = db.execute("SELECT name FROM users WHERE id=?",
                           (bk["passenger_id"],)).fetchone()["name"]
    flash(f"✓ {pax_name} confirmed boarded.", "success")
    return redirect(url_for("bookings.enter_code", ride_id=ride_id))


# ── My bookings (passenger view) ──────────────────────────────────────────────

@bookings_bp.route("/my-bookings")
def my_bookings():
    redir = _login_required()
    if redir:
        return redir

    db = get_db()
    uid = session["user_id"]

    bookings = db.execute(
        """SELECT b.*, r.departure_time, r.status AS ride_status,
                  u.name AS driver_name,
                  s1.name AS pickup_name, s2.name AS drop_name
           FROM bookings b
           JOIN rides r    ON r.id  = b.ride_id
           JOIN users u    ON u.id  = r.driver_id
           JOIN ride_requests rr ON rr.id = b.request_id
           JOIN stops s1   ON s1.id = rr.pickup_stop_id
           JOIN stops s2   ON s2.id = rr.drop_stop_id
           WHERE b.passenger_id = ?
           ORDER BY r.departure_time DESC""",
        (uid,),
    ).fetchall()

    pending_requests = db.execute(
        """SELECT rr.*, r.departure_time,
                  u.name AS driver_name,
                  s1.name AS pickup_name, s2.name AS drop_name
           FROM ride_requests rr
           JOIN rides r  ON r.id  = rr.ride_id
           JOIN users u  ON u.id  = r.driver_id
           JOIN stops s1 ON s1.id = rr.pickup_stop_id
           JOIN stops s2 ON s2.id = rr.drop_stop_id
           WHERE rr.passenger_id = ? AND rr.status = 'pending'
           ORDER BY r.departure_time""",
        (uid,),
    ).fetchall()

    notifications = db.execute(
        "SELECT * FROM notifications WHERE user_id = ? ORDER BY created_at DESC LIMIT 20",
        (uid,),
    ).fetchall()
    db.execute("UPDATE notifications SET read_at = ? WHERE user_id = ? AND read_at IS NULL",
               (_now_utc_str(), uid))
    db.commit()

    return render_template(
        "bookings/my_bookings.html",
        bookings=bookings,
        pending_requests=pending_requests,
        notifications=notifications,
    )


# ── Cancel booking (passenger) ────────────────────────────────────────────────

@bookings_bp.route("/bookings/<int:booking_id>/cancel", methods=["POST"])
def cancel_booking(booking_id: int):
    redir = _login_required()
    if redir:
        return redir

    db = get_db()
    booking = db.execute(
        "SELECT * FROM bookings WHERE id = ? AND passenger_id = ?",
        (booking_id, session["user_id"]),
    ).fetchone()

    if not booking or booking["status"] != "active":
        flash("Booking not found or already cancelled.", "error")
        return redirect(url_for("bookings.my_bookings"))

    ride = db.execute("SELECT * FROM rides WHERE id = ?", (booking["ride_id"],)).fetchone()
    reason = request.form.get("reason", "").strip() or "No reason given"
    now = _now_utc_str()

    # Is this a late cancellation?
    dep_dt = datetime.fromisoformat(ride["departure_time"].replace("Z", "+00:00"))
    is_late = (dep_dt - datetime.now(timezone.utc)).total_seconds() / 60 < config.LATE_CANCEL_WINDOW_MINUTES

    db.execute("UPDATE bookings SET status = 'cancelled' WHERE id = ?", (booking_id,))
    db.execute(
        "UPDATE ride_requests SET status = 'cancelled', cancel_reason = ?, cancelled_at = ? WHERE id = ?",
        (reason, now, booking["request_id"]),
    )

    if is_late:
        new_score = max(0.0, (db.execute(
            "SELECT reliability_score FROM users WHERE id = ?", (session["user_id"],)
        ).fetchone()["reliability_score"] - config.RELIABILITY_PENALTY))
        cancel_count = db.execute(
            "SELECT cancel_count FROM users WHERE id = ?", (session["user_id"],)
        ).fetchone()["cancel_count"] + 1
        db.execute(
            "UPDATE users SET reliability_score = ?, cancel_count = ? WHERE id = ?",
            (round(new_score, 3), cancel_count, session["user_id"]),
        )
        # Auto-flag if threshold reached
        if cancel_count >= config.AUTOFLAG_CANCEL_THRESHOLD:
            db.execute("UPDATE users SET is_flagged = 1 WHERE id = ?", (session["user_id"],))

    # Notify driver
    pax_name = db.execute("SELECT name FROM users WHERE id = ?",
                           (session["user_id"],)).fetchone()["name"]
    db.execute(
        "INSERT INTO notifications (user_id, message) VALUES (?, ?)",
        (ride["driver_id"],
         f"{pax_name} cancelled their booking for your ride on {ride['departure_time'][:10]}."),
    )
    db.execute(
        """INSERT INTO audit_log (actor_id, action, target_type, target_id, detail)
           VALUES (?, 'booking_cancel', 'booking', ?, ?)""",
        (session["user_id"], booking_id, f'{{"late":{int(is_late)},"reason":"{reason}"}}'),
    )
    db.commit()

    if is_late:
        flash("Booking cancelled. Late cancellation recorded — your reliability score was reduced.", "warning")
    else:
        flash("Booking cancelled.", "info")

    # Suggest alternative rides for the same corridor
    pickup_stop_id = db.execute(
        "SELECT pickup_stop_id FROM ride_requests WHERE id=?",
        (booking["request_id"],),
    ).fetchone()["pickup_stop_id"]
    drop_stop_id = db.execute(
        "SELECT drop_stop_id FROM ride_requests WHERE id=?",
        (booking["request_id"],),
    ).fetchone()["drop_stop_id"]

    alternatives = db.execute(
        """SELECT r.id, r.departure_time, u.name AS driver_name
           FROM rides r
           JOIN users u ON u.id = r.driver_id
           WHERE r.status = 'open' AND r.driver_id != ?
             AND r.id IN (
               SELECT rs1.ride_id FROM ride_stops rs1
               JOIN ride_stops rs2 ON rs1.ride_id = rs2.ride_id
               WHERE rs1.stop_id = ? AND rs2.stop_id = ?
                 AND rs1.stop_order < rs2.stop_order
             )
           ORDER BY r.departure_time LIMIT 3""",
        (session["user_id"], pickup_stop_id, drop_stop_id),
    ).fetchall()

    if alternatives:
        alt_names = ", ".join(
            f"{a['driver_name']} at {a['departure_time'][:16]}" for a in alternatives
        )
        flash(f"Alternative rides found: {alt_names}. Search to book.", "info")

    return redirect(url_for("bookings.my_bookings"))


# ── Complete ride (driver) ────────────────────────────────────────────────────

@bookings_bp.route("/rides/<int:ride_id>/complete", methods=["POST"])
def complete_ride(ride_id: int):
    """
    Driver marks a ride as completed.

    Allowed when status is 'in_progress', or 'open' and departure is in the past
    (driver forgot to enter codes but trip happened).

    Effects:
      - rides.status = 'completed'
      - all active bookings.status = 'completed'
      - audit_log entry: action='ride_complete'
      - in-app notification to every affected passenger
      - After completion phone numbers are hidden (ride_detail checks status),
        share links expire (share_expires_at logic unchanged),
        and SOS is disabled (safety.py checks status != 'completed').
    """
    redir = _login_required()
    if redir:
        return redir

    db = get_db()
    ride = db.execute("SELECT * FROM rides WHERE id = ?", (ride_id,)).fetchone()

    if not ride or ride["driver_id"] != session["user_id"]:
        flash("Not your ride.", "error")
        return redirect(url_for("main.dashboard"))

    now_utc = datetime.now(timezone.utc)
    dep_dt  = datetime.fromisoformat(ride["departure_time"].replace("Z", "+00:00"))

    # Allowed statuses: in_progress, or open and departure is past
    if ride["status"] == "completed":
        flash("This ride is already marked as completed.", "info")
        return redirect(url_for("rides.ride_detail", ride_id=ride_id))

    if ride["status"] == "cancelled":
        flash("A cancelled ride cannot be completed.", "error")
        return redirect(url_for("rides.ride_detail", ride_id=ride_id))

    if ride["status"] == "open" and dep_dt > now_utc:
        flash("Cannot complete a ride before its departure time.", "error")
        return redirect(url_for("rides.ride_detail", ride_id=ride_id))

    now_str = _now_utc_str()

    # Mark ride completed
    db.execute("UPDATE rides SET status = 'completed' WHERE id = ?", (ride_id,))

    # Complete all active bookings and notify passengers
    active_bookings = db.execute(
        """SELECT b.*, u.name AS pax_name
           FROM bookings b JOIN users u ON u.id = b.passenger_id
           WHERE b.ride_id = ? AND b.status = 'active'""",
        (ride_id,),
    ).fetchall()

    driver_name = db.execute(
        "SELECT name FROM users WHERE id = ?", (session["user_id"],)
    ).fetchone()["name"]

    for bk in active_bookings:
        db.execute(
            "UPDATE bookings SET status = 'completed' WHERE id = ?", (bk["id"],)
        )
        db.execute(
            "INSERT INTO notifications (user_id, message) VALUES (?, ?)",
            (bk["passenger_id"],
             f"Your ride with {driver_name} has been completed. "
             "Thank you for using CampusPool!"),
        )

    db.execute(
        """INSERT INTO audit_log
               (actor_id, action, target_type, target_id, detail)
           VALUES (?, 'ride_complete', 'ride', ?, ?)""",
        (session["user_id"], ride_id,
         f'{{"bookings_completed":{len(active_bookings)}}}'),
    )
    db.commit()

    flash(
        f"Ride marked as completed. "
        f"{len(active_bookings)} passenger(s) notified.",
        "success",
    )
    return redirect(url_for("rides.ride_detail", ride_id=ride_id))


# ── Cancel ride (driver) ──────────────────────────────────────────────────────

@bookings_bp.route("/rides/<int:ride_id>/cancel", methods=["POST"])
def cancel_ride(ride_id: int):
    redir = _login_required()
    if redir:
        return redir

    db = get_db()
    ride = db.execute("SELECT * FROM rides WHERE id = ?", (ride_id,)).fetchone()
    if not ride or ride["driver_id"] != session["user_id"]:
        flash("Not your ride.", "error")
        return redirect(url_for("main.dashboard"))
    if ride["status"] not in ("open", "in_progress"):
        flash("This ride cannot be cancelled.", "error")
        return redirect(url_for("rides.ride_detail", ride_id=ride_id))

    reason = request.form.get("reason", "").strip() or "No reason given"
    now = _now_utc_str()

    dep_dt = datetime.fromisoformat(ride["departure_time"].replace("Z", "+00:00"))
    is_late = (dep_dt - datetime.now(timezone.utc)).total_seconds() / 60 < config.LATE_CANCEL_WINDOW_MINUTES

    db.execute(
        "UPDATE rides SET status = 'cancelled', cancel_reason = ?, cancelled_at = ? WHERE id = ?",
        (reason, now, ride_id),
    )

    # Cancel all active bookings and notify passengers
    active_bookings = db.execute(
        "SELECT b.*, u.name AS pax_name FROM bookings b JOIN users u ON u.id = b.passenger_id "
        "WHERE b.ride_id = ? AND b.status = 'active'",
        (ride_id,),
    ).fetchall()

    driver_name = db.execute("SELECT name FROM users WHERE id = ?",
                              (session["user_id"],)).fetchone()["name"]

    for bk in active_bookings:
        db.execute("UPDATE bookings SET status = 'cancelled' WHERE id = ?", (bk["id"],))
        db.execute(
            "INSERT INTO notifications (user_id, message) VALUES (?, ?)",
            (bk["passenger_id"],
             f"Your ride with {driver_name} on {ride['departure_time'][:10]} was cancelled: {reason}"),
        )

    # Also reject all pending requests
    db.execute(
        "UPDATE ride_requests SET status = 'rejected' WHERE ride_id = ? AND status = 'pending'",
        (ride_id,),
    )

    if is_late:
        new_score = max(0.0, (db.execute(
            "SELECT reliability_score FROM users WHERE id = ?", (session["user_id"],)
        ).fetchone()["reliability_score"] - config.RELIABILITY_PENALTY))
        cancel_count = db.execute(
            "SELECT cancel_count FROM users WHERE id = ?", (session["user_id"],)
        ).fetchone()["cancel_count"] + 1
        db.execute(
            "UPDATE users SET reliability_score = ?, cancel_count = ? WHERE id = ?",
            (round(new_score, 3), cancel_count, session["user_id"]),
        )

    db.execute(
        """INSERT INTO audit_log (actor_id, action, target_type, target_id, detail)
           VALUES (?, 'ride_cancel', 'ride', ?, ?)""",
        (session["user_id"], ride_id, f'{{"late":{int(is_late)},"reason":"{reason}"}}'),
    )
    db.commit()
    flash(f"Ride cancelled. {len(active_bookings)} passenger(s) notified.", "info")
    return redirect(url_for("main.dashboard"))


# ── Share-trip link (public, no login required) ───────────────────────────────

@bookings_bp.route("/share/<token>")
def share_trip(token: str):
    db = get_db()
    booking = db.execute(
        "SELECT * FROM bookings WHERE share_token = ?", (token,)
    ).fetchone()

    if not booking:
        abort(404)

    # Check expiry
    now = _now_utc_str()
    if booking["share_expires_at"] < now:
        return render_template("bookings/share_expired.html")

    ride = db.execute(
        """SELECT r.*, u.name AS driver_name, v.type AS vehicle_type
           FROM rides r
           JOIN users u ON u.id = r.driver_id
           JOIN vehicles v ON v.id = r.vehicle_id
           WHERE r.id = ?""",
        (booking["ride_id"],),
    ).fetchone()

    ride_stops = db.execute(
        """SELECT rs.stop_order, rs.cumulative_km, s.name AS stop_name, s.lat, s.lng
           FROM ride_stops rs JOIN stops s ON s.id = rs.stop_id
           WHERE rs.ride_id = ?
           ORDER BY rs.stop_order""",
        (booking["ride_id"],),
    ).fetchall()

    pickup_name = db.execute(
        """SELECT s.name FROM ride_stops rs JOIN stops s ON s.id = rs.stop_id
           WHERE rs.ride_id = ? AND rs.stop_order = ?""",
        (booking["ride_id"], booking["pickup_index"]),
    ).fetchone()

    drop_name = db.execute(
        """SELECT s.name FROM ride_stops rs JOIN stops s ON s.id = rs.stop_id
           WHERE rs.ride_id = ? AND rs.stop_order = ?""",
        (booking["ride_id"], booking["drop_index"]),
    ).fetchone()

    return render_template(
        "bookings/share_trip.html",
        ride=ride,
        booking=booking,
        ride_stops=[dict(s) for s in ride_stops],
        pickup_name=pickup_name["name"] if pickup_name else "",
        drop_name=drop_name["name"] if drop_name else "",
    )
