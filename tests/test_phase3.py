"""
tests/test_phase3.py — Phase 3 integration tests.

Covers:
  1. Phone privacy: phone number is NOT returned for unaccepted passengers
  2. Phone privacy: phone IS visible between driver and accepted passenger
  3. Cost split sums to total for every seed ride
  4. Audit log immutability (UPDATE and DELETE both raise)
  5. Self-block / self-report guards
  6. Partial unique index allows re-request after rejection

All tests use an isolated in-memory or tmp-file DB seeded with demo data.
No Flask client needed for logic tests; Flask client used for HTTP tests.
"""

import os
import sys
import pytest
import sqlite3
from pathlib import Path

# Allow imports from project root
sys.path.insert(0, str(Path(__file__).parent.parent))

import config
config.DATABASE_PATH = ':memory:'   # overridden per test via fixture
config.ROAD_FACTOR = 1.3
config.SCORE_WEIGHTS = {"shared_km": 0.60, "time_fit": 0.25, "reliability": 0.15}


# ── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture()
def seeded_db(tmp_path):
    """
    Fresh DB seeded with demo data for each test.
    Returns the file path string.
    """
    db_path = str(tmp_path / "test_p3.db")
    config.DATABASE_PATH = db_path

    import db as database
    database.init_db(db_path)

    from seed import seed_demo_data
    seed_demo_data()

    yield db_path

    # Teardown: nothing to do, tmp_path is cleaned up automatically


@pytest.fixture()
def app_client(seeded_db):
    """Flask test client with a seeded DB."""
    from app import create_app
    application = create_app()
    application.config['TESTING'] = True
    application.config['WTF_CSRF_ENABLED'] = False
    with application.test_client() as client:
        yield client, seeded_db


# ── Helpers ───────────────────────────────────────────────────────────────────

def _login(client, email, password='Password1'):
    return client.post(
        '/login',
        data={'email': email, 'password': password},
        follow_redirects=True,
    )


def _get_conn(db_path):
    import db as database
    return database.open_db(db_path)


# ── 1. Phone privacy: unaccepted passenger cannot see driver phone ────────────

class TestPhonePrivacy:

    def test_phone_not_in_html_for_pending_request(self, app_client):
        """
        A passenger who has only a PENDING request must not see the
        driver's phone number anywhere in the ride detail HTML.
        """
        client, db_path = app_client
        conn = _get_conn(db_path)

        # Find a ride with a pending request
        req = conn.execute(
            "SELECT rr.ride_id, u.email AS pax_email, ud.phone AS driver_phone "
            "FROM ride_requests rr "
            "JOIN users u  ON u.id  = rr.passenger_id "
            "JOIN rides r  ON r.id  = rr.ride_id "
            "JOIN users ud ON ud.id = r.driver_id "
            "WHERE rr.status = 'pending' LIMIT 1"
        ).fetchone()
        conn.close()

        if not req:
            pytest.skip("No pending requests in seed data")

        _login(client, req['pax_email'])
        r = client.get(f'/rides/{req["ride_id"]}')
        assert r.status_code == 200
        html = r.data.decode('utf-8')

        # Driver's phone must NOT appear in the page for a pending passenger
        assert req['driver_phone'] not in html, (
            f"Driver phone {req['driver_phone']!r} leaked to unaccepted passenger"
        )

    def test_phone_visible_after_acceptance(self, app_client, seeded_db):
        """
        After a request is accepted and a booking created, the driver's phone
        IS visible to the accepted passenger on the ride detail page.
        """
        client, db_path = app_client
        conn = _get_conn(db_path)

        # Accept the first pending request manually so we control the state
        req_row = conn.execute(
            "SELECT rr.*, r.driver_id, r.fuel_price_per_l, r.vehicle_id, "
            "       r.departure_time, r.total_seats "
            "FROM ride_requests rr JOIN rides r ON r.id = rr.ride_id "
            "WHERE rr.status = 'pending' LIMIT 1"
        ).fetchone()

        if not req_row:
            pytest.skip("No pending requests in seed data")

        driver_phone = conn.execute(
            "SELECT phone FROM users WHERE id=?", (req_row['driver_id'],)
        ).fetchone()['phone']

        pax_email = conn.execute(
            "SELECT email FROM users WHERE id=?", (req_row['passenger_id'],)
        ).fetchone()['email']

        # Create the booking directly in the DB (bypassing the route)
        import secrets
        from datetime import datetime, timezone, timedelta
        import config as cfg

        ride_code    = "1234"
        share_token  = secrets.token_hex(24)
        dep_dt = datetime.fromisoformat(req_row['departure_time'].replace("Z", "+00:00"))
        expires_at = (dep_dt + timedelta(hours=cfg.SHARE_LINK_LIFETIME_HOURS)).strftime("%Y-%m-%dT%H:%M:%SZ")

        conn.execute("UPDATE ride_requests SET status='accepted' WHERE id=?", (req_row['id'],))
        conn.execute(
            """INSERT INTO bookings
               (request_id, ride_id, passenger_id, pickup_index, drop_index,
                ride_code, share_token, share_expires_at, fare_estimate)
               VALUES (?,?,?,?,?,?,?,?,0)""",
            (req_row['id'], req_row['ride_id'], req_row['passenger_id'],
             req_row['pickup_index'], req_row['drop_index'],
             ride_code, share_token, expires_at),
        )
        conn.commit()
        conn.close()

        _login(client, pax_email)
        r = client.get(f'/rides/{req_row["ride_id"]}')
        assert r.status_code == 200
        html = r.data.decode('utf-8')

        assert driver_phone in html, (
            f"Driver phone {driver_phone!r} should be visible to accepted passenger but wasn't"
        )


