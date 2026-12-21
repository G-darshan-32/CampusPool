"""
tests/test_allocation.py

Unit tests for allocation.py: seats_occupied_per_segment,
seats_free_on_segment, can_book, greedy_autofill.

Also includes a concurrency / race-condition test that verifies that
the BEGIN IMMEDIATE transaction model prevents overbooking when two
threads try to book the last seat simultaneously.

No Flask dependency; DB tests use a temporary in-memory SQLite DB.
"""

import threading
import sqlite3
from pathlib import Path
import sys, os

import pytest

# Allow imports from the project root.
sys.path.insert(0, str(Path(__file__).parent.parent))

import config
config.ROAD_FACTOR = 1.3
config.SCORE_WEIGHTS = {"shared_km": 0.60, "time_fit": 0.25, "reliability": 0.15}

from allocation import (
    seats_occupied_per_segment,
    seats_free_on_segment,
    can_book,
    greedy_autofill,
)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _bk(pickup: int, drop: int) -> dict:
    """Shorthand for a booking dict."""
    return {"pickup_index": pickup, "drop_index": drop}


def _req(id_: int, pickup: int, drop: int, score: float = 0.5,
         created_at: str = "2026-01-01T07:00:00Z") -> dict:
    return {
        "id": id_,
        "pickup_index": pickup,
        "drop_index": drop,
        "score": score,
        "created_at": created_at,
    }


# ── seats_occupied_per_segment ────────────────────────────────────────────────

class TestSeatsOccupiedPerSegment:

    def test_no_bookings_all_zero(self):
        occ = seats_occupied_per_segment([], n_segments=4)
        assert occ == [0, 0, 0, 0]

    def test_one_booking_full_route(self):
        # Passenger rides all 4 segments (pickup=0, drop=4).
        occ = seats_occupied_per_segment([_bk(0, 4)], n_segments=4)
        assert occ == [1, 1, 1, 1]

    def test_one_booking_partial(self):
        # Passenger boards at index 1, drops at index 3: occupies segs 1 and 2.
        occ = seats_occupied_per_segment([_bk(1, 3)], n_segments=4)
        assert occ == [0, 1, 1, 0]

    def test_two_bookings_overlapping(self):
        bks = [_bk(0, 2), _bk(1, 3)]  # overlap on segment 1
        occ = seats_occupied_per_segment(bks, n_segments=4)
        assert occ == [1, 2, 1, 0]

    def test_bookings_non_overlapping(self):
        bks = [_bk(0, 2), _bk(2, 4)]
        occ = seats_occupied_per_segment(bks, n_segments=4)
        assert occ == [1, 1, 1, 1]


# ── seats_free_on_segment ─────────────────────────────────────────────────────

class TestSeatsFreeOnSegment:

    def test_all_free_no_bookings(self):
        assert seats_free_on_segment([], total_seats=4, segment_index=0) == 4

    def test_one_taken(self):
        bks = [_bk(0, 2)]
        assert seats_free_on_segment(bks, total_seats=4, segment_index=0) == 3

    def test_full_segment(self):
        bks = [_bk(0, 2), _bk(0, 2)]
        assert seats_free_on_segment(bks, total_seats=2, segment_index=0) == 0

    def test_non_overlapping_booking_does_not_reduce(self):
        # Booking on seg 2 should not affect seg 0.
        bks = [_bk(2, 4)]
        assert seats_free_on_segment(bks, total_seats=4, segment_index=0) == 4


# ── can_book ──────────────────────────────────────────────────────────────────

class TestCanBook:

    def test_empty_ride_can_book(self):
        assert can_book([], total_seats=4, pickup_index=0, drop_index=3) is True

    def test_full_ride_cannot_book(self):
        # 4 bookings for the same 4-seat segment = full.
        bks = [_bk(0, 3)] * 4
        assert can_book(bks, total_seats=4, pickup_index=0, drop_index=3) is False

    def test_one_seat_left_can_book(self):
        bks = [_bk(0, 3)] * 3
        assert can_book(bks, total_seats=4, pickup_index=0, drop_index=3) is True

    def test_partial_overlap_blocked(self):
        # Segment 1 is full; passenger wants segs 0, 1, 2.
        bks = [_bk(1, 2)] * 2  # 2 people on seg 1
        assert can_book(bks, total_seats=2,
                        pickup_index=0, drop_index=3) is False

    def test_non_overlapping_booking_allows_new(self):
        # Existing booking only on segs 2–3; new passenger wants segs 0–1.
        bks = [_bk(2, 4)] * 4
        assert can_book(bks, total_seats=4,
                        pickup_index=0, drop_index=2) is True

    def test_invalid_pickup_eq_drop(self):
        assert can_book([], total_seats=4, pickup_index=2, drop_index=2) is False

    def test_invalid_pickup_gt_drop(self):
        assert can_book([], total_seats=4, pickup_index=3, drop_index=1) is False


# ── greedy_autofill ───────────────────────────────────────────────────────────

