"""
matching.py — Pure functions for ride matching and ranking.

All functions here are side-effect-free and have no Flask or DB imports,
so they are trivially unit-testable.

The core pipeline for a passenger search:
  1. road_distance(lat1, lng1, lat2, lng2) → km
  2. stops_on_route(ride_stops, pickup_id, drop_id) → (pickup_idx, drop_idx) | None
  3. segment_overlap_km(ride_stops, pickup_idx, drop_idx) → float
  4. time_fit_score(ride_departure, desired_departure, window_minutes) → 0–1
  5. score_request(overlap_km, route_km, time_fit, driver_reliability) → float
  6. rank_requests(requests) → sorted list

Data shapes expected by these functions:

  ride_stops: list of dicts (or sqlite3.Row) with keys:
      stop_id        int
      stop_order     int   (0-based, consecutive)
      cumulative_km  float

  Each dict/Row is ordered by stop_order ascending (the caller must sort).
"""

import math
from datetime import datetime, timezone

import config


# ── Distance ─────────────────────────────────────────────────────────────────

def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """
    Straight-line distance between two WGS-84 coordinates in kilometres.

    Uses the haversine formula.  Accurate to within ~0.5% for distances
    up to a few hundred km.
    """
    R = 6371.0  # Earth's mean radius in km

    # Convert degrees → radians
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi       = math.radians(lat2 - lat1)
    dlambda    = math.radians(lng2 - lng1)

    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return R * 2 * math.asin(math.sqrt(a))


