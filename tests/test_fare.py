"""
tests/test_fare.py

Unit tests for fare.py: cost_per_km, fare_breakdown, verify_total.

Includes the canonical example from the spec:
  Segments: 3, 5, 14, 2 km at ₹5/km total (fuel_price=50, mileage=10 → ₹5/km).
  Passenger B: pickup_index=1, drop_index=4.
  Passenger C: pickup_index=2, drop_index=3.
  Expected (rounded): B ≈ ₹41, C ≈ ₹23, driver ≈ ₹56, total = ₹120.

No DB or Flask dependency.
"""

import pytest

from fare import cost_per_km, fare_breakdown, verify_total


# ── Helpers ───────────────────────────────────────────────────────────────────

def _make_stops(segment_kms: list[float]) -> list[dict]:
    """
    Build a ride_stops list from a list of per-segment distances.
    E.g. [3, 5, 14, 2] → 5 stops with cumulative_km [0, 3, 8, 22, 24].
    """
    stops = []
    cum = 0.0
    for order, km in enumerate([0.0] + segment_kms):
        # 'km' here is the segment from previous stop; for order 0 it's 0.
        if order > 0:
            cum += segment_kms[order - 1]
        stops.append({"stop_order": order, "cumulative_km": cum})
    return stops


# ── cost_per_km ───────────────────────────────────────────────────────────────

class TestCostPerKm:

    def test_basic_calculation(self):
        # ₹100/l ÷ 20 km/l = ₹5/km
        assert cost_per_km(100.0, 20.0) == pytest.approx(5.0)

    def test_spec_example(self):
        # ₹5/km: fuel_price=50, mileage=10 → 50/10 = 5
        assert cost_per_km(50.0, 10.0) == pytest.approx(5.0)

    def test_zero_mileage_raises(self):
        with pytest.raises(ValueError):
            cost_per_km(100.0, 0.0)

    def test_negative_mileage_raises(self):
        with pytest.raises(ValueError):
            cost_per_km(100.0, -5.0)


# ── Canonical spec example ────────────────────────────────────────────────────

class TestSpecExample:
    """
    Segments: 3, 5, 14, 2 km at ₹5/km.
    Total cost = 24 km × ₹5 = ₹120.

    Occupancy per segment (driver + passengers):
      Seg 0 (3 km):  driver only           → 1 occ; driver pays 3×5 = 15
      Seg 1 (5 km):  driver + B            → 2 occ; each pays 2.5×5/2... wait:
                     actually cost = 5 km × ₹5 = ₹25, split 2 ways → ₹12.5 each
      Seg 2 (14 km): driver + B + C        → 3 occ; cost = ₹70, each ₹23.33
      Seg 3 (2 km):  driver + B            → 2 occ; cost = ₹10, each ₹5

    B total  = 12.5 + 23.33 + 5     = 40.83 → rounds to ₹41
    C total  = 23.33                 = 23.33 → rounds to ₹23
    Driver   = 15 + 12.5 + 23.33 + 5 = 55.83 → rounds to ₹56
    Total    = 40.83 + 23.33 + 55.83 = 120.00 ✓
    """

    STOPS    = _make_stops([3, 5, 14, 2])
    PASS_B   = {"passenger_id": "B", "pickup_index": 1, "drop_index": 4}
    PASS_C   = {"passenger_id": "C", "pickup_index": 2, "drop_index": 3}

    def _bd(self):
        return fare_breakdown(
            ride_stops=self.STOPS,
            passengers=[self.PASS_B, self.PASS_C],
            fuel_price_per_l=50.0,
            mileage_kmpl=10.0,
        )

    def test_total_cost_is_120(self):
        bd = self._bd()
        assert bd["total_cost"] == pytest.approx(120.0, abs=0.01)

    def test_passenger_B_approx_41(self):
        bd = self._bd()
        assert round(bd["passenger_fares"]["B"]) == 41

    def test_passenger_C_approx_23(self):
        bd = self._bd()
        assert round(bd["passenger_fares"]["C"]) == 23

    def test_driver_approx_56(self):
        bd = self._bd()
        assert round(bd["driver_fare"]) == 56

    def test_sum_equals_total(self):
        bd = self._bd()
        assert verify_total(bd)

    def test_B_plus_C_plus_driver_equals_120(self):
        bd = self._bd()
        total = (
            bd["passenger_fares"]["B"]
            + bd["passenger_fares"]["C"]
            + bd["driver_fare"]
        )
        assert total == pytest.approx(120.0, abs=0.01)

    def test_segment_count(self):
        bd = self._bd()
        assert len(bd["segments"]) == 4

    def test_first_segment_driver_only(self):
        """Segment 0: only driver in car (B boards after seg 0)."""
        bd = self._bd()
        assert bd["segments"][0]["occupants"] == 1

    def test_second_segment_two_occupants(self):
        bd = self._bd()
        assert bd["segments"][1]["occupants"] == 2

    def test_third_segment_three_occupants(self):
        bd = self._bd()
        assert bd["segments"][2]["occupants"] == 3

    def test_fourth_segment_two_occupants(self):
        """C drops at index 3; segment 3 has driver + B only."""
        bd = self._bd()
        assert bd["segments"][3]["occupants"] == 2


