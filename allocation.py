"""
allocation.py — Segment capacity and greedy seat auto-fill.

Pure functions; no Flask or DB imports.  The Flask route calls these after
fetching the necessary data from the DB.

SEGMENT CAPACITY MODEL (see DECISIONS.md)
==========================================
A ride has total_seats.  For a given segment i (the gap between stop i and
stop i+1), the number of seats already taken is the count of accepted bookings
where:
    booking.pickup_index <= i  AND  booking.drop_index > i

A new passenger who boards at pickup_index P and alights at drop_index D uses
a seat on every segment in the range [P, D-1].  The booking is only possible
if, for every segment in that range, the seat count does not exceed total_seats.

DATA SHAPES
===========
bookings: list of dicts/Rows with keys:
    pickup_index  int
    drop_index    int
    (status is assumed already filtered to 'active' by the DB query)

requests: list of dicts with keys:
    id            int   (or any identifier)
    pickup_index  int
    drop_index    int
    score         float
    created_at    str   (ISO UTC, used as tie-break)
"""

from __future__ import annotations


def seats_occupied_per_segment(
    bookings: list[dict],
    n_segments: int,
) -> list[int]:
    """
    Return a list of length n_segments where element i is the number of
    passengers currently occupying segment i.

    Args:
        bookings:    active bookings for the ride (pickup_index, drop_index)
        n_segments:  number of stop-to-stop segments on the route
    """
    occupied = [0] * n_segments
    for b in bookings:
        # This booking occupies every segment from pickup_index to drop_index-1.
        for seg in range(int(b["pickup_index"]), int(b["drop_index"])):
            if 0 <= seg < n_segments:
                occupied[seg] += 1
    return occupied


def seats_free_on_segment(
    bookings: list[dict],
    total_seats: int,
    segment_index: int,
) -> int:
    """
    Free seats on a specific segment.

    Args:
        bookings:       active bookings for the ride
        total_seats:    ride.total_seats
        segment_index:  which segment to check (0-based)

    Returns:
        number of free seats (may be 0)
    """
    occupied = sum(
        1
        for b in bookings
        if int(b["pickup_index"]) <= segment_index < int(b["drop_index"])
    )
    return max(0, total_seats - occupied)


def can_book(
    bookings: list[dict],
    total_seats: int,
    pickup_index: int,
    drop_index: int,
) -> bool:
    """
    Return True if a new passenger with the given pickup/drop can be booked
    without exceeding total_seats on any segment they would occupy.

    Args:
        bookings:      current active bookings for the ride
        total_seats:   ride.total_seats
        pickup_index:  stop_order of the new passenger's pickup
        drop_index:    stop_order of the new passenger's drop
    """
    if pickup_index >= drop_index:
        return False  # invalid request

    for seg in range(pickup_index, drop_index):
        if seats_free_on_segment(bookings, total_seats, seg) < 1:
            return False
    return True


def greedy_autofill(
    requests: list[dict],
    bookings: list[dict],
    total_seats: int,
) -> tuple[list[dict], list[dict]]:
    """
    Greedy auto-fill: walk requests in ranked order and accept each one
    whose segments still have free capacity.

    This is a heuristic — it is NOT optimal.  A later request with fewer
    segments might allow more total passengers, but this greedy approach is
    O(n), simple to explain and audit, and good enough for the prototype.
    The UI labels it "auto-fill (heuristic)".

    Args:
        requests:     list of pending requests, pre-sorted by score desc
                      (each has pickup_index, drop_index, id, score, created_at)
        bookings:     current active bookings (will not be mutated)
        total_seats:  ride.total_seats

    Returns:
        (accepted, rejected) — two lists of request dicts.
        The function builds an in-memory copy of bookings to simulate
        accumulating acceptances; the caller must write them to the DB.
    """
    # Work on a copy so we don't mutate the caller's list.
    simulated_bookings = list(bookings)
    accepted: list[dict] = []
    rejected: list[dict] = []

    for req in requests:
        p_idx = int(req["pickup_index"])
        d_idx = int(req["drop_index"])

        if can_book(simulated_bookings, total_seats, p_idx, d_idx):
            accepted.append(req)
            # Add a synthetic booking to the simulation so subsequent requests
            # see the reduced capacity.
            simulated_bookings.append({
                "pickup_index": p_idx,
                "drop_index":   d_idx,
            })
        else:
            rejected.append(req)

    return accepted, rejected
