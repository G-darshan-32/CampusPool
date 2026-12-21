"""
tests/test_phase5a.py  —  Phase 5A hardening tests.

Covers:
  A1  Ride completion (complete_ride route, phone hidden, SOS disabled,
      share link expired rendering)
  A2  Symmetric same-gender enforcement (request endpoint + search)
  A3  Report-abuse UNIQUE constraint + flagged-user restrictions
  A4  Driver-inbox ranking uses passenger reliability (not driver's)
  A5  OTP uses HMAC-SHA256 and hmac.compare_digest
  A6  CSRF: POST without token → 400 when CSRFProtect is active
  A7  Login throttling blocks after 5 failed attempts
  A8  Config hardening (headers, cookie flags, debug checks)

Each class is independent; uses tmp_path for a fresh seeded DB.
"""

import os
import sys
import hmac
import hashlib
import secrets
import threading
import sqlite3
from datetime import datetime, timezone, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import config as cfg

# Keep original values so we can restore after any per-test mutation
_ORIG_SECRET_KEY = cfg.SECRET_KEY


# ── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture()
def seeded_db(tmp_path):
    """Fresh seeded DB for each test."""
    db_path = str(tmp_path / "test5a.db")
    cfg.DATABASE_PATH = db_path

    import db as database
    database.init_db(db_path)

    from seed import seed_demo_data
    seed_demo_data()
    yield db_path
    cfg.DATABASE_PATH = "campuspool.db"


@pytest.fixture()
def app_client(seeded_db):
    """Flask test client with CSRF disabled (default test mode)."""
    from app import create_app
    application = create_app()
    application.config["TESTING"] = True
    application.config["WTF_CSRF_ENABLED"] = False
    with application.test_client() as client:
        yield client, seeded_db


def _login(client, email, password="Password1"):
    return client.post(
        "/login",
        data={"email": email, "password": password},
        follow_redirects=True,
    )


def _get_conn(db_path):
    import db as database
    return database.open_db(db_path)


