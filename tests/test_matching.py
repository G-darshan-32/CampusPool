"""
tests/test_matching.py

Unit tests for matching.py: haversine, road_distance, stops_on_route,
segment_overlap_km, time_fit_score, score_request, rank_requests.

No DB or Flask dependency — matching.py is pure Python.
"""

import math
from datetime import datetime, timezone, timedelta

import pytest

# We test against config defaults, so set them before importing.
import config
config.ROAD_FACTOR = 1.3
config.SCORE_WEIGHTS = {"shared_km": 0.60, "time_fit": 0.25, "reliability": 0.15}

from matching import (
    haversine_km,
    road_distance,
    stops_on_route,
    segment_overlap_km,
    route_total_km,
    time_fit_score,
    score_request,
    build_score_breakdown,
    rank_requests,
)


# ── Fixtures: a simple 4-stop route ──────────────────────────────────────────
# Stops: A(0 km) → B(3 km) → C(8 km) → D(22 km) → E(24 km)
# Stop IDs: 1, 2, 3, 4, 5

RIDE_STOPS_4 = [
    {"stop_id": 1, "stop_order": 0, "cumulative_km": 0.0},
    {"stop_id": 2, "stop_order": 1, "cumulative_km": 3.0},
    {"stop_id": 3, "stop_order": 2, "cumulative_km": 8.0},
    {"stop_id": 4, "stop_order": 3, "cumulative_km": 22.0},
    {"stop_id": 5, "stop_order": 4, "cumulative_km": 24.0},
]


# ── haversine_km ──────────────────────────────────────────────────────────────

class TestHaversine:

    def test_same_point_is_zero(self):
        assert haversine_km(13.0, 80.0, 13.0, 80.0) == pytest.approx(0.0)

    def test_known_distance_guindy_to_tambaram(self):
        # Guindy (13.0067, 80.2206) → Tambaram (12.9249, 80.1178)
        # Straight-line ≈ 13–14 km.
        d = haversine_km(13.0067, 80.2206, 12.9249, 80.1178)
        assert 12.0 < d < 16.0, f"Expected ~13 km, got {d:.2f}"

    def test_symmetry(self):
        """Distance A→B must equal distance B→A."""
        d1 = haversine_km(13.0, 80.0, 12.9, 80.1)
        d2 = haversine_km(12.9, 80.1, 13.0, 80.0)
        assert d1 == pytest.approx(d2)

    def test_positive(self):
        d = haversine_km(12.0, 79.0, 13.0, 80.0)
        assert d > 0

    def test_road_distance_applies_factor(self):
        """road_distance should be haversine × ROAD_FACTOR."""
        lat1, lng1, lat2, lng2 = 13.0, 80.0, 12.9, 80.1
        expected = haversine_km(lat1, lng1, lat2, lng2) * config.ROAD_FACTOR
        assert road_distance(lat1, lng1, lat2, lng2) == pytest.approx(expected)


# ── stops_on_route ────────────────────────────────────────────────────────────

class TestStopsOnRoute:

    def test_valid_forward(self):
        result = stops_on_route(RIDE_STOPS_4, pickup_stop_id=1, drop_stop_id=5)
        assert result == (0, 4)

    def test_midway_valid(self):
        result = stops_on_route(RIDE_STOPS_4, pickup_stop_id=2, drop_stop_id=4)
        assert result == (1, 3)

    def test_reverse_direction_returns_none(self):
        """Passenger wants to go from stop 4 to stop 2: wrong direction."""
        result = stops_on_route(RIDE_STOPS_4, pickup_stop_id=4, drop_stop_id=2)
        assert result is None

    def test_same_stop_returns_none(self):
        result = stops_on_route(RIDE_STOPS_4, pickup_stop_id=3, drop_stop_id=3)
        assert result is None

    def test_missing_pickup_returns_none(self):
        result = stops_on_route(RIDE_STOPS_4, pickup_stop_id=99, drop_stop_id=5)
        assert result is None

    def test_missing_drop_returns_none(self):
        result = stops_on_route(RIDE_STOPS_4, pickup_stop_id=1, drop_stop_id=99)
        assert result is None

    def test_both_missing_returns_none(self):
        result = stops_on_route(RIDE_STOPS_4, pickup_stop_id=98, drop_stop_id=99)
        assert result is None