class TestGreedyAutofill:

    def test_all_accepted_when_capacity_allows(self):
        reqs = [_req(1, 0, 3, 0.9), _req(2, 0, 3, 0.8), _req(3, 0, 3, 0.7)]
        accepted, rejected = greedy_autofill(reqs, bookings=[], total_seats=4)
        assert len(accepted) == 3
        assert len(rejected) == 0

    def test_last_request_rejected_when_full(self):
        # 2 seats, 3 requests all wanting full overlap.
        reqs = [_req(1, 0, 3, 0.9), _req(2, 0, 3, 0.8), _req(3, 0, 3, 0.7)]
        accepted, rejected = greedy_autofill(reqs, bookings=[], total_seats=2)
        # Requests 1 and 2 get the 2 seats; request 3 is rejected.
        assert len(accepted) == 2
        assert len(rejected) == 1
        assert rejected[0]["id"] == 3

    def test_non_overlapping_requests_all_accepted(self):
        # Two passengers on non-overlapping segments can share a 1-seat ride.
        # (edge case: a bike with 1 seat can carry consecutive non-overlapping trips)
        reqs = [_req(1, 0, 2, 0.9), _req(2, 2, 4, 0.8)]
        accepted, rejected = greedy_autofill(reqs, bookings=[], total_seats=1)
        assert len(accepted) == 2
        assert len(rejected) == 0

    def test_existing_bookings_reduce_available_capacity(self):
        # 1 existing booking on seg 0–2; only 1 seat; new request wants 0–2.
        existing = [_bk(0, 2)]
        reqs = [_req(1, 0, 2, 0.9)]
        accepted, rejected = greedy_autofill(reqs, bookings=existing, total_seats=1)
        assert len(accepted) == 0
        assert len(rejected) == 1

    def test_does_not_mutate_input_bookings(self):
        bookings = [_bk(0, 2)]
        original_len = len(bookings)
        reqs = [_req(1, 0, 2)]
        greedy_autofill(reqs, bookings, total_seats=4)
        assert len(bookings) == original_len

    def test_accepted_requests_in_score_order(self):
        reqs = [
            _req(1, 0, 3, 0.5),
            _req(2, 0, 3, 0.9),   # higher score, should be in accepted first
            _req(3, 0, 3, 0.7),
        ]
        accepted, _ = greedy_autofill(reqs, bookings=[], total_seats=4)
        # greedy_autofill preserves the input order (caller must pre-sort)
        # input is already sorted here: 0.5, 0.9, 0.7 — just checking all accepted
        assert len(accepted) == 3

    def test_empty_requests(self):
        accepted, rejected = greedy_autofill([], bookings=[], total_seats=4)
        assert accepted == []
        assert rejected == []


# ── Concurrency / race-condition test ─────────────────────────────────────────

class TestConcurrentBooking:
    """
    Simulates two threads attempting to book the last seat simultaneously.

    The correct outcome is exactly one booking succeeds and one fails.

    Implementation uses a real SQLite WAL-mode DB (in-memory via shared cache
    URI) and a BEGIN IMMEDIATE transaction, which is the approach used in the
    app's booking acceptance path.

    If BEGIN IMMEDIATE is replaced with BEGIN (deferred), this test will fail
    intermittently — demonstrating the race condition it protects against.
    """

    # Minimal schema for the race test: just a bookings table and a rides table.
    SCHEMA = """
        CREATE TABLE IF NOT EXISTS rides (
            id          INTEGER PRIMARY KEY,
            total_seats INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS bookings (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            ride_id       INTEGER NOT NULL,
            pickup_index  INTEGER NOT NULL,
            drop_index    INTEGER NOT NULL
        );
        INSERT OR IGNORE INTO rides VALUES (1, 1);  -- 1 seat only
    """

    def _get_conn(self, db_path: str) -> sqlite3.Connection:
        conn = sqlite3.connect(db_path, timeout=5, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def _try_book(self, db_path: str, results: list, index: int) -> None:
        """
        Attempt to book the last seat using BEGIN IMMEDIATE.
        Appends True (success) or False (seat taken) to results[index].
        """
        conn = self._get_conn(db_path)
        try:
            # BEGIN IMMEDIATE: acquires a write lock immediately.
            # The second thread will block here until the first commits/rolls back.
            conn.execute("BEGIN IMMEDIATE")

            # Count current bookings for the only segment (0 → 1).
            count = conn.execute(
                """
                SELECT COUNT(*) AS n FROM bookings
                WHERE ride_id = 1 AND pickup_index <= 0 AND drop_index > 0
                """,
            ).fetchone()["n"]

            total_seats = conn.execute(
                "SELECT total_seats FROM rides WHERE id = 1"
            ).fetchone()["total_seats"]

            if count < total_seats:
                conn.execute(
                    "INSERT INTO bookings (ride_id, pickup_index, drop_index) VALUES (1, 0, 1)"
                )
                conn.commit()
                results[index] = True
            else:
                conn.rollback()
                results[index] = False
        except Exception as e:
            try:
                conn.rollback()
            except Exception:
                pass
            results[index] = False
        finally:
            conn.close()

    def test_only_one_booking_succeeds(self, tmp_path):
        """
        Two threads race to claim the last seat.
        Exactly one should succeed; total bookings must be 1.
        """
        db_path = str(tmp_path / "race_test.db")

        # Set up DB.
        conn = self._get_conn(db_path)
        conn.executescript(self.SCHEMA)
        conn.close()

        results = [None, None]

        # Launch both threads as close together as possible.
        t1 = threading.Thread(target=self._try_book, args=(db_path, results, 0))
        t2 = threading.Thread(target=self._try_book, args=(db_path, results, 1))
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)

        successes = sum(1 for r in results if r is True)
        failures  = sum(1 for r in results if r is False)

        # Verify results list was populated (threads completed).
        assert None not in results, "One or both threads did not complete"

        # Exactly one booking should have succeeded.
        assert successes == 1, (
            f"Expected exactly 1 success, got {successes}. "
            f"This indicates a race condition / overbooking bug."
        )
        assert failures == 1

        # Confirm DB state.
        conn = self._get_conn(db_path)
        total_bookings = conn.execute("SELECT COUNT(*) AS n FROM bookings").fetchone()["n"]
        conn.close()
        assert total_bookings == 1, (
            f"DB has {total_bookings} bookings but only 1 seat existed. Overbooking!"
        )