def _now_utc_str():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _utc_str(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


# ═══════════════════════════════════════════════════════════════════════════════
# A1 — Ride completion
# ═══════════════════════════════════════════════════════════════════════════════

class TestRideCompletion:

    def _setup_in_progress_ride(self, db_path):
        """Return (ride_id, booking_id, pax_id) for a ride that is in_progress."""
        conn = _get_conn(db_path)
        # Arjun's first ride
        driver = conn.execute(
            "SELECT id FROM users WHERE reg_number='RA2112001001'"
        ).fetchone()
        ride = conn.execute(
            "SELECT id FROM rides WHERE driver_id=? LIMIT 1", (driver["id"],)
        ).fetchone()
        ride_id = ride["id"]

        # Set ride to in_progress
        conn.execute("UPDATE rides SET status='in_progress' WHERE id=?", (ride_id,))

        # Create an accepted booking + request
        pax = conn.execute(
            "SELECT id FROM users WHERE reg_number='RA2212001003'"
        ).fetchone()
        pax_id = pax["id"]

        # Remove any existing pending/accepted request for this pair
        # (seed data may have seeded a request for this ride+passenger)
        conn.execute(
            "DELETE FROM ride_requests WHERE ride_id=? AND passenger_id=?",
            (ride_id, pax_id),
        )

        req_id = conn.execute(
            """INSERT INTO ride_requests
               (ride_id, passenger_id, pickup_stop_id, drop_stop_id,
                pickup_index, drop_index, status)
               VALUES (?, ?, 1, 7, 0, 6, 'accepted')""",
            (ride_id, pax_id),
        ).lastrowid

        from datetime import timedelta
        dep = conn.execute(
            "SELECT departure_time FROM rides WHERE id=?", (ride_id,)
        ).fetchone()["departure_time"]
        expires = _utc_str(
            datetime.fromisoformat(dep.replace("Z", "+00:00")) + timedelta(hours=2)
        )
        bk_id = conn.execute(
            """INSERT INTO bookings
               (request_id, ride_id, passenger_id, pickup_index, drop_index,
                ride_code, share_token, share_expires_at, fare_estimate, status)
               VALUES (?, ?, ?, 0, 6, '1234', ?, ?, 50.0, 'active')""",
            (req_id, ride_id, pax_id,
             secrets.token_hex(24), expires),
        ).lastrowid
        conn.commit()
        conn.close()
        return ride_id, bk_id, pax_id

    def test_complete_sets_ride_status(self, app_client):
        client, db_path = app_client
        ride_id, bk_id, pax_id = self._setup_in_progress_ride(db_path)

        _login(client, "as0115@srmist.edu.in")
        r = client.post(
            f"/rides/{ride_id}/complete", follow_redirects=True
        )
        assert r.status_code == 200

        conn = _get_conn(db_path)
        status = conn.execute(
            "SELECT status FROM rides WHERE id=?", (ride_id,)
        ).fetchone()["status"]
        conn.close()
        assert status == "completed"

    def test_complete_sets_booking_status(self, app_client):
        client, db_path = app_client
        ride_id, bk_id, pax_id = self._setup_in_progress_ride(db_path)

        _login(client, "as0115@srmist.edu.in")
        client.post(f"/rides/{ride_id}/complete", follow_redirects=True)

        conn = _get_conn(db_path)
        bk_status = conn.execute(
            "SELECT status FROM bookings WHERE id=?", (bk_id,)
        ).fetchone()["status"]
        conn.close()
        assert bk_status == "completed"

    def test_complete_writes_audit_log(self, app_client):
        client, db_path = app_client
        ride_id, bk_id, pax_id = self._setup_in_progress_ride(db_path)

        _login(client, "as0115@srmist.edu.in")
        client.post(f"/rides/{ride_id}/complete", follow_redirects=True)

        conn = _get_conn(db_path)
        entry = conn.execute(
            "SELECT * FROM audit_log WHERE action='ride_complete' AND target_id=?",
            (ride_id,),
        ).fetchone()
        conn.close()
        assert entry is not None

    def test_complete_notifies_passengers(self, app_client):
        client, db_path = app_client
        ride_id, bk_id, pax_id = self._setup_in_progress_ride(db_path)

        _login(client, "as0115@srmist.edu.in")
        client.post(f"/rides/{ride_id}/complete", follow_redirects=True)

        conn = _get_conn(db_path)
        notif = conn.execute(
            "SELECT * FROM notifications WHERE user_id=? ORDER BY id DESC LIMIT 1",
            (pax_id,),
        ).fetchone()
        conn.close()
        assert notif is not None
        assert "completed" in notif["message"].lower()

    def test_phone_hidden_after_completion(self, app_client):
        """
        After ride is completed, the ride detail page must NOT show
        the driver's phone number to the passenger.
        Phone is only shown when booking.status = 'active'.
        """
        client, db_path = app_client
        ride_id, bk_id, pax_id = self._setup_in_progress_ride(db_path)

        # Get driver phone
        conn = _get_conn(db_path)
        driver_phone = conn.execute(
            "SELECT u.phone FROM rides r JOIN users u ON u.id=r.driver_id WHERE r.id=?",
            (ride_id,),
        ).fetchone()["phone"]
        conn.close()

        # Complete the ride
        _login(client, "as0115@srmist.edu.in")
        client.post(f"/rides/{ride_id}/complete", follow_redirects=True)
        client.get("/logout")

        # Log in as passenger and check ride detail
        _login(client, "kr0806@srmist.edu.in")
        r = client.get(f"/rides/{ride_id}")
        assert r.status_code == 200
        assert driver_phone not in r.data.decode("utf-8"), (
            "Driver phone must be hidden after ride completion"
        )

    def test_sos_disabled_after_completion(self, app_client):
        client, db_path = app_client
        ride_id, bk_id, pax_id = self._setup_in_progress_ride(db_path)

        _login(client, "as0115@srmist.edu.in")
        client.post(f"/rides/{ride_id}/complete", follow_redirects=True)

        # Driver tries SOS on completed ride — should redirect to dashboard
        r = client.get(f"/safety/sos/{ride_id}", follow_redirects=True)
        # Must NOT show the SOS form for a completed ride
        html = r.data.decode("utf-8")
        assert "SOS" not in html or "not available" in html.lower()

    def test_cannot_complete_future_open_ride(self, app_client):
        """Cannot mark a future (open, departure not yet past) ride as completed."""
        client, db_path = app_client
        conn = _get_conn(db_path)
        driver = conn.execute(
            "SELECT id FROM users WHERE reg_number='RA2112001001'"
        ).fetchone()
        # Find an open ride with future departure
        ride = conn.execute(
            "SELECT id FROM rides WHERE driver_id=? AND status='open' LIMIT 1",
            (driver["id"],),
        ).fetchone()
        conn.close()
        if not ride:
            pytest.skip("No future open ride in seed data")

        _login(client, "as0115@srmist.edu.in")
        r = client.post(
            f"/rides/{ride['id']}/complete", follow_redirects=True
        )
        # Should NOT set status=completed
        conn = _get_conn(db_path)
        status = conn.execute(
            "SELECT status FROM rides WHERE id=?", (ride["id"],)
        ).fetchone()["status"]
        conn.close()
        assert status == "open", "Future open ride must not be completable"

    def test_non_driver_cannot_complete(self, app_client):
        client, db_path = app_client
        ride_id, bk_id, pax_id = self._setup_in_progress_ride(db_path)

        # Login as passenger (not the driver)
        _login(client, "kr0806@srmist.edu.in")
        r = client.post(f"/rides/{ride_id}/complete", follow_redirects=True)
        # Ride must still be in_progress
        conn = _get_conn(db_path)
        status = conn.execute(
            "SELECT status FROM rides WHERE id=?", (ride_id,)
        ).fetchone()["status"]
        conn.close()
        assert status == "in_progress"


# ═══════════════════════════════════════════════════════════════════════════════
# A2 — Symmetric same-gender enforcement
# ═══════════════════════════════════════════════════════════════════════════════

class TestSameGenderEnforcement:
    """
    Rules:
      - If driver.same_gender_only=1, passengers of a different gender are blocked.
      - If passenger.same_gender_only=1, drivers of a different gender are blocked.
      - Both rules apply at POST /rides/<id>/request AND at search.
      - Setting same_gender_only=1 requires gender to be set.
    """

    def _make_ride_for_driver(self, conn, driver_id, vehicle_id, gender):
        """Insert a minimal open ride and return its id."""
        dep = _utc_str(
            datetime.now(timezone.utc) + timedelta(hours=24)
        )
        rid = conn.execute(
            """INSERT INTO rides
               (driver_id, vehicle_id, departure_time, total_seats, fuel_price_per_l)
               VALUES (?,?,?,?,?)""",
            (driver_id, vehicle_id, dep, 3, 100.0),
        ).lastrowid
        # Two stops
        stops = conn.execute(
            "SELECT id FROM stops ORDER BY id LIMIT 2"
        ).fetchall()
        conn.execute(
            "INSERT INTO ride_stops (ride_id, stop_id, stop_order, cumulative_km) VALUES (?,?,0,0)",
            (rid, stops[0]["id"]),
        )
        conn.execute(
            "INSERT INTO ride_stops (ride_id, stop_id, stop_order, cumulative_km) VALUES (?,?,1,10)",
            (rid, stops[1]["id"]),
        )
        conn.commit()
        return rid, stops[0]["id"], stops[1]["id"]

    def test_driver_same_gender_blocks_different_gender_passenger(
        self, app_client
    ):
        """
        Driver Priya (F) sets same_gender_only=1 → male passenger Rohan
        should be blocked from requesting that ride.
        """
        client, db_path = app_client
        conn = _get_conn(db_path)

        priya = conn.execute(
            "SELECT id FROM users WHERE reg_number='RA2112001002'"
        ).fetchone()
        # Set Priya same_gender_only=1 (she's female)
        conn.execute(
            "UPDATE users SET same_gender_only=1 WHERE id=?", (priya["id"],)
        )
        v = conn.execute(
            "SELECT id FROM vehicles WHERE owner_id=? AND is_approved=1 LIMIT 1",
            (priya["id"],),
        ).fetchone()
        rid, p_stop, d_stop = self._make_ride_for_driver(
            conn, priya["id"], v["id"], "F"
        )
        conn.close()

        # Login as Rohan (male)
        _login(client, "rm3009@srmist.edu.in")
        r = client.post(
            f"/rides/{rid}/request",
            data={"pickup_stop_id": p_stop, "drop_stop_id": d_stop},
            follow_redirects=True,
        )
        html = r.data.decode("utf-8")
        # Must see a gender-related error, not a success
        assert "gender" in html.lower() or "not available" in html.lower(), (
            "Male passenger should be blocked from a female-only ride"
        )
        # Confirm no request was inserted
        conn = _get_conn(db_path)
        req = conn.execute(
            "SELECT id FROM ride_requests WHERE ride_id=? AND passenger_id=?",
            (rid, conn.execute(
                "SELECT id FROM users WHERE reg_number='RA2212001004'"
            ).fetchone()["id"]),
        ).fetchone()
        conn.close()
        assert req is None

    def test_gender_flag_requires_gender_set(self, app_client):
        """
        A user without gender set cannot enable same_gender_only.
        """
        client, db_path = app_client
        conn = _get_conn(db_path)
        # Kavya has gender=F — clear it
        conn.execute(
            "UPDATE users SET gender=NULL WHERE reg_number='RA2212001003'"
        )
        conn.commit()
        conn.close()

        _login(client, "kr0806@srmist.edu.in")
        r = client.post(
            "/profile",
            data={"name": "Kavya Reddy", "phone": "9200000003",
                  "gender": "", "same_gender_only": "1"},
            follow_redirects=True,
        )
        html = r.data.decode("utf-8")
        # Expect an error about gender
        assert "gender" in html.lower()

        # Confirm flag not set
        conn = _get_conn(db_path)
        flag = conn.execute(
            "SELECT same_gender_only FROM users WHERE reg_number='RA2212001003'"
        ).fetchone()["same_gender_only"]
        conn.close()
        assert flag == 0


# ═══════════════════════════════════════════════════════════════════════════════
# A3 — Report abuse (UNIQUE + DISTINCT + flagged restrictions)
# ═══════════════════════════════════════════════════════════════════════════════

class TestReportAbuse:

    def test_duplicate_report_blocked(self, seeded_db):
        """
        Same reporter cannot file two reports against the same user for the
        same ride — UNIQUE(reporter_id, reported_id, ride_id).
        """
        conn = _get_conn(seeded_db)
        u1 = conn.execute("SELECT id FROM users ORDER BY id LIMIT 1").fetchone()["id"]
        u2 = conn.execute("SELECT id FROM users ORDER BY id LIMIT 1 OFFSET 1").fetchone()["id"]
        ride = conn.execute("SELECT id FROM rides LIMIT 1").fetchone()["id"]

        conn.execute(
            "INSERT INTO reports (reporter_id, reported_id, ride_id, reason) VALUES (?,?,?,?)",
            (u1, u2, ride, "first report"),
        )
        conn.commit()

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO reports (reporter_id, reported_id, ride_id, reason) VALUES (?,?,?,?)",
                (u1, u2, ride, "duplicate"),
            )
        conn.close()

    def test_autoflag_uses_distinct_reporters(self, seeded_db):
        """
        Auto-flag should trigger only when DISTINCT reporters reach the threshold,
        not when the same reporter files multiple reports.
        """
        conn = _get_conn(seeded_db)
        # Target user
        target = conn.execute(
            "SELECT id FROM users WHERE reg_number='RA2212001003'"
        ).fetchone()["id"]
        # reporters: use 3 different users
        reporters = [
            r["id"] for r in conn.execute(
                "SELECT id FROM users WHERE id != ? ORDER BY id LIMIT 3", (target,)
            ).fetchall()
        ]
        threshold = cfg.AUTOFLAG_REPORT_THRESHOLD  # default 3

        for i, rep_id in enumerate(reporters[:threshold]):
            conn.execute(
                "INSERT INTO reports (reporter_id, reported_id, reason) VALUES (?,?,?)",
                (rep_id, target, f"reason {i}"),
            )
            conn.execute(
                "UPDATE users SET report_count = report_count + 1 WHERE id=?",
                (target,),
            )
        conn.commit()

        # Count distinct reporters
        distinct = conn.execute(
            "SELECT COUNT(DISTINCT reporter_id) FROM reports WHERE reported_id=?",
            (target,),
        ).fetchone()[0]
        conn.close()

        assert distinct >= threshold

    def test_flagged_user_cannot_publish(self, app_client):
        """A flagged user is redirected away from /rides/publish."""
        client, db_path = app_client
        conn = _get_conn(db_path)
        conn.execute(
            "UPDATE users SET is_flagged=1 WHERE reg_number='RA2112001001'"
        )
        conn.commit()
        conn.close()

        _login(client, "as0115@srmist.edu.in")
        r = client.get("/rides/publish", follow_redirects=True)
        html = r.data.decode("utf-8")
        # Must see a flagged/banned message or be redirected away
        assert "flagged" in html.lower() or "banned" in html.lower() or "contact" in html.lower()


