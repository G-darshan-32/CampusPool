"""
seed.py — Demo data for development and assessment demos.

Email format: <first_initial><last_initial><DDMM>@srmist.edu.in
Example: Arjun Sharma, born 15 Jan → as0115@srmist.edu.in
         Priya Nair,   born 22 Mar → pn2203@srmist.edu.in

All users are students (role='student' except the admin account).
All passwords are 'Password1' (demo only — never use in production).
Seed is idempotent: re-running skips rows that already exist.
"""

from datetime import datetime, timezone, timedelta
from werkzeug.security import generate_password_hash

import db as database


# ── Helpers ───────────────────────────────────────────────────────────────────

def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _utc_str(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _tomorrow(hour: int, minute: int = 0) -> str:
    """Return UTC ISO string for tomorrow at the given IST hour:minute."""
    # Subtract 5h30m to convert IST → UTC
    ist_offset = timedelta(hours=5, minutes=30)
    local = _now_utc().replace(hour=hour, minute=minute, second=0, microsecond=0)
    local += timedelta(days=1)
    return _utc_str(local - ist_offset)


def _upsert_user(conn, email, reg_number, name, phone, role="student",
                 gender=None, same_gender_only=0) -> int:
    """
    Insert a user if not already present (keyed by email, case-insensitive).
    Returns the user id.

    Email format: <first_initial><last_initial><DDMM>@srmist.edu.in
    e.g. Arjun Sharma born 15-Jan → as0115@srmist.edu.in
    """
    row = conn.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
    if row:
        return row["id"]

    pw_hash = generate_password_hash("Password1")
    cur = conn.execute(
        """
        INSERT INTO users
            (email, reg_number, name, phone, password_hash, role,
             gender, same_gender_only, is_verified)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)
        """,
        (email, reg_number, name, phone, pw_hash, role, gender, same_gender_only),
    )
    return cur.lastrowid


def _upsert_vehicle(conn, owner_id, vtype, plate, seats, mileage,
                    is_approved=1) -> int:
    row = conn.execute(
        "SELECT id FROM vehicles WHERE number_plate = ?", (plate,)
    ).fetchone()
    if row:
        return row["id"]
    cur = conn.execute(
        """
        INSERT INTO vehicles
            (owner_id, type, number_plate, seats, mileage_kmpl, is_approved)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (owner_id, vtype, plate, seats, mileage, is_approved),
    )
    return cur.lastrowid


def _get_stop_id(conn, name: str) -> int:
    row = conn.execute("SELECT id FROM stops WHERE name = ?", (name,)).fetchone()
    if not row:
        raise ValueError(f"Stop {name!r} not found in DB. Run db.init_db() first.")
    return row["id"]


def _upsert_ride(conn, driver_id, vehicle_id, departure_time,
                 total_seats, fuel_price) -> int:
    """Insert ride if no ride by this driver at this exact departure time."""
    row = conn.execute(
        "SELECT id FROM rides WHERE driver_id = ? AND departure_time = ?",
        (driver_id, departure_time),
    ).fetchone()
    if row:
        return row["id"]
    cur = conn.execute(
        """
        INSERT INTO rides
            (driver_id, vehicle_id, departure_time, total_seats, fuel_price_per_l)
        VALUES (?, ?, ?, ?, ?)
        """,
        (driver_id, vehicle_id, departure_time, total_seats, fuel_price),
    )
    return cur.lastrowid


def _add_ride_stops(conn, ride_id: int, stop_names: list[str]) -> None:
    """
    Add ordered stops with cumulative_km computed via road_distance.
    Idempotent — skips if stops already exist for this ride.
    """
    if conn.execute(
        "SELECT 1 FROM ride_stops WHERE ride_id = ?", (ride_id,)
    ).fetchone():
        return

    from matching import road_distance

    stop_rows = [
        conn.execute("SELECT id, lat, lng FROM stops WHERE name = ?", (n,)).fetchone()
        for n in stop_names
    ]
    for i, row in enumerate(stop_rows):
        if row is None:
            raise ValueError(f"Stop {stop_names[i]!r} not found in DB.")

    cumulative = 0.0
    for order, row in enumerate(stop_rows):
        if order > 0:
            prev = stop_rows[order - 1]
            cumulative += road_distance(
                float(prev["lat"]), float(prev["lng"]),
                float(row["lat"]),  float(row["lng"]),
            )
        conn.execute(
            "INSERT OR IGNORE INTO ride_stops "
            "(ride_id, stop_id, stop_order, cumulative_km) VALUES (?, ?, ?, ?)",
            (ride_id, row["id"], order, round(cumulative, 3)),
        )


def _add_request(conn, ride_id, passenger_id, pickup_name, drop_name) -> int | None:
    """Add a ride_request if no active one already exists for this pair."""
    pickup_id = _get_stop_id(conn, pickup_name)
    drop_id   = _get_stop_id(conn, drop_name)

    pickup_rs = conn.execute(
        "SELECT stop_order FROM ride_stops WHERE ride_id=? AND stop_id=?",
        (ride_id, pickup_id),
    ).fetchone()
    drop_rs = conn.execute(
        "SELECT stop_order FROM ride_stops WHERE ride_id=? AND stop_id=?",
        (ride_id, drop_id),
    ).fetchone()

    if not pickup_rs or not drop_rs:
        return None
    if pickup_rs["stop_order"] >= drop_rs["stop_order"]:
        return None

    existing = conn.execute(
        "SELECT id FROM ride_requests "
        "WHERE ride_id=? AND passenger_id=? AND status IN ('pending','accepted')",
        (ride_id, passenger_id),
    ).fetchone()
    if existing:
        return existing["id"]

    cur = conn.execute(
        """
        INSERT INTO ride_requests
            (ride_id, passenger_id, pickup_stop_id, drop_stop_id,
             pickup_index, drop_index)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (ride_id, passenger_id,
         pickup_id, drop_id,
         pickup_rs["stop_order"], drop_rs["stop_order"]),
    )
    return cur.lastrowid


# ── Main seed ─────────────────────────────────────────────────────────────────

def seed_demo_data() -> None:
    """
    Idempotent seed. Safe to call on every startup.
    Email format: <first_initial><last_initial><DDMM>@srmist.edu.in
    Example: Arjun Sharma, DOB 15-Jan → as0115@srmist.edu.in
    """
    conn = database.open_db()

    # ── Users ─────────────────────────────────────────────────────────────────
    # Email format: <first_initial><last_initial><DDMM>@srmist.edu.in
    # Admin — au0101 (Admin User, DOB 01-Jan, used as placeholder)
    admin_id = _upsert_user(
        conn,
        email="au0101@srmist.edu.in",
        reg_number="RA2112000000",
        name="Admin User",
        phone="9000000000",
        role="admin",
    )

    # Driver 1 — Arjun Sharma, DOB 15-Jan → as0115@srmist.edu.in
    driver1_id = _upsert_user(
        conn,
        email="as0115@srmist.edu.in",
        reg_number="RA2112001001",
        name="Arjun Sharma",
        phone="9100000001",
        gender="M",
    )

    # Driver 2 — Priya Nair, DOB 22-Mar → pn2203@srmist.edu.in
    driver2_id = _upsert_user(
        conn,
        email="pn2203@srmist.edu.in",
        reg_number="RA2112001002",
        name="Priya Nair",
        phone="9100000002",
        gender="F",
    )

    # Passenger 1 — Kavya Reddy, DOB 08-Jun → kr0806@srmist.edu.in
    pax1_id = _upsert_user(
        conn,
        email="kr0806@srmist.edu.in",
        reg_number="RA2212001003",
        name="Kavya Reddy",
        phone="9200000003",
        gender="F",
    )

    # Passenger 2 — Rohan Mehta, DOB 30-Sep → rm3009@srmist.edu.in
    pax2_id = _upsert_user(
        conn,
        email="rm3009@srmist.edu.in",
        reg_number="RA2212001004",
        name="Rohan Mehta",
        phone="9200000004",
        gender="M",
    )

    # Passenger 3 — Divya Kumar, DOB 14-Dec → dk1412@srmist.edu.in
    pax3_id = _upsert_user(
        conn,
        email="dk1412@srmist.edu.in",
        reg_number="RA2212001005",
        name="Divya Kumar",
        phone="9200000005",
        gender="F",
        same_gender_only=1,
    )

    conn.commit()

    # ── Vehicles (both pre-approved so drivers can publish immediately) ───────
    v1_id = _upsert_vehicle(
        conn, owner_id=driver1_id, vtype="car",
        plate="TN07BK1234", seats=4, mileage=15.0, is_approved=1,
    )
    v2_id = _upsert_vehicle(
        conn, owner_id=driver2_id, vtype="car",
        plate="TN07CK5678", seats=3, mileage=18.0, is_approved=1,
    )
    conn.commit()

    # ── Rides ─────────────────────────────────────────────────────────────────
    # Ride 1: Arjun 07:30 IST — Pallavaram → SRM KTR (main corridor)
    r1_id = _upsert_ride(
        conn, driver1_id, v1_id, _tomorrow(7, 30),
        total_seats=4, fuel_price=100.0,
    )
    _add_ride_stops(conn, r1_id, [
        "Pallavaram", "Chromepet", "Tambaram",
        "Perungalathur", "Vandalur", "Potheri", "SRM KTR Main Gate",
    ])

    # Ride 2: Priya 08:00 IST — Guindy → SRM KTR
    r2_id = _upsert_ride(
        conn, driver2_id, v2_id, _tomorrow(8, 0),
        total_seats=3, fuel_price=100.0,
    )
    _add_ride_stops(conn, r2_id, [
        "Guindy", "Pallavaram", "Chromepet", "Tambaram",
        "Perungalathur", "Vandalur", "SRM KTR Main Gate",
    ])

    # Ride 3: Arjun 17:00 IST — return SRM KTR → Pallavaram
    r3_id = _upsert_ride(
        conn, driver1_id, v1_id, _tomorrow(17, 0),
        total_seats=4, fuel_price=100.0,
    )
    _add_ride_stops(conn, r3_id, [
        "SRM KTR Main Gate", "Potheri", "Vandalur",
        "Perungalathur", "Tambaram", "Chromepet", "Pallavaram",
    ])

    # Ride 4: Priya 06:45 IST — full corridor Chennai → SRM KTR
    r4_id = _upsert_ride(
        conn, driver2_id, v2_id, _tomorrow(6, 45),
        total_seats=3, fuel_price=100.0,
    )
    _add_ride_stops(conn, r4_id, [
        "Chennai Central", "Guindy", "St. Thomas Mount",
        "Pallavaram", "Chromepet", "Tambaram", "Tambaram Sanatorium",
        "Perungalathur", "Urapakkam", "Vandalur", "Guduvanchery",
        "Potheri", "SRM KTR Main Gate",
    ])

    # Ride 5: Arjun 09:00 IST — Tambaram → SRM KTR (only 2 seats — full-seats demo)
    r5_id = _upsert_ride(
        conn, driver1_id, v1_id, _tomorrow(9, 0),
        total_seats=2, fuel_price=100.0,
    )
    _add_ride_stops(conn, r5_id, [
        "Tambaram", "Tambaram Sanatorium", "Perungalathur",
        "Vandalur", "Potheri", "SRM KTR Main Gate",
    ])

    # Ride 6: Priya 07:00 IST — feeder via Velachery + Medavakkam
    r6_id = _upsert_ride(
        conn, driver2_id, v2_id, _tomorrow(7, 0),
        total_seats=3, fuel_price=100.0,
    )
    _add_ride_stops(conn, r6_id, [
        "Velachery", "Medavakkam", "Tambaram",
        "Perungalathur", "Vandalur", "SRM KTR Main Gate",
    ])

    conn.commit()

    # ── Ride requests ─────────────────────────────────────────────────────────
    # A: Normal match — Kavya, Chromepet → SRM on Ride 1
    _add_request(conn, r1_id, pax1_id, "Chromepet", "SRM KTR Main Gate")

    # B: Midway drop-off — Rohan boards Pallavaram, drops at Tambaram (Ride 1)
    _add_request(conn, r1_id, pax2_id, "Pallavaram", "Tambaram")

    # C: Same-gender filter demo — Divya on Ride 2 (Priya's ride, both female)
    _add_request(conn, r2_id, pax3_id, "Guindy", "SRM KTR Main Gate")

    # D: Kavya also requests Ride 2 (Chromepet → SRM)
    _add_request(conn, r2_id, pax1_id, "Chromepet", "SRM KTR Main Gate")

    # E: Full-seats demo — 3 requests for Ride 5 which only has 2 seats
    _add_request(conn, r5_id, pax1_id, "Tambaram", "SRM KTR Main Gate")
    _add_request(conn, r5_id, pax2_id, "Tambaram", "SRM KTR Main Gate")
    _add_request(conn, r5_id, pax3_id, "Tambaram", "SRM KTR Main Gate")

    conn.commit()
    conn.close()
    print("[seed] Demo data loaded (idempotent).", flush=True)