def road_distance(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """
    Estimated road distance between two coordinates in kilometres.

    Applies config.ROAD_FACTOR (default 1.3) to the haversine straight-line
    distance.  Swap this function for an OSRM/Google Maps call without
    changing any other module.
    """
    return haversine_km(lat1, lng1, lat2, lng2) * config.ROAD_FACTOR


# ── Route overlap ─────────────────────────────────────────────────────────────

def stops_on_route(
    ride_stops: list[dict],
    pickup_stop_id: int,
    drop_stop_id: int,
) -> tuple[int, int] | None:
    """
    Check whether pickup and drop stops are both on the ride's route and in
    the correct order (pickup before drop).

    Returns:
        (pickup_index, drop_index) — the stop_order values — if valid.
        None if either stop is missing or pickup comes after drop.

    Note: in v1, only stops already in ride_stops are allowed (Option A).
    There is no detour logic.
    """
    # Build a mapping from stop_id → stop_order for quick lookup.
    index_by_stop: dict[int, int] = {
        int(rs["stop_id"]): int(rs["stop_order"]) for rs in ride_stops
    }

    pickup_idx = index_by_stop.get(pickup_stop_id)
    drop_idx   = index_by_stop.get(drop_stop_id)

    if pickup_idx is None or drop_idx is None:
        return None  # one or both stops not on this ride

    if pickup_idx >= drop_idx:
        return None  # stops in wrong order (or same stop)

    return pickup_idx, drop_idx


def segment_overlap_km(
    ride_stops: list[dict],
    pickup_index: int,
    drop_index: int,
) -> float:
    """
    Distance along the ride route between pickup_index and drop_index.

    Uses cumulative_km stored in ride_stops so no haversine call is needed.

    Args:
        ride_stops:    ordered list of stop dicts (must be sorted by stop_order)
        pickup_index:  stop_order of the passenger's pickup stop
        drop_index:    stop_order of the passenger's drop stop

    Returns:
        km from pickup to drop along the driver's route.
    """
    # Build a mapping from stop_order → cumulative_km.
    cum_by_order: dict[int, float] = {
        int(rs["stop_order"]): float(rs["cumulative_km"]) for rs in ride_stops
    }

    return cum_by_order[drop_index] - cum_by_order[pickup_index]


def route_total_km(ride_stops: list[dict]) -> float:
    """
    Total route distance: cumulative_km of the last stop.
    """
    return max(float(rs["cumulative_km"]) for rs in ride_stops)


# ── Time fit ─────────────────────────────────────────────────────────────────

def time_fit_score(
    ride_departure: datetime,
    desired_departure: datetime,
    window_minutes: int = 60,
) -> float:
    """
    Score 0–1 expressing how well the ride's departure time fits the
    passenger's desired time.

    Uses a linear decay: score = 1 − (|diff| / window).
    Returns 0 if the ride is outside the window.

    Both datetimes must be timezone-aware (UTC recommended).

    Args:
        ride_departure:    when the ride actually departs
        desired_departure: when the passenger wants to leave
        window_minutes:    half-window in minutes (default 60)
    """
    diff_minutes = abs((ride_departure - desired_departure).total_seconds()) / 60.0
    if diff_minutes >= window_minutes:
        return 0.0
    return 1.0 - (diff_minutes / window_minutes)


# ── Scoring ───────────────────────────────────────────────────────────────────

def score_inbox_request(
    overlap_km: float,
    route_km: float,
    passenger_reliability: float,
) -> float:
    """
    Compute ranking score for a passenger request in the driver's inbox.

    Formula (weights from config.INBOX_SCORE_WEIGHTS):
        score = w_overlap     * (overlap_km / route_km)
              + w_reliability * passenger_reliability

    Differs from score_request (used for search results):
      - Uses PASSENGER reliability, not driver reliability.
      - Has no time_fit term (passenger already chose this specific ride).
      - Weights are separate (INBOX_SCORE_WEIGHTS).

    Returns a value clamped to [0.0, 1.0].
    """
    if route_km <= 0:
        return 0.0

    w = config.INBOX_SCORE_WEIGHTS
    raw = (
        w["overlap"]     * (overlap_km / route_km)
        + w["reliability"] * passenger_reliability
    )
    return max(0.0, min(1.0, raw))


def score_request(
    overlap_km: float,
    route_km: float,
    time_fit: float,
    driver_reliability: float,
) -> float:
    """
    Compute the ranking score for a ride-request candidate.

    Formula (weights from config.SCORE_WEIGHTS):
        score = w_shared  * (overlap_km / route_km)
              + w_time    * time_fit
              + w_rel     * driver_reliability

    All inputs should be in [0, 1] after normalisation.  The result is
    clamped to [0.0, 1.0] to absorb floating-point noise.

    Args:
        overlap_km:          km the passenger travels on the driver's route
        route_km:            total route km (denominator for normalisation)
        time_fit:            output of time_fit_score(), already in [0, 1]
        driver_reliability:  users.reliability_score of the driver, in [0, 1]
    """
    if route_km <= 0:
        return 0.0

    w = config.SCORE_WEIGHTS
    raw = (
        w["shared_km"]   * (overlap_km / route_km)
        + w["time_fit"]    * time_fit
        + w["reliability"] * driver_reliability
    )
    return max(0.0, min(1.0, raw))


def build_score_breakdown(
    overlap_km: float,
    route_km: float,
    time_fit: float,
    driver_reliability: float,
) -> dict:
    """
    Return a dict with each score component and the total, so the UI can
    show a human-readable "why this match" breakdown.

    Example output:
        {
          "shared_km_pct": 72.3,
          "shared_km_component": 0.433,
          "time_fit_pct": 85.0,
          "time_fit_component": 0.213,
          "reliability_pct": 90.0,
          "reliability_component": 0.135,
          "total": 0.781,
        }
    """
    if route_km <= 0:
        return {"total": 0.0}

    w = config.SCORE_WEIGHTS
    shared_ratio = overlap_km / route_km

    components = {
        "shared_km_pct":        round(shared_ratio * 100, 1),
        "shared_km_component":  round(w["shared_km"] * shared_ratio, 3),
        "time_fit_pct":         round(time_fit * 100, 1),
        "time_fit_component":   round(w["time_fit"] * time_fit, 3),
        "reliability_pct":      round(driver_reliability * 100, 1),
        "reliability_component":round(w["reliability"] * driver_reliability, 3),
    }
    components["total"] = round(
        components["shared_km_component"]
        + components["time_fit_component"]
        + components["reliability_component"],
        3,
    )
    return components


def rank_requests(requests: list[dict]) -> list[dict]:
    """
    Sort a list of request dicts by score descending.
    Tie-break: earlier created_at first (string ISO comparison works because
    we store UTC in YYYY-MM-DDTHH:MM:SSZ format).

    Each dict must have 'score' (float) and 'created_at' (str).
    Returns a new sorted list; does not mutate the input.
    """
    return sorted(
        requests,
        key=lambda r: (-r["score"], r["created_at"]),
    )