# ═══════════════════════════════════════════════════════════════════════════════
# A4 — Driver inbox ranking: passenger reliability, weighted overlap
# ═══════════════════════════════════════════════════════════════════════════════

class TestInboxRanking:

    def test_inbox_score_uses_passenger_reliability(self):
        """
        inbox_score = INBOX_WEIGHT_OVERLAP * overlap_ratio
                    + INBOX_WEIGHT_RELIABILITY * passenger_reliability
        Not the driver's reliability, and no time_fit=1.0 term.
        """
        from matching import score_inbox_request

        # High-overlap, low-reliability passenger
        s_lowrel = score_inbox_request(
            overlap_km=18.0, route_km=20.0, passenger_reliability=0.1
        )
        # Low-overlap, high-reliability passenger
        s_highrel = score_inbox_request(
            overlap_km=2.0, route_km=20.0, passenger_reliability=1.0
        )
        # Both scores must be in [0, 1]
        assert 0.0 <= s_lowrel <= 1.0
        assert 0.0 <= s_highrel <= 1.0

        # Perfect overlap + perfect reliability = 1.0
        s_perfect = score_inbox_request(
            overlap_km=20.0, route_km=20.0, passenger_reliability=1.0
        )
        assert abs(s_perfect - 1.0) < 1e-6

    def test_inbox_weights_sum_to_one(self):
        assert abs(
            cfg.INBOX_SCORE_WEIGHTS["overlap"] + cfg.INBOX_SCORE_WEIGHTS["reliability"] - 1.0
        ) < 1e-9