# ── segment_overlap_km ────────────────────────────────────────────────────────

class TestSegmentOverlapKm:

    def test_full_route(self):
        km = segment_overlap_km(RIDE_STOPS_4, pickup_index=0, drop_index=4)
        assert km == pytest.approx(24.0)

    def test_first_segment_only(self):
        km = segment_overlap_km(RIDE_STOPS_4, pickup_index=0, drop_index=1)
        assert km == pytest.approx(3.0)

    def test_last_segment_only(self):
        km = segment_overlap_km(RIDE_STOPS_4, pickup_index=3, drop_index=4)
        assert km == pytest.approx(2.0)

    def test_middle_segment(self):
        # stop_order 1 (3 km) → stop_order 3 (22 km) = 19 km
        km = segment_overlap_km(RIDE_STOPS_4, pickup_index=1, drop_index=3)
        assert km == pytest.approx(19.0)

    def test_route_total_km(self):
        assert route_total_km(RIDE_STOPS_4) == pytest.approx(24.0)


# ── time_fit_score ────────────────────────────────────────────────────────────

class TestTimeFitScore:

    def _dt(self, offset_minutes: int) -> datetime:
        base = datetime(2026, 1, 1, 7, 30, tzinfo=timezone.utc)
        return base + timedelta(minutes=offset_minutes)

    def test_exact_match_is_one(self):
        t = self._dt(0)
        assert time_fit_score(t, t, window_minutes=60) == pytest.approx(1.0)

    def test_half_window_is_half(self):
        ride    = self._dt(0)
        desired = self._dt(30)   # 30 min difference, window=60
        assert time_fit_score(ride, desired, window_minutes=60) == pytest.approx(0.5)

    def test_at_window_boundary_is_zero(self):
        ride    = self._dt(0)
        desired = self._dt(60)
        assert time_fit_score(ride, desired, window_minutes=60) == pytest.approx(0.0)

    def test_outside_window_is_zero(self):
        ride    = self._dt(0)
        desired = self._dt(90)
        assert time_fit_score(ride, desired, window_minutes=60) == 0.0

    def test_negative_offset_same_as_positive(self):
        """score is symmetric around desired time."""
        ride    = self._dt(0)
        early   = self._dt(-30)   # ride 30 min before desired
        late    = self._dt(30)    # ride 30 min after desired
        assert time_fit_score(ride, early, 60) == pytest.approx(
               time_fit_score(ride, late,  60))


# ── score_request ─────────────────────────────────────────────────────────────

class TestScoreRequest:

    def test_perfect_match(self):
        # 100% overlap, perfect time, perfect reliability
        s = score_request(overlap_km=24.0, route_km=24.0,
                          time_fit=1.0, driver_reliability=1.0)
        assert s == pytest.approx(1.0)

    def test_zero_overlap_still_scores_time_and_reliability(self):
        s = score_request(overlap_km=0.0, route_km=24.0,
                          time_fit=1.0, driver_reliability=1.0)
        expected = 0.0 * 0.60 + 1.0 * 0.25 + 1.0 * 0.15
        assert s == pytest.approx(expected)

    def test_weights_sum(self):
        """The three weight values in config must sum to 1.0."""
        total = sum(config.SCORE_WEIGHTS.values())
        assert total == pytest.approx(1.0, abs=1e-9)

    def test_zero_route_km_returns_zero(self):
        s = score_request(overlap_km=5.0, route_km=0.0,
                          time_fit=1.0, driver_reliability=1.0)
        assert s == 0.0

    def test_clamped_to_one(self):
        # Artificially pass values > 1 to trigger clamping.
        s = score_request(overlap_km=100.0, route_km=1.0,
                          time_fit=2.0, driver_reliability=2.0)
        assert s <= 1.0

    def test_clamped_to_zero(self):
        s = score_request(overlap_km=0.0, route_km=1.0,
                          time_fit=0.0, driver_reliability=0.0)
        assert s >= 0.0

    def test_partial_overlap(self):
        # 50% overlap, 80% time fit, 90% reliability
        # = 0.60*0.5 + 0.25*0.8 + 0.15*0.9 = 0.30 + 0.20 + 0.135 = 0.635
        s = score_request(overlap_km=12.0, route_km=24.0,
                          time_fit=0.8, driver_reliability=0.9)
        assert s == pytest.approx(0.635, abs=1e-6)