# ── 2. Cost split sums to total ───────────────────────────────────────────────

class TestCostSplitSumsToTotal:

    def test_all_seed_rides_sum_correctly(self, seeded_db):
        """
        For every seeded ride that has accepted bookings,
        sum(all_contributions) must equal total_fuel_cost within 1 rupee.
        """
        from fare import fare_breakdown, verify_total

        conn = _get_conn(seeded_db)

        rides = conn.execute(
            "SELECT r.id, r.fuel_price_per_l, v.mileage_kmpl "
            "FROM rides r JOIN vehicles v ON v.id = r.vehicle_id"
        ).fetchall()

        for ride in rides:
            ride_stops = conn.execute(
                "SELECT stop_order, cumulative_km FROM ride_stops "
                "WHERE ride_id=? ORDER BY stop_order",
                (ride['id'],),
            ).fetchall()

            if len(ride_stops) < 2:
                continue

            bookings = conn.execute(
                "SELECT pickup_index, drop_index FROM bookings "
                "WHERE ride_id=? AND status='active'",
                (ride['id'],),
            ).fetchall()

            passengers = [
                {"passenger_id": i, "pickup_index": b['pickup_index'],
                 "drop_index": b['drop_index']}
                for i, b in enumerate(bookings)
            ]

            bd = fare_breakdown(
                ride_stops=[dict(s) for s in ride_stops],
                passengers=passengers,
                fuel_price_per_l=ride['fuel_price_per_l'],
                mileage_kmpl=ride['mileage_kmpl'],
            )
            assert verify_total(bd), (
                f"Ride {ride['id']}: contributions don't sum to total. "
                f"total={bd['total_cost']:.2f}, "
                f"sum={bd['driver_fare'] + sum(bd['passenger_fares'].values()):.2f}"
            )

        conn.close()


# ── 3. Audit log immutability ─────────────────────────────────────────────────

class TestAuditLogImmutability:

    def _write_audit_row(self, conn):
        conn.execute(
            "INSERT INTO audit_log (action) VALUES ('test_action')"
        )
        conn.commit()
        return conn.execute("SELECT id FROM audit_log WHERE action='test_action'").fetchone()['id']

    def test_update_raises(self, seeded_db):
        """
        UPDATE on audit_log must be rejected by the BEFORE UPDATE trigger.
        SQLite RAISE(ABORT,...) surfaces as sqlite3.IntegrityError in Python.
        """
        conn = _get_conn(seeded_db)
        row_id = self._write_audit_row(conn)
        # Accept either IntegrityError or OperationalError — both mean the
        # trigger fired and the statement was aborted.
        with pytest.raises((sqlite3.IntegrityError, sqlite3.OperationalError),
                           match="immutable"):
            conn.execute("UPDATE audit_log SET action='tampered' WHERE id=?", (row_id,))
        conn.close()

    def test_delete_raises(self, seeded_db):
        """
        DELETE on audit_log must be rejected by the BEFORE DELETE trigger.
        SQLite RAISE(ABORT,...) surfaces as sqlite3.IntegrityError in Python.
        """
        conn = _get_conn(seeded_db)
        row_id = self._write_audit_row(conn)
        with pytest.raises((sqlite3.IntegrityError, sqlite3.OperationalError),
                           match="immutable"):
            conn.execute("DELETE FROM audit_log WHERE id=?", (row_id,))
        conn.close()