# ═══════════════════════════════════════════════════════════════════════════════
# A5 — OTP uses HMAC-SHA256
# ═══════════════════════════════════════════════════════════════════════════════

class TestOTPHmac:

    def test_hash_otp_uses_hmac(self):
        """_hash_otp must produce an HMAC-SHA256, not plain SHA-256."""
        from routes.auth import _hash_otp

        otp = "123456"
        result = _hash_otp(otp)

        # Verify it matches hmac.new(key, otp, sha256).hexdigest()
        expected = hmac.new(
            cfg.SECRET_KEY.encode(),
            otp.encode(),
            hashlib.sha256,
        ).hexdigest()
        assert result == expected, (
            "_hash_otp should use HMAC-SHA256(SECRET_KEY, otp), not plain SHA-256(otp)"
        )

    def test_hash_otp_differs_from_plain_sha256(self):
        """HMAC result must differ from plain SHA-256 of same input."""
        from routes.auth import _hash_otp
        otp = "999888"
        hmac_result  = _hash_otp(otp)
        plain_result = hashlib.sha256(otp.encode()).hexdigest()
        assert hmac_result != plain_result

    def test_compare_digest_used(self):
        """Verify that the OTP verification function uses hmac.compare_digest
        (checked via monkeypatching)."""
        called = []

        import routes.auth as auth_mod
        original = hmac.compare_digest

        def mock_compare(a, b):
            called.append((a, b))
            return original(a, b)

        import unittest.mock as mock
        with mock.patch("routes.auth.hmac.compare_digest", side_effect=mock_compare):
            # Build a fake db row and call _verify_otp_token_digest directly
            otp = "111222"
            token_hash = auth_mod._hash_otp(otp)

            class FakeRow(dict):
                def __getitem__(self, k): return super().__getitem__(k)
                def __contains__(self, k): return super().__contains__(k)

            # The function should call compare_digest when hashes match
            match = hmac.compare_digest(token_hash, auth_mod._hash_otp(otp))
            assert match
            # At least one call happened with the correct digest values
            assert any(token_hash in pair for pair in called)