# ── build_score_breakdown ─────────────────────────────────────────────────────

class TestBuildScoreBreakdown:

    def test_breakdown_total_matches_score(self):
        overlap_km, route_km, time_fit, rel = 12.0, 24.0, 0.8, 0.9
        expected_score = score_request(overlap_km, route_km, time_fit, rel)
        bd = build_score_breakdown(overlap_km, route_km, time_fit, rel)
        assert bd["total"] == pytest.approx(expected_score, abs=0.001)

    def test_breakdown_has_all_keys(self):
        bd = build_score_breakdown(10.0, 20.0, 0.5, 0.8)
        for key in ("shared_km_pct", "shared_km_component",
                    "time_fit_pct", "time_fit_component",
                    "reliability_pct", "reliability_component", "total"):
            assert key in bd

    def test_zero_route_returns_zero_total(self):
        bd = build_score_breakdown(10.0, 0.0, 0.5, 0.8)
        assert bd["total"] == 0.0


# ── rank_requests ─────────────────────────────────────────────────────────────

class TestRankRequests:

    def _req(self, id_, score, created_at="2026-01-01T07:00:00Z"):
        return {"id": id_, "score": score, "created_at": created_at}

    def test_sorted_by_score_desc(self):
        reqs = [
            self._req(1, 0.5),
            self._req(2, 0.9),
            self._req(3, 0.7),
        ]
        ranked = rank_requests(reqs)
        assert [r["id"] for r in ranked] == [2, 3, 1]

    def test_tie_broken_by_earlier_created_at(self):
        reqs = [
            self._req(1, 0.8, "2026-01-01T08:00:00Z"),  # later
            self._req(2, 0.8, "2026-01-01T07:00:00Z"),  # earlier
        ]
        ranked = rank_requests(reqs)
        assert ranked[0]["id"] == 2   # earlier request wins tie

    def test_does_not_mutate_input(self):
        reqs = [self._req(1, 0.5), self._req(2, 0.9)]
        original_order = [r["id"] for r in reqs]
        rank_requests(reqs)
        assert [r["id"] for r in reqs] == original_order

    def test_empty_list(self):
        assert rank_requests([]) == []

    def test_single_item(self):
        reqs = [self._req(1, 0.5)]
        assert rank_requests(reqs) == reqs


# ── Reverse direction: search result for southbound vs northbound ride ────────

class TestReverseDirection:
    """
    A passenger searching for a southbound trip (Pallavaram → SRM KTR)
    should NOT match a northbound ride (SRM KTR → Pallavaram).
    stops_on_route returns None when pickup comes after drop in stop_order.
    """

    # Northbound ride: SRM KTR (order 0) → Pallavaram (order 3)
    NORTHBOUND = [
        {"stop_id": 10, "stop_order": 0, "cumulative_km": 0.0},   # SRM KTR
        {"stop_id": 11, "stop_order": 1, "cumulative_km": 8.0},   # Potheri
        {"stop_id": 12, "stop_order": 2, "cumulative_km": 18.0},  # Tambaram
        {"stop_id": 13, "stop_order": 3, "cumulative_km": 25.0},  # Pallavaram
    ]

    def test_southbound_passenger_does_not_match_northbound_ride(self):
        # Passenger wants Pallavaram (13) → SRM KTR (10).
        # In the northbound ride, stop 13 is order 3 and stop 10 is order 0:
        # pickup_index (3) > drop_index (0) → no match.
        result = stops_on_route(self.NORTHBOUND,
                                pickup_stop_id=13,  # Pallavaram
                                drop_stop_id=10)    # SRM KTR
        assert result is None

    def test_northbound_passenger_matches_northbound_ride(self):
        # Passenger wants SRM KTR (10) → Pallavaram (13): correct direction.
        result = stops_on_route(self.NORTHBOUND,
                                pickup_stop_id=10,
                                drop_stop_id=13)
        assert result == (0, 3)