# ── 4. Self-reference guards ──────────────────────────────────────────────────

class TestSelfReferenceGuards:

    def test_cannot_block_self(self, seeded_db):
        """blocks CHECK(blocker_id != blocked_id) must reject self-block."""
        conn = _get_conn(seeded_db)
        uid = conn.execute("SELECT id FROM users LIMIT 1").fetchone()['id']
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO blocks (blocker_id, blocked_id) VALUES (?,?)", (uid, uid))
        conn.close()

    def test_cannot_report_self(self, seeded_db):
        """reports CHECK(reporter_id != reported_id) must reject self-report."""
        conn = _get_conn(seeded_db)
        uid = conn.execute("SELECT id FROM users LIMIT 1").fetchone()['id']
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO reports (reporter_id, reported_id, reason) VALUES (?,?,?)",
                (uid, uid, "testing"),
            )
        conn.close()

    def test_cannot_rate_self(self, seeded_db):
        """ratings table removed in Phase 5A (A9) as future work.
        This test verifies the table does not exist in the current schema."""
        conn = _get_conn(seeded_db)
        # ratings table must not exist
        result = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='ratings'"
        ).fetchone()
        conn.close()
        assert result is None, "ratings table should not exist — it is listed as future work"


# ── 5. Partial unique index: re-request after rejection ───────────────────────

class TestPartialUniqueIndex:

    def test_rejected_passenger_can_rerequst(self, seeded_db):
        """
        A passenger whose request was rejected (status='rejected') must be
        allowed to submit a new request for the same ride.
        The partial unique index only blocks pending/accepted duplicates.
        """
        conn = _get_conn(seeded_db)

        # Find any existing pending request and reject it
        req = conn.execute(
            "SELECT rr.*, r.id AS ride_id "
            "FROM ride_requests rr JOIN rides r ON r.id = rr.ride_id "
            "WHERE rr.status = 'pending' LIMIT 1"
        ).fetchone()

        if not req:
            pytest.skip("No pending requests in seed data")

        conn.execute("UPDATE ride_requests SET status='rejected' WHERE id=?", (req['id'],))
        conn.commit()

        # Now insert a new request for the same passenger + ride — must succeed
        conn.execute(
            """INSERT INTO ride_requests
               (ride_id, passenger_id, pickup_stop_id, drop_stop_id,
                pickup_index, drop_index)
               VALUES (?,?,?,?,?,?)""",
            (req['ride_id'], req['passenger_id'],
             req['pickup_stop_id'], req['drop_stop_id'],
             req['pickup_index'], req['drop_index']),
        )
        conn.commit()

        count = conn.execute(
            "SELECT COUNT(*) FROM ride_requests WHERE ride_id=? AND passenger_id=?",
            (req['ride_id'], req['passenger_id']),
        ).fetchone()[0]
        assert count == 2, "Expected 2 rows (rejected + new pending)"
        conn.close()

    def test_duplicate_pending_blocked(self, seeded_db):
        """
        A passenger who already has a PENDING request cannot insert another
        pending request for the same ride — the partial unique index fires.
        """
        conn = _get_conn(seeded_db)

        req = conn.execute(
            "SELECT * FROM ride_requests WHERE status='pending' LIMIT 1"
        ).fetchone()

        if not req:
            pytest.skip("No pending requests in seed data")

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """INSERT INTO ride_requests
                   (ride_id, passenger_id, pickup_stop_id, drop_stop_id,
                    pickup_index, drop_index)
                   VALUES (?,?,?,?,?,?)""",
                (req['ride_id'], req['passenger_id'],
                 req['pickup_stop_id'], req['drop_stop_id'],
                 req['pickup_index'], req['drop_index']),
            )
        conn.close()