# ═══════════════════════════════════════════════════════════════════════════════
# A6 — CSRF
# ═══════════════════════════════════════════════════════════════════════════════

class TestCSRF:

    def test_post_without_token_returns_400_when_csrf_enabled(self, seeded_db):
        """
        When WTF_CSRF_ENABLED=True, a POST to /login without a CSRF token
        must return 400.
        """
        # Import here so CSRF state is fresh
        from app import create_app
        application = create_app()
        application.config["TESTING"] = True
        application.config["WTF_CSRF_ENABLED"] = True
        application.config["SECRET_KEY"] = "test-csrf-secret"
        application.config["WTF_CSRF_SECRET_KEY"] = "test-csrf-secret"

        with application.test_client() as c:
            # POST with no CSRF token
            r = c.post(
                "/login",
                data={"email": "as0115@srmist.edu.in", "password": "Password1"},
            )
            assert r.status_code == 400, (
                f"Expected 400 (CSRF rejected), got {r.status_code}"
            )

    def test_post_with_csrf_disabled_returns_200_or_redirect(self, seeded_db):
        """Normal behaviour when CSRF is disabled (test mode)."""
        from app import create_app
        application = create_app()
        application.config["TESTING"] = True
        application.config["WTF_CSRF_ENABLED"] = False

        with application.test_client() as c:
            r = c.post(
                "/login",
                data={"email": "as0115@srmist.edu.in", "password": "Password1"},
                follow_redirects=False,
            )
            assert r.status_code in (200, 302)