# ── Edge cases ────────────────────────────────────────────────────────────────

class TestFareEdgeCases:

    def test_driver_alone_pays_full_cost(self):
        """No passengers: driver pays all 100 km × ₹5 = ₹500."""
        stops = _make_stops([50, 50])
        bd = fare_breakdown(stops, [], fuel_price_per_l=50.0, mileage_kmpl=10.0)
        assert bd["driver_fare"] == pytest.approx(500.0, abs=0.01)
        assert bd["passenger_fares"] == {}
        assert verify_total(bd)

    def test_single_passenger_full_route(self):
        """One passenger for the full route: each pays half."""
        stops = _make_stops([10, 10])  # 20 km, ₹5/km = ₹100 total
        pax = {"passenger_id": "X", "pickup_index": 0, "drop_index": 2}
        bd = fare_breakdown(stops, [pax], fuel_price_per_l=50.0, mileage_kmpl=10.0)
        assert bd["passenger_fares"]["X"] == pytest.approx(50.0, abs=0.01)
        assert bd["driver_fare"] == pytest.approx(50.0, abs=0.01)
        assert verify_total(bd)

    def test_one_stop_ride_raises(self):
        """A ride with only 1 stop has no segments."""
        stops = [{"stop_order": 0, "cumulative_km": 0.0}]
        with pytest.raises(ValueError, match="at least 2 stops"):
            fare_breakdown(stops, [], 50.0, 10.0)

    def test_verify_total_detects_drift(self):
        """verify_total returns False when totals don't match."""
        stops = _make_stops([10])
        bd = fare_breakdown(stops, [], 50.0, 10.0)
        bd["driver_fare"] += 999   # corrupt it
        assert not verify_total(bd)

    def test_passenger_boarding_last_stop_has_no_segments(self):
        """
        A passenger whose pickup_index == last stop has drop_index out of range;
        they ride no segments so their fare is 0.
        """
        stops = _make_stops([10, 10])  # stops at order 0, 1, 2
        # Boards at index 2 (last stop) → no segment [2, 2) exists
        pax = {"passenger_id": "Z", "pickup_index": 2, "drop_index": 2}
        # This is an invalid booking (pickup == drop) but fare should be 0
        # and verify_total should still hold.
        bd = fare_breakdown(stops, [pax], 50.0, 10.0)
        assert bd["passenger_fares"]["Z"] == pytest.approx(0.0)
        assert verify_total(bd)

    def test_multiple_passengers_total_invariant(self):
        """Sum of all fares == total_cost for 3 passengers, complex route."""
        stops = _make_stops([5, 10, 3, 7])  # 25 km, ₹5/km = ₹125
        passengers = [
            {"passenger_id": "A", "pickup_index": 0, "drop_index": 4},
            {"passenger_id": "B", "pickup_index": 1, "drop_index": 3},
            {"passenger_id": "C", "pickup_index": 2, "drop_index": 4},
        ]
        bd = fare_breakdown(stops, passengers, 50.0, 10.0)
        assert verify_total(bd)
        assert bd["total_cost"] == pytest.approx(125.0, abs=0.01)
