"""
fare.py — Pure cost-sharing calculation.

No Flask or DB imports.  All functions take plain Python values so they
are trivially unit-testable.

COST-SHARING MODEL
==================
Label: "Voluntary estimated contribution — not a fare."

1.  cost_per_km = fuel_price_per_l / mileage_kmpl   (₹ per km)
2.  For each segment i (between consecutive ride stops), collect the set
    of occupants: the driver + every passenger whose pickup_index ≤ i
    and drop_index > i.
3.  segment_cost = segment_km × cost_per_km
4.  Each occupant pays segment_cost / num_occupants  (equal split).
5.  A passenger's total = sum over segments they occupy.
6.  The driver's total = total_trip_cost − sum(all passenger contributions).
    This equals exactly the fuel cost for empty seats.

Property: sum(all contributions) == total_trip_cost  (verified by tests).

Rounding: internal arithmetic uses full float precision.  Round to the
nearest whole rupee only for display (the caller does that).

DATA SHAPE
==========
ride_stops: list of dicts with keys:
    stop_order      int      (0-based, consecutive, sorted ascending)
    cumulative_km   float

passengers: list of dicts with keys:
    passenger_id    int      (or any hashable identifier — used as dict key)
    pickup_index    int      (stop_order of their pickup stop)
    drop_index      int      (stop_order of their drop stop)

EXAMPLE (from spec, verified by test_fare.py)
=============================================
Segments: [3, 5, 14, 2] km, fuel cost ₹5/km (i.e. cost_per_km = 5.0).
  Passenger B: pickup_index=1 (boards after seg 0), drop_index=4 (last stop).
  Passenger C: pickup_index=2 (boards after seg 1), drop_index=3 (drop after seg 2).
Expected (rounded): B ≈ ₹41, C ≈ ₹23, driver ≈ ₹56, total = ₹120.
"""

from __future__ import annotations


def cost_per_km(fuel_price_per_l: float, mileage_kmpl: float) -> float:
    """
    Fuel cost per kilometre in ₹.

    Args:
        fuel_price_per_l: ₹ per litre (e.g. 95.0)
        mileage_kmpl:     vehicle mileage in km/litre (e.g. 15.0)
    """
    if mileage_kmpl <= 0:
        raise ValueError(f"mileage_kmpl must be > 0, got {mileage_kmpl}")
    return fuel_price_per_l / mileage_kmpl


def fare_breakdown(
    ride_stops: list[dict],
    passengers: list[dict],
    fuel_price_per_l: float,
    mileage_kmpl: float,
) -> dict:
    """
    Compute every participant's contribution and return a full breakdown.

    Returns a dict:
        {
          "cost_per_km":        float,          # ₹/km
          "total_cost":         float,          # total fuel cost for the trip
          "passenger_fares": {
              <passenger_id>: float,            # contribution in ₹ (unrounded)
          },
          "driver_fare":        float,          # driver's share in ₹ (unrounded)
          "segments": [                         # one entry per road segment
              {
                "segment_index": int,           # 0-based
                "km":            float,
                "cost":          float,         # total cost for this segment
                "occupants":     int,           # number of people in the car
                "cost_per_occ":  float,         # each person pays this
              },
              ...
          ],
        }

    The caller rounds to whole rupees for display only.
    """
    cpk = cost_per_km(fuel_price_per_l, mileage_kmpl)

    # Sort stops by order so we iterate segments in sequence.
    sorted_stops = sorted(ride_stops, key=lambda s: int(s["stop_order"]))

    # Number of segments = number of stop-to-stop intervals.
    n_segments = len(sorted_stops) - 1
    if n_segments < 1:
        raise ValueError("A ride must have at least 2 stops.")

    # Initialise per-passenger accumulator.
    # driver is key "driver" (a sentinel that won't collide with passenger_ids).
    fares: dict = {"driver": 0.0}
    for p in passengers:
        fares[p["passenger_id"]] = 0.0

    segments_detail = []
    total_cost = 0.0

    for i in range(n_segments):
        seg_km = (
            float(sorted_stops[i + 1]["cumulative_km"])
            - float(sorted_stops[i]["cumulative_km"])
        )
        seg_cost = seg_km * cpk
        total_cost += seg_cost

        # Occupants: driver is always present.
        # A passenger occupies segment i if their pickup_index ≤ i < drop_index.
        occupant_ids = ["driver"]
        for p in passengers:
            if int(p["pickup_index"]) <= i < int(p["drop_index"]):
                occupant_ids.append(p["passenger_id"])

        n_occ = len(occupant_ids)
        cost_per_occ = seg_cost / n_occ  # equal split

        for oid in occupant_ids:
            fares[oid] += cost_per_occ

        segments_detail.append({
            "segment_index": i,
            "km":            seg_km,
            "cost":          seg_cost,
            "occupants":     n_occ,
            "cost_per_occ":  cost_per_occ,
        })

    # Driver's fare is what we computed above (they pay for empty-seat segments).
    driver_fare = fares.pop("driver")

    return {
        "cost_per_km":     cpk,
        "total_cost":      total_cost,
        "passenger_fares": fares,         # {passenger_id: float}
        "driver_fare":     driver_fare,
        "segments":        segments_detail,
    }


def verify_total(breakdown: dict, tolerance: float = 0.01) -> bool:
    """
    Sanity check: sum of all contributions must equal total_cost.

    Args:
        breakdown:  dict returned by fare_breakdown()
        tolerance:  maximum allowed absolute difference (floating-point noise)

    Returns True if the invariant holds.
    """
    total = breakdown["driver_fare"] + sum(breakdown["passenger_fares"].values())
    return abs(total - breakdown["total_cost"]) <= tolerance