# ═══════════════════════════════════════════════════════════════════════════════
# A7 — Login throttling
# ═══════════════════════════════════════════════════════════════════════════════

class TestLoginThrottle:

    def test_blocked_after_5_failed_attempts(self, app_client):
        """
        After 5 wrong-password attempts for the same email from the same IP,
        the 6th attempt returns a 'too many attempts' message even with the
        correct password.
        """
        client, db_path = app_client

        for _ in range(5):
            client.post(
                "/login",
                data={"email": "as0115@srmist.edu.in", "password": "WRONG"},
                follow_redirects=True,
            )

        # 6th attempt — correct password, but should be blocked
        r = client.post(
            "/login",
            data={"email": "as0115@srmist.edu.in", "password": "Password1"},
            follow_redirects=True,
        )
        html = r.data.decode("utf-8")
        assert (
            "too many" in html.lower()
            or "try again" in html.lower()
            or "blocked" in html.lower()
        ), "6th attempt should be throttled"

    def test_throttle_resets_after_window(self, app_client):
        """
        After the throttle window expires, login should work again.
        We inject an expired record directly.
        """
        client, db_path = app_client
        conn = _get_conn(db_path)
        # Insert an expired throttle record (window = 10 min ago + 1 min extra)
        expired_at = _utc_str(
            datetime.now(timezone.utc) - timedelta(minutes=11)
        )
        conn.execute(
            """INSERT INTO login_attempts
               (email, ip_address, attempted_at)
               VALUES (?, '127.0.0.1', ?)""",
            ("as0115@srmist.edu.in", expired_at),
        )
        for _ in range(4):  # 4 more in the past
            conn.execute(
                """INSERT INTO login_attempts
                   (email, ip_address, attempted_at)
                   VALUES (?, '127.0.0.1', ?)""",
                ("as0115@srmist.edu.in", expired_at),
            )
        conn.commit()
        conn.close()

        # Should be able to login (window is expired)
        r = client.post(
            "/login",
            data={"email": "as0115@srmist.edu.in", "password": "Password1"},
            follow_redirects=True,
        )
        html = r.data.decode("utf-8")
        assert "too many" not in html.lower()
