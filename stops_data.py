"""
stops_data.py — Canonical catalogue of public stops along the GST Road
(NH-32 / NH-48) corridor from Chennai towards SRM KTR (Kattankulathur).

Stops are sorted in geographic corridor order, north-to-south:
  Chennai Central → Guindy → Pallavaram → Chromepet → Tambaram
  → Perungalathur → Vandalur → Potheri → SRM KTR

Feeder stops (off the main corridor) and campus gates follow separately.

Each entry has:
  name  — display name used as the unique key in the DB
  area  — neighbourhood label shown in the UI
  kind  — 'corridor' | 'feeder' | 'campus'
  lat   — approximate latitude  (# VERIFY before production)
  lng   — approximate longitude (# VERIFY before production)

All coordinates are APPROXIMATE.  Every lat/lng line is tagged # VERIFY
to remind maintainers to cross-check against an authoritative map source
before going live.
"""

STOPS: list[dict] = [

    # ── Corridor stops (north → south along GST Road) ────────────────────────
    {
        "name": "Chennai Central",
        "area": "Park Town",
        "kind": "corridor",
        "lat":  13.0827,   # VERIFY
        "lng":  80.2707,   # VERIFY
    },
    {
        "name": "Guindy",
        "area": "Guindy",
        "kind": "corridor",
        "lat":  13.0067,   # VERIFY
        "lng":  80.2206,   # VERIFY
    },
    {
        "name": "St. Thomas Mount",
        "area": "St. Thomas Mount",
        "kind": "corridor",
        "lat":  12.9933,   # VERIFY (slightly west of pure GST Road alignment)
        "lng":  80.1707,   # VERIFY
    },
    {
        "name": "Pallavaram",
        "area": "Pallavaram",
        "kind": "corridor",
        "lat":  12.9675,   # VERIFY
        "lng":  80.1491,   # VERIFY
    },
    {
        "name": "Chromepet",
        "area": "Chromepet",
        "kind": "corridor",
        "lat":  12.9516,   # VERIFY
        "lng":  80.1462,   # VERIFY
    },
    {
        "name": "Pammal",
        "area": "Pammal",
        "kind": "corridor",
        "lat":  12.9380,   # VERIFY
        "lng":  80.1189,   # VERIFY
    },
    {
        "name": "Tambaram",
        "area": "Tambaram",
        "kind": "corridor",
        "lat":  12.9249,   # VERIFY
        "lng":  80.1178,   # VERIFY
    },
    {
        "name": "Tambaram Sanatorium",
        "area": "Tambaram",
        "kind": "corridor",
        "lat":  12.9183,   # VERIFY
        "lng":  80.1206,   # VERIFY
    },
    {
        "name": "Perungalathur",
        "area": "Perungalathur",
        "kind": "corridor",
        "lat":  12.8977,   # VERIFY
        "lng":  80.0893,   # VERIFY
    },
    {
        "name": "Urapakkam",
        "area": "Urapakkam",
        "kind": "corridor",
        "lat":  12.8780,   # VERIFY
        "lng":  80.0724,   # VERIFY
    },
    {
        "name": "Vandalur",
        "area": "Vandalur",
        "kind": "corridor",
        "lat":  12.8826,   # VERIFY
        "lng":  80.0756,   # VERIFY
    },
    {
        "name": "Guduvanchery",
        "area": "Guduvanchery",
        "kind": "corridor",
        "lat":  12.8456,   # VERIFY
        "lng":  80.0548,   # VERIFY
    },
    {
        "name": "Potheri",
        "area": "Potheri",
        "kind": "corridor",
        "lat":  12.8231,   # VERIFY
        "lng":  80.0411,   # VERIFY
    },

    # ── Campus stops ─────────────────────────────────────────────────────────
    {
        "name": "SRM KTR Main Gate",
        "area": "Kattankulathur",
        "kind": "campus",
        "lat":  12.8231,   # VERIFY — primary campus entrance on GST Road
        "lng":  80.0442,   # VERIFY
    },
    {
        "name": "SRM KTR Tech Park Gate",
        "area": "Kattankulathur",
        "kind": "campus",
        "lat":  12.8210,   # VERIFY — secondary / tech-park entrance
        "lng":  80.0398,   # VERIFY
    },

    # ── Feeder stops (off the main GST Road corridor) ─────────────────────────
    {
        "name": "Adyar",
        "area": "Adyar",
        "kind": "feeder",
        "lat":  13.0012,   # VERIFY
        "lng":  80.2565,   # VERIFY
    },
    {
        "name": "Velachery",
        "area": "Velachery",
        "kind": "feeder",
        "lat":  12.9815,   # VERIFY
        "lng":  80.2209,   # VERIFY
    },
    {
        "name": "Medavakkam",
        "area": "Medavakkam",
        "kind": "feeder",
        "lat":  12.9237,   # VERIFY
        "lng":  80.1960,   # VERIFY
    },
    {
        "name": "Tambaram West",
        "area": "Tambaram",
        "kind": "feeder",
        "lat":  12.9249,   # VERIFY
        "lng":  80.1000,   # VERIFY
    },
    {
        "name": "Karanai",
        "area": "Karanai",
        "kind": "feeder",   # small locality, off main GST alignment
        "lat":  12.8120,   # VERIFY
        "lng":  80.0320,   # VERIFY
    },
    {
        "name": "Mahindra World City",
        "area": "Mahindra City",
        "kind": "feeder",   # industrial zone, south of SRM; off main corridor
        "lat":  12.7940,   # VERIFY
        "lng":  80.0010,   # VERIFY
    },
]
