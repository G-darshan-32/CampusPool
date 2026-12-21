"""
routes/rides.py — Ride publishing, search, and detail Blueprint.

Endpoints:
    GET/POST  /rides/publish          — driver publishes a new ride
    GET       /rides/search           — passenger searches for rides
    GET       /rides/<id>             — ride detail + map
    POST      /rides/<id>/request     — passenger requests a seat
"""

from datetime import datetime, timezone, timedelta
import time as _time

from flask import (
    Blueprint, flash, redirect, render_template,
    request, session, url_for, jsonify,
)

import config
from db import get_db
from matching import (
    stops_on_route, segment_overlap_km, route_total_km,
    time_fit_score, score_request, build_score_breakdown, rank_requests,
    score_inbox_request,
)
from fare import fare_breakdown
from allocation import can_book

rides_bp = Blueprint("rides", __name__)


def _login_required():
    if "user_id" not in session:
        return redirect(url_for("auth.login"))
    return None


def _now_utc_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _utc_str(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_local_datetime(s: str) -> datetime | None:
    """
    Parse a datetime-local input value (YYYY-MM-DDTHH:MM) treating it as IST,
    converting to UTC for storage.
    Returns None on parse failure.
    """
    try:
        naive = datetime.strptime(s, "%Y-%m-%dT%H:%M")
        ist_offset = timedelta(hours=5, minutes=30)
        utc_dt = naive - ist_offset
        return utc_dt.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None


def _nl_parse(text: str, stops_catalogue: list) -> dict | None:
    """
    Thin adapter: calls nl_search.parse_query and normalises the result
    into the shape the search route expects.
    Returns None if disabled, text is empty, or parsing fails.
    """
    if not text or not text.strip():
        return None
    try:
        from nl_search import parse_query
        from datetime import datetime, timezone, timedelta
        now_utc = datetime.now(timezone.utc)
        now_ist = now_utc + timedelta(hours=5, minutes=30)
        result = parse_query(text, stops_catalogue, now_ist)
        if "error" in result:
            return None
        return result
    except Exception:
        return None


def _get_ride_stops(db, ride_id: int) -> list:
    """Return ordered list of ride_stops with stop details."""
    return db.execute(
        """
        SELECT rs.stop_order, rs.cumulative_km, rs.stop_id,
               s.name AS stop_name, s.lat, s.lng, s.area
        FROM ride_stops rs
        JOIN stops s ON s.id = rs.stop_id
        WHERE rs.ride_id = ?
        ORDER BY rs.stop_order
        """,
        (ride_id,),
    ).fetchall()


def _get_active_bookings(db, ride_id: int) -> list:
    """Return active bookings for segment capacity checking."""
    return db.execute(
        "SELECT pickup_index, drop_index FROM bookings WHERE ride_id = ? AND status = 'active'",
        (ride_id,),
    ).fetchall()


# ── Publish ride ──────────────────────────────────────────────────────────────

@rides_bp.route("/rides/publish", methods=["GET", "POST"])
def publish_ride():
    redir = _login_required()
    if redir:
        return redir

    db = get_db()

    # A3: Flagged users cannot publish rides
    current_user = db.execute(
        "SELECT is_flagged FROM users WHERE id = ?", (session["user_id"],)
    ).fetchone()
    if current_user and current_user["is_flagged"]:
        flash(
            "Your account has been flagged for review. You cannot publish rides "
            "until an admin reviews and unflags your account. Please contact admin.",
            "error",
        )
        return redirect(url_for("main.dashboard"))

    # Check driver has an approved vehicle
    approved_vehicles = db.execute(
        "SELECT * FROM vehicles WHERE owner_id = ? AND is_approved = 1",
        (session["user_id"],),
    ).fetchall()
    if not approved_vehicles:
        flash("You need an admin-approved vehicle before publishing rides. "
              "Add a vehicle in your profile.", "warning")
        return redirect(url_for("profile.vehicles"))

    # Rate limiting: max RIDE_PUBLISH_DAILY_LIMIT rides per day
    today_start = _utc_str(
        datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    )
    rides_today = db.execute(
        "SELECT COUNT(*) FROM rides WHERE driver_id = ? AND created_at >= ?",
        (session["user_id"], today_start),
    ).fetchone()[0]
    if rides_today >= config.RIDE_PUBLISH_DAILY_LIMIT:
        flash(f"You can only publish {config.RIDE_PUBLISH_DAILY_LIMIT} rides per day.", "error")
        return redirect(url_for("main.dashboard"))

    all_stops = db.execute("SELECT * FROM stops ORDER BY kind, name").fetchall()

    if request.method == "GET":
        return render_template("rides/publish.html",
                               vehicles=approved_vehicles,
                               stops=all_stops)

    # ── Validate form ─────────────────────────────────────────────────────────
    vehicle_id     = request.form.get("vehicle_id", "")
    dep_time_str   = request.form.get("departure_time", "").strip()
    total_seats    = request.form.get("total_seats", "").strip()
    fuel_price     = request.form.get("fuel_price_per_l", "").strip()
    # stop_ids is a list from the multi-select, in chosen order
    stop_ids       = request.form.getlist("stop_ids")

    errors = []

    # Validate vehicle ownership
    vehicle = None
    try:
        vid = int(vehicle_id)
        vehicle = db.execute(
            "SELECT * FROM vehicles WHERE id = ? AND owner_id = ? AND is_approved = 1",
            (vid, session["user_id"]),
        ).fetchone()
        if not vehicle:
            errors.append("Invalid or unapproved vehicle.")
    except (ValueError, TypeError):
        errors.append("Please select a vehicle.")

    # Validate departure time
    dep_dt = _parse_local_datetime(dep_time_str)
    if not dep_dt:
        errors.append("Invalid departure time.")
    elif dep_dt < datetime.now(timezone.utc):
        errors.append("Departure time must be in the future.")

    # Validate seats
    try:
        seats_int = int(total_seats)
        if vehicle and not (1 <= seats_int <= vehicle["seats"]):
            errors.append(f"Seats must be between 1 and {vehicle['seats']} for this vehicle.")
    except (ValueError, TypeError):
        errors.append("Invalid seat count.")
        seats_int = 0

    # Validate fuel price
    try:
        fuel_f = float(fuel_price)
        if fuel_f <= 0:
            raise ValueError
    except (ValueError, TypeError):
        errors.append("Invalid fuel price.")
        fuel_f = 0.0

    # Validate stops: at least 2, all valid, no duplicates
    if len(stop_ids) < 2:
        errors.append("Please select at least 2 stops for the route.")
    else:
        seen = set()
        for sid in stop_ids:
            if sid in seen:
                errors.append("Duplicate stop in route.")
                break
            seen.add(sid)
        # Verify all stop IDs exist
        for sid in stop_ids:
            try:
                if not db.execute("SELECT id FROM stops WHERE id = ?", (int(sid),)).fetchone():
                    errors.append(f"Unknown stop id {sid}.")
            except (ValueError, TypeError):
                errors.append("Invalid stop selection.")

    if errors:
        for e in errors:
            flash(e, "error")
        return render_template("rides/publish.html",
                               vehicles=approved_vehicles, stops=all_stops)

    # ── Insert ride and ride_stops ─────────────────────────────────────────────
    from matching import road_distance

    dep_str = _utc_str(dep_dt)
    cur = db.execute(
        """INSERT INTO rides (driver_id, vehicle_id, departure_time, total_seats, fuel_price_per_l)
           VALUES (?, ?, ?, ?, ?)""",
        (session["user_id"], vid, dep_str, seats_int, fuel_f),
    )
    ride_id = cur.lastrowid

    cumulative = 0.0
    prev_stop = None
    for order, sid in enumerate(stop_ids):
        stop = db.execute("SELECT * FROM stops WHERE id = ?", (int(sid),)).fetchone()
        if order > 0 and prev_stop:
            cumulative += road_distance(
                float(prev_stop["lat"]), float(prev_stop["lng"]),
                float(stop["lat"]),      float(stop["lng"]),
            )
        db.execute(
            "INSERT INTO ride_stops (ride_id, stop_id, stop_order, cumulative_km) VALUES (?,?,?,?)",
            (ride_id, int(sid), order, round(cumulative, 3)),
        )
        prev_stop = stop

    db.commit()
    flash("Ride published!", "success")
    return redirect(url_for("rides.ride_detail", ride_id=ride_id))


# ── Search ────────────────────────────────────────────────────────────────────

@rides_bp.route("/rides/search")
def search_rides():
    redir = _login_required()
    if redir:
        return redir

    db = get_db()
    all_stops = db.execute("SELECT * FROM stops ORDER BY kind, name").fetchall()

    pickup_id  = request.args.get("pickup_stop_id", type=int)
    drop_id    = request.args.get("drop_stop_id",   type=int)
    when_str   = request.args.get("when", "").strip()
    window_min = request.args.get("window", 60, type=int)
    nl_query   = request.args.get("nl_query", "").strip()
    nl_used    = False

    # ── Per-user NL rate limit (10 requests/minute, stored in session) ────────
    if nl_query:
        _now_ts = _time.time()
        _hist   = session.get("nl_ts", [])
        _hist   = [t for t in _hist if _now_ts - t < 60]
        if len(_hist) >= 10:
            flash("NL search rate limit reached. Please wait a minute.", "warning")
            nl_query = ""
        else:
            _hist.append(_now_ts)
            session["nl_ts"] = _hist

    # ── Optional NL search (feature-flagged, falls back to form on any error) ─
    # No personal data is sent to the LLM — only the query text and stop names.
    if nl_query and not (pickup_id and drop_id and when_str):
        parsed = _nl_parse(nl_query, [dict(s) for s in all_stops])
        if parsed:
            pickup_id = parsed.get("pickup_stop_id")
            drop_id   = parsed.get("drop_stop_id")
            # "when" is a datetime; convert back to the IST form-input string.
            # timedelta is imported at the top of this file — no inline import needed.
            when_dt = parsed.get("when")
            if when_dt:
                when_str = when_dt.strftime("%Y-%m-%dT%H:%M")
            nl_used = bool(pickup_id and drop_id)
            if not nl_used:
                flash("Could not recognise those stops from your query. "
                      "Please use the form below.", "warning")
        else:
            if nl_query:
                flash("Could not parse your query. Please use the form below.", "info")

    results = []
    searched = False

    if pickup_id and drop_id and when_str:
        searched = True
        desired_dt = _parse_local_datetime(when_str)
        if not desired_dt:
            flash("Invalid time format.", "error")
            desired_dt = datetime.now(timezone.utc)

        user = db.execute(
            "SELECT gender, same_gender_only FROM users WHERE id = ?",
            (session["user_id"],),
        ).fetchone()

        # Find open rides departing within the window
        window_start = _utc_str(desired_dt - timedelta(minutes=window_min))
        window_end   = _utc_str(desired_dt + timedelta(minutes=window_min))

        # Exclude rides where the passenger is blocked by or has blocked the driver,
        # and exclude the user's own rides.
        candidate_rides = db.execute(
            """
            SELECT r.*, u.name AS driver_name, u.gender AS driver_gender,
                   u.reliability_score, v.type AS vehicle_type, v.mileage_kmpl
            FROM rides r
            JOIN users u ON u.id = r.driver_id
            JOIN vehicles v ON v.id = r.vehicle_id
            WHERE r.status = 'open'
              AND r.departure_time BETWEEN ? AND ?
              AND r.driver_id != ?
              AND r.driver_id NOT IN (
                    SELECT blocked_id FROM blocks WHERE blocker_id = ?
                    UNION
                    SELECT blocker_id FROM blocks WHERE blocked_id = ?
                  )
            ORDER BY r.departure_time
            """,
            (window_start, window_end,
             session["user_id"], session["user_id"], session["user_id"]),
        ).fetchall()

        for ride in candidate_rides:
            ride_stops = _get_ride_stops(db, ride["id"])

            # Check same-gender filter
            if user["same_gender_only"] and ride["driver_gender"] != user["gender"]:
                continue

            # Check pickup and drop are on this ride in the right order
            result = stops_on_route(ride_stops, pickup_id, drop_id)
            if result is None:
                continue
            pickup_idx, drop_idx = result

            # Check there is at least 1 free seat on every segment the passenger uses
            active_bookings = _get_active_bookings(db, ride["id"])
            if not can_book(active_bookings, ride["total_seats"], pickup_idx, drop_idx):
                continue

            # Compute score
            overlap_km = segment_overlap_km(ride_stops, pickup_idx, drop_idx)
            r_km       = route_total_km(ride_stops)
            dep_dt     = datetime.fromisoformat(ride["departure_time"].replace("Z", "+00:00"))
            tf         = time_fit_score(dep_dt, desired_dt, window_min)
            sc         = score_request(overlap_km, r_km, tf, ride["reliability_score"])
            breakdown  = build_score_breakdown(overlap_km, r_km, tf, ride["reliability_score"])

            # Fare estimate for this passenger
            all_bookings_as_pax = [
                {"passenger_id": b["pickup_index"],  # unique sentinel per booking
                 "pickup_index": b["pickup_index"],
                 "drop_index":   b["drop_index"]}
                for b in active_bookings
            ] + [{"passenger_id": "new", "pickup_index": pickup_idx, "drop_index": drop_idx}]
            fare_bd = fare_breakdown(
                ride_stops=[{"stop_order": s["stop_order"], "cumulative_km": s["cumulative_km"]}
                             for s in ride_stops],
                passengers=all_bookings_as_pax,
                fuel_price_per_l=ride["fuel_price_per_l"],
                mileage_kmpl=ride["mileage_kmpl"],
            )
            pax_fare = round(fare_bd["passenger_fares"].get("new", 0.0))

            # Get stop names for display
            stop_by_order = {s["stop_order"]: s["stop_name"] for s in ride_stops}

            results.append({
                "ride":          dict(ride),
                "pickup_stop":   stop_by_order.get(pickup_idx, ""),
                "drop_stop":     stop_by_order.get(drop_idx, ""),
                "pickup_index":  pickup_idx,
                "drop_index":    drop_idx,
                "overlap_km":    round(overlap_km, 1),
                "score":         sc,
                "breakdown":     breakdown,
                "fare_estimate": pax_fare,
                "ride_stops":    [dict(s) for s in ride_stops],
                "already_requested": db.execute(
                    """SELECT id FROM ride_requests
                       WHERE ride_id = ? AND passenger_id = ?
                         AND status IN ('pending','accepted')""",
                    (ride["id"], session["user_id"]),
                ).fetchone() is not None,
            })

        # Sort by score desc, tie-break by departure time
        results.sort(key=lambda x: (-x["score"], x["ride"]["departure_time"]))

    pickup_stop = db.execute("SELECT * FROM stops WHERE id = ?", (pickup_id,)).fetchone() if pickup_id else None
    drop_stop   = db.execute("SELECT * FROM stops WHERE id = ?", (drop_id,)).fetchone()   if drop_id   else None

    return render_template(
        "rides/search.html",
        all_stops=all_stops,
        results=results,
        searched=searched,
        pickup_id=pickup_id,
        drop_id=drop_id,
        when_str=when_str,
        window_min=window_min,
        pickup_stop=pickup_stop,
        drop_stop=drop_stop,
        nl_query=nl_query,
        nl_used=nl_used,
        nl_enabled=config.NL_SEARCH_ENABLED,
    )


# ── Ride detail ───────────────────────────────────────────────────────────────

@rides_bp.route("/rides/<int:ride_id>")
def ride_detail(ride_id: int):
    redir = _login_required()
    if redir:
        return redir

    db = get_db()
    ride = db.execute(
        """SELECT r.*, u.name AS driver_name, u.gender AS driver_gender,
                  u.reliability_score, v.type AS vehicle_type,
                  v.number_plate, v.seats, v.mileage_kmpl
           FROM rides r
           JOIN users u ON u.id = r.driver_id
           JOIN vehicles v ON v.id = r.vehicle_id
           WHERE r.id = ?""",
        (ride_id,),
    ).fetchone()

    if not ride:
        flash("Ride not found.", "error")
        return redirect(url_for("main.dashboard"))

    ride_stops = _get_ride_stops(db, ride_id)
    active_bookings = _get_active_bookings(db, ride_id)

    is_driver = ride["driver_id"] == session["user_id"]

    # Existing request by this user (if any)
    my_request = db.execute(
        """SELECT * FROM ride_requests
           WHERE ride_id = ? AND passenger_id = ?
           ORDER BY id DESC LIMIT 1""",
        (ride_id, session["user_id"]),
    ).fetchone()

    # Booking (if accepted)
    my_booking = None
    if my_request and my_request["status"] == "accepted":
        my_booking = db.execute(
            "SELECT * FROM bookings WHERE request_id = ?",
            (my_request["id"],),
        ).fetchone()

    # Phone: show driver's phone to accepted passengers, and vice versa
    driver_phone = None
    accepted_passenger_phones = {}   # {passenger_id: phone} — shown to driver only
    if my_booking and my_booking["status"] == "active":
        driver_phone = db.execute(
            "SELECT phone FROM users WHERE id = ?", (ride["driver_id"],)
        ).fetchone()["phone"]

    # Driver sees phone of every accepted passenger while ride is active
    if is_driver and ride["status"] in ("open", "in_progress"):
        rows = db.execute(
            """SELECT b.passenger_id, u.phone, u.name
               FROM bookings b JOIN users u ON u.id = b.passenger_id
               WHERE b.ride_id = ? AND b.status = 'active'""",
            (ride_id,),
        ).fetchall()
        accepted_passenger_phones = {r["passenger_id"]: {"phone": r["phone"], "name": r["name"]}
                                      for r in rows}

    # For the driver: show passenger requests ranked (score computed at read time)
    pending_requests = []
    if is_driver:
        reqs = db.execute(
            """SELECT rr.*, u.name AS passenger_name, u.gender AS passenger_gender,
                      u.reliability_score AS pax_reliability,
                      s1.name AS pickup_name, s2.name AS drop_name
               FROM ride_requests rr
               JOIN users u ON u.id = rr.passenger_id
               JOIN stops s1 ON s1.id = rr.pickup_stop_id
               JOIN stops s2 ON s2.id = rr.drop_stop_id
               WHERE rr.ride_id = ? AND rr.status = 'pending'
               ORDER BY rr.created_at""",
            (ride_id,),
        ).fetchall()
        r_km_detail = route_total_km(ride_stops) if ride_stops else 1.0
        req_list = []
        for row in reqs:
            d = dict(row)
            ov = segment_overlap_km(ride_stops, row["pickup_index"], row["drop_index"]) if ride_stops else 0.0
            d["score"] = round(score_inbox_request(ov, r_km_detail, row["pax_reliability"]), 4)
            req_list.append(d)
        req_list.sort(key=lambda r: (-r["score"], r["created_at"]))
        pending_requests = req_list

    # Fare breakdown for the full ride (driver solo)
    fare_bd = None
    if ride_stops:
        pax_list = [
            {"passenger_id": b["pickup_index"],
             "pickup_index": b["pickup_index"],
             "drop_index":   b["drop_index"]}
            for b in active_bookings
        ]
        fare_bd = fare_breakdown(
            ride_stops=[{"stop_order": s["stop_order"], "cumulative_km": s["cumulative_km"]}
                         for s in ride_stops],
            passengers=pax_list,
            fuel_price_per_l=ride["fuel_price_per_l"],
            mileage_kmpl=ride["mileage_kmpl"],
        )

    return render_template(
        "rides/detail.html",
        ride=ride,
        ride_stops=[dict(r) for r in ride_stops],
        active_bookings=active_bookings,
        is_driver=is_driver,
        my_request=my_request,
        my_booking=my_booking,
        driver_phone=driver_phone,
        accepted_passenger_phones=accepted_passenger_phones,
        pending_requests=pending_requests,
        fare_bd=fare_bd,
    )


# ── Request a seat ────────────────────────────────────────────────────────────

@rides_bp.route("/rides/<int:ride_id>/request", methods=["POST"])
def request_seat(ride_id: int):
    redir = _login_required()
    if redir:
        return redir

    db = get_db()
    ride = db.execute("SELECT * FROM rides WHERE id = ?", (ride_id,)).fetchone()
    if not ride or ride["status"] != "open":
        flash("This ride is not available.", "error")
        return redirect(url_for("main.dashboard"))

    # A3: Flagged users cannot request seats
    current_user_flag = db.execute(
        "SELECT is_flagged FROM users WHERE id = ?", (session["user_id"],)
    ).fetchone()
    if current_user_flag and current_user_flag["is_flagged"]:
        flash(
            "Your account has been flagged. You cannot request seats until an admin reviews "
            "your account. Please contact admin.",
            "error",
        )
        return redirect(url_for("rides.ride_detail", ride_id=ride_id))

    if ride["driver_id"] == session["user_id"]:
        flash("You cannot request your own ride.", "error")
        return redirect(url_for("rides.ride_detail", ride_id=ride_id))

    # A2: Symmetric same-gender check at request time
    passenger = db.execute(
        "SELECT gender, same_gender_only, reliability_score FROM users WHERE id = ?",
        (session["user_id"],),
    ).fetchone()
    driver_user = db.execute(
        "SELECT gender, same_gender_only FROM users WHERE id = ?",
        (ride["driver_id"],),
    ).fetchone()

    if driver_user["same_gender_only"] and driver_user["gender"] != passenger["gender"]:
        flash("This driver accepts same-gender passengers only.", "error")
        return redirect(url_for("rides.ride_detail", ride_id=ride_id))

    if passenger["same_gender_only"] and passenger["gender"] != driver_user["gender"]:
        flash("Your same-gender-only preference does not match this driver's gender.", "error")
        return redirect(url_for("rides.ride_detail", ride_id=ride_id))

    pickup_id = request.form.get("pickup_stop_id", type=int)
    drop_id   = request.form.get("drop_stop_id",   type=int)

    if not pickup_id or not drop_id:
        flash("Please select pickup and drop stops.", "error")
        return redirect(url_for("rides.ride_detail", ride_id=ride_id))

    ride_stops = _get_ride_stops(db, ride_id)
    result = stops_on_route(ride_stops, pickup_id, drop_id)
    if result is None:
        flash("Those stops are not on this ride's route in the correct order.", "error")
        return redirect(url_for("rides.ride_detail", ride_id=ride_id))

    pickup_idx, drop_idx = result
    active_bookings = _get_active_bookings(db, ride_id)

    if not can_book(active_bookings, ride["total_seats"], pickup_idx, drop_idx):
        flash("Sorry, no seats available on that segment.", "error")
        return redirect(url_for("rides.ride_detail", ride_id=ride_id))

    # Check no active request already
    existing = db.execute(
        """SELECT id FROM ride_requests
           WHERE ride_id = ? AND passenger_id = ? AND status IN ('pending','accepted')""",
        (ride_id, session["user_id"]),
    ).fetchone()
    if existing:
        flash("You already have an active request for this ride.", "warning")
        return redirect(url_for("rides.ride_detail", ride_id=ride_id))

    # Score is computed at read time in the inbox (not stored — column removed in Phase 5B).
    db.execute(
        """INSERT INTO ride_requests
               (ride_id, passenger_id, pickup_stop_id, drop_stop_id,
                pickup_index, drop_index)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (ride_id, session["user_id"], pickup_id, drop_id,
         pickup_idx, drop_idx),
    )
    # Notify driver
    driver_name = db.execute("SELECT name FROM users WHERE id = ?",
                              (ride["driver_id"],)).fetchone()["name"]
    pax_name = db.execute("SELECT name FROM users WHERE id = ?",
                           (session["user_id"],)).fetchone()["name"]
    db.execute(
        "INSERT INTO notifications (user_id, message) VALUES (?, ?)",
        (ride["driver_id"],
         f"{pax_name} requested a seat on your ride on "
         f"{ride['departure_time'][:10]}."),
    )
    db.commit()

    flash("Seat requested! The driver will review your request.", "success")
    return redirect(url_for("rides.ride_detail", ride_id=ride_id))
