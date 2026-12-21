# CampusPool — Design Decisions

## Phase 0 (original)

### DB: raw sqlite3, not SQLAlchemy
SQLAlchemy adds an ORM layer that makes it harder to explain "what SQL is
actually running" in an interview. Raw sqlite3 keeps every query visible.
Tradeoff: more parameter-binding boilerplate. If the project grows, only
the helper functions in db.py need to change.

### Schema: `ride_stops` stores cumulative_km
Each row has cumulative_km from the ride's first stop.
Segment distance = cumulative_km[i+1] − cumulative_km[i].
Avoids re-running haversine on every query; fare calculations are a simple
arithmetic scan.

### Distance: haversine × 1.3 road factor
Pure haversine underestimates road distance. 1.3× is a well-known
approximation for Indian urban roads. Isolated in matching.py:road_distance()
so it can be swapped for an OSRM call without touching anything else.

### Segment capacity model
A ride has total_seats. Capacity on segment i =
  total_seats − (accepted bookings where pickup_index ≤ i < drop_index)
Computed at query time — no denormalised counter that could drift.

### Booking transaction: BEGIN IMMEDIATE
SQLite default deferred transactions let two concurrent requests both read
"1 seat free" before either writes. BEGIN IMMEDIATE acquires the write lock
up front, so the second request blocks until the first commits.

### OTP: printed to console in dev mode
In dev mode (MAIL_ENABLED=false) the OTP is printed to the terminal.
Same code path, different transport. Testable without a mail server.

### Ranking weights stored in config
SCORE_WEIGHTS in config.py maps the four components to their coefficients.
Changing weights is a one-line config edit, not a code change.

### Auto-fill: greedy heuristic
Walks the ranked request list and accepts each request whose segments still
have capacity. O(n), simple to explain. Not optimal — a later short-segment
request might allow more total passengers. Labelled as heuristic in the UI
and in code comments.

### Phone privacy enforced at the query layer
phone is exposed only when bookings.status = 'accepted' AND the querying
user is the driver or the accepted passenger, and only before ride completion.
Enforced in db.py helper functions so a template bug cannot leak it.

### No Node build step
All JS is vanilla, served as static files. Leaflet from CDN.
Setup: pip install -r requirements.txt && python app.py.

---

## Phase 0 Revisions (applied before Phase 1)

### 1. Off-route pickups: Option A — removed from v1
Pickup and drop must be stops already in ride_stops. max_detour_km removed
from rides; detour_km removed from ride_requests; the detour term removed
from the ranking score.

Rationale: off-route pickups add a large surface area (waypoint insertion,
cumulative_km recomputation, fare recalculation for existing bookings, UI
complexity). Option A ships a correct, explainable v1. Option B can be
added later with a focused change to road_distance() and the accept path.

Weights rebalanced from (0.55/0.20/0.15/0.10) to (0.60/0.25/0.15):
  shared_km / time_fit / reliability
These still sum to 1.0 and reflect that route overlap is the dominant
signal once detour is gone.

### 2. Partial unique index on ride_requests
UNIQUE(ride_id, passenger_id) replaced by a partial unique index on
(ride_id, passenger_id) WHERE status IN ('pending', 'accepted').
Effect: a passenger whose request was rejected or cancelled can re-request
the same ride without a schema-level conflict.

### 3. Timestamps: UTC everywhere, IST only at the UI boundary
All timestamp columns use strftime('%Y-%m-%dT%H:%M:%SZ', 'now') as the
DEFAULT, producing 'YYYY-MM-DDTHH:MM:SSZ'. Conversion to IST (UTC+5:30)
happens only in Jinja filters and client-side JS. This prevents the classic
SQLite bug where datetime('now') uses the server's local timezone.

### 4. Schema constraints tightened
- vehicles.type: CHECK(type IN ('car', 'bike')) — 'auto' removed from v1
- vehicles.seats: CHECK(seats BETWEEN 1 AND 6)
- vehicles.mileage_kmpl: CHECK(mileage_kmpl > 0)
- rides.total_seats: CHECK(total_seats > 0)
- rides.status: CHECK(status IN ('open','in_progress','completed','cancelled'))
  'full' removed (item 7)
- ride_requests.drop_index: CHECK(drop_index > pickup_index)
- bookings.drop_index: CHECK(drop_index > pickup_index)
- users.role: CHECK(role IN ('student','admin'))
- users.gender: CHECK(gender IN ('M','F','O')) — NULL allowed (not set)
- stops.kind: CHECK(kind IN ('corridor','feeder','campus'))
- ride_stops: added UNIQUE(ride_id, stop_id) — a stop can only appear once
  per ride

### 5. otp_tokens: token → token_hash; added attempts
The raw OTP is never stored. Instead, SHA-256(otp) is stored in token_hash.
Verification: hash the user's input and compare. This means a DB dump does
not expose valid OTPs.
attempts tracks failed verifications; the token is voided after N failures
(configurable, default 5).
users.email gains COLLATE NOCASE so lookups are case-insensitive.

### 6. bookings: added code_attempts, boarded_at, share_expires_at
code_attempts: ride_code entry is locked after 3 failures (prevents brute
force on a 4-digit code).
boarded_at: set to UTC timestamp when the driver enters the correct code;
used to trigger the "in_progress" state.
share_expires_at: the read-only share-trip link expires (default: departure
time + 2 hours). Set at booking creation.
ride_code is stored plain (not hashed) because it must be displayed to the
passenger.

### 7. vehicles.is_approved is the sole approval source of truth
users.is_driver_approved removed. A user is "an approved driver" if and only
if they own at least one vehicle with is_approved = 1. This eliminates a
two-column sync problem: previously, approving a vehicle required updating
both vehicles.is_approved and users.is_driver_approved.
rides.status 'full' removed: availability is derived by querying segment
capacity. No status value that can drift out of sync.

### 8. notifications table; self-reference guards
Added notifications(user_id, message, created_at, read_at) for in-app
cancellation notices, acceptance/rejection notifications, and alternative
match suggestions.
Added CHECK(reporter_id != reported_id) on reports.
Added CHECK(blocker_id != blocked_id) on blocks.
Added CHECK(rater_id != rated_id) on ratings.

### 9. Indexes added
idx_rides_departure_status ON rides(departure_time, status)
idx_ride_requests_ride_status ON ride_requests(ride_id, status)
idx_bookings_ride_status ON bookings(ride_id, status)
These cover the three hottest query patterns: searching open rides by time,
loading a driver's request inbox, and computing segment capacity.

### 10. audit_log immutability triggers
Two BEFORE triggers (trg_audit_log_no_update, trg_audit_log_no_delete)
call RAISE(ABORT) on any UPDATE or DELETE of audit_log. This enforces
the append-only guarantee at the DB layer, not just the application layer.

### 11. db.py connection setup
Every connection opened by db.py runs:
  PRAGMA foreign_keys = ON
  PRAGMA busy_timeout = 5000   (wait up to 5 s before "database is locked")
  PRAGMA journal_mode = WAL
The PRAGMAs in schema.sql are advisory only; SQLite resets them per
connection, so db.py must re-apply them every time.

### 12. stops_data.py: corridor order, kind field
Stops sorted north-to-south along GST Road (corridor stops first, then
campus gates, then feeder stops). Added kind field ('corridor'/'feeder'/
'campus'). Karanai and Mahindra World City marked kind='feeder'.
Docstring updated to reflect the new structure and kind values.

---

## Phase 2 decisions

### sqlite3.Row → dict conversion before tojson
Jinja's `| tojson` filter cannot serialise `sqlite3.Row` objects directly.
Any route that passes rows to a template for use in a `<script>` block
must convert them: `[dict(r) for r in rows]`. Fixed in `rides.py` for
ride_stops passed to Leaflet map JS and in `bookings.py` for share_trip.

### Fare estimate in booking creation
When a booking is created (`_make_booking` in `bookings.py`), the fare
estimate is recomputed including the new passenger in the occupancy list.
This means the displayed fare reflects the actual split at acceptance time,
not the search-result estimate. The difference is small but honest.

### BEGIN IMMEDIATE scope
`BEGIN IMMEDIATE` is called explicitly as `db.execute("BEGIN IMMEDIATE")`
rather than using `with conn:` context manager. This is intentional: the
context manager uses DEFERRED by default and we need the write lock up
front for the overbooking check.

### IST conversion in Jinja filter
The `|ist` and `|ist_input` filters live in `app.py` as `@app.template_filter`
decorators. They convert the stored UTC string to IST for display. All form
inputs that submit datetimes send IST values; the route converts back to UTC
before storing. This boundary is documented in DECISIONS.md §3 and enforced
consistently — no IST ever reaches the DB.

---

## Phase 3 decisions

### audit_log trigger raises IntegrityError, not OperationalError
SQLite's `RAISE(ABORT, message)` inside a trigger surfaces as
`sqlite3.IntegrityError` in Python's sqlite3 module (not `OperationalError`
as one might expect). Tests accept both exception types with a comment
explaining the mapping, so they remain correct regardless of Python version.

### Phone visibility enforced in route, not template
The `driver_phone` variable is only populated in `rides.py:ride_detail`
when `my_booking` exists AND `my_booking['status'] == 'active'`. The
template merely renders whatever it receives. This means the enforcement
is in the Python layer, testable without rendering HTML.

### test_phase3.py uses tmp_path fixture
Each Phase 3 test gets a fresh seeded DB via pytest's built-in `tmp_path`
fixture. This avoids test-to-test state pollution and means tests can run
in any order or in parallel.

---

## Post-Phase 4 fix — Email format

### College email format: <first_initial><last_initial><DDMM>@srmist.edu.in
SRM KTR issues student emails in the format `gd0320@srmist.edu.in` where:
  - `g`  = first letter of first name
  - `d`  = first letter of last name
  - `03` = day of birth (zero-padded)
  - `20` = month of birth (zero-padded)

All seed accounts updated to this format. The domain validation in auth.py
only checks the suffix `@srmist.edu.in`, so any correctly-formed college
email is accepted at registration — the format of the local part is left
to the student to enter correctly, matching their actual SRM-issued address.

Seed email mapping:
  Admin User  (01-Jan)  → au0101@srmist.edu.in
  Arjun Sharma (15-Jan) → as0115@srmist.edu.in
  Priya Nair   (22-Mar) → pn2203@srmist.edu.in
  Kavya Reddy  (08-Jun) → kr0806@srmist.edu.in
  Rohan Mehta  (30-Sep) → rm3009@srmist.edu.in
  Divya Kumar  (14-Dec) → dk1412@srmist.edu.in

---

## Phase 5A — Correctness & Safety (A1–A9)

### A1 — Ride completion semantics
`POST /rides/<id>/complete` completes a ride that is `in_progress`, or is
`open` and past departure. Downstream effects enforced at the query layer:
- Phone numbers: `driver_phone` only populated in `ride_detail` when
  `my_booking.status == 'active'`. Completed bookings cannot satisfy this.
- Share links: `share_expires_at` was set at booking creation; expiry
  rendering unchanged — completed rides have already-past expiry timestamps.
- SOS: `safety.py:sos` checks `ride["status"] == "completed"` and redirects.

### A2 — Same-gender symmetric enforcement
Both checks happen in `request_seat` before inserting the request:
  - `driver.same_gender_only=1` → reject if passenger.gender != driver.gender
  - `passenger.same_gender_only=1` → reject if driver.gender != passenger.gender
Search already filtered on `passenger.same_gender_only`. Setting the flag
requires gender to be set (enforced in `profile.py`).

### A3 — Report abuse UNIQUE + flagged user restrictions
UNIQUE(reporter_id, reported_id, ride_id) in schema prevents duplicate
reports for the same ride between the same two users. Auto-flag uses
`COUNT(DISTINCT reporter_id)` — the same person filing multiple reports
does not count twice. Flagged users can log in but cannot publish, request
seats, or accept requests; a banner explains on the dashboard.

### A4 — Inbox ranking: passenger reliability, weighted overlap
Separate `score_inbox_request(overlap_km, route_km, passenger_reliability)`
in matching.py. Weights in `config.INBOX_SCORE_WEIGHTS` (0.75/0.25 default).
No time_fit term — the passenger already chose this specific ride.
The `score` column was initially added to `ride_requests` but was removed in
Phase 5B: the inbox, ride detail, and autofill routes all compute the score at
read time from `overlap_km` and `pax_reliability` instead of reading a stored
value. `score_request` (used for search results) is unchanged.

### A5 — OTP HMAC-SHA256
`_hash_otp` now returns `hmac.new(SECRET_KEY, otp, sha256).hexdigest()`.
`_verify_otp_token` uses `hmac.compare_digest` for timing-safe comparison.
Result: an attacker with DB read access cannot verify an OTP without also
knowing SECRET_KEY.

### A6 — CSRF
Flask-WTF's `CSRFProtect` is registered globally. All POST forms include
`{{ csrf_token() }}`. Tests disable CSRF via `WTF_CSRF_ENABLED=False`.
Session cookie is HttpOnly and SameSite=Lax.

### A7 — Login throttling
`login_attempts` table (email, ip_address, attempted_at). After 5 failures
per email+IP in 10 minutes, further attempts (including correct passwords)
are blocked for 10 minutes. No new Python dependency.

### A8 — Config hardening
- FLASK_DEBUG from env var (default 0 / off).
- Startup refuses to run with the default SECRET_KEY unless FLASK_DEBUG=1.
- X-Content-Type-Options: nosniff, X-Frame-Options: DENY,
  Referrer-Policy: strict-origin-when-cross-origin added per-response.
- Zero `|safe` usages found on user content in templates.

### A9 — Ratings table removed
`ratings` table removed from schema.sql as future work. It was not used
by any route. The self-reference check test was updated to verify the
table's absence instead.

### Future work
- Post-ride ratings: add `ratings` table with rater_id, rated_id, ride_id,
  stars (1–5), UNIQUE(ride_id, rater_id, rated_id), CHECK(rater_id != rated_id).
- Reliability score recalculation based on ratings, not just cancellations.
- Admin "unflag with reason" audit trail.
- Off-route pickup (Option B): waypoint insertion into ride_stops with fare recalc.
- Real road-distance routing via OSRM (swap `road_distance()` in matching.py).
- Password reset via email OTP.

---

## Phase 5B — Follow-up hardening and NL search

### CSRF template scan
Added `TestCSRFTemplateScan` in test_followup.py: scans every `.html` template
using a regex, finds every `<form method="post">`, and asserts a `csrf_token`
input is present in the same form block. Confirmed: all 23 POST forms across
12 template files carry the token.

### SECRET_KEY startup guard rewrite
Replaced the fragile `sys.argv` sentinel check with a clean always-starts policy:
- Explicit `SECRET_KEY` in env (not a known placeholder) → use it, no noise.
- Missing, empty, or placeholder key (`CHANGE_ME_IN_PRODUCTION`, `dev-secret-change-me`)
  → generate `secrets.token_hex(32)` per process, print one WARNING to stderr.
  The app always starts in every mode — no `sys.exit` anywhere.
- `FLASK_DEBUG` controls debug mode only; it has no effect on key generation.
- `HOST` and `PORT` are now read from the environment (defaults 127.0.0.1 / 5000)
  so users can run `PORT=5001 python app.py` without editing any file.
The `.env` file is entirely optional. `pip install -r requirements.txt && python app.py`
is the complete quick-start with no further setup required.

### Inbox score computed at read time (column dropped)
`ride_requests.score` column was removed from `schema.sql` in Phase 5B.
The inbox route (`request_inbox`), the ride detail pending-request list, and
the autofill route all compute `score_inbox_request` at read time from
`overlap_km` and `pax_reliability`. Every INSERT into `ride_requests` in
routes, seed, and tests was updated to omit the column. The DB was deleted and
rebuilt from the new schema. This eliminates stale-score drift when weights change.

### .gitignore and file hygiene
Added `.gitignore` covering `*.db`, `.env`, `__pycache__/`, `.pytest_cache/`,
`.vscode/`, `venv/`, `.DS_Store`. Moved `CampusPool_Complete_Technical_...docx`
to `docs/`. Deleted the live `campuspool.db` from the repo.

### NL search architecture
Two parsers are isolated behind a single `parse_query` entry point:
- **Rule-based** (always runs): stop-name alias table + difflib fuzzy matching
  (cutoff 0.6) + time-phrase regex. Multi-word token extraction skips chunks
  that span noise connectors ("to", "from", "at") to avoid Chromepet-to-SRM
  being matched as "Chromepet" only.
- **LLM** (optional, `llm_client.py`): isolated so swapping providers is a
  one-function change (`_build_request`). Falls back to rule-based on any
  exception, timeout, or unrecognised stop names. Sends only query text and
  stop names — never user data. Temperature 0, JSON-only output.
Per-user rate limit (10 req/min) enforced in the search route via session
timestamps, no DB table needed.

### AI is NOT used in matching, fare or safety decisions
The rule-based and LLM parsers only pre-fill the search form. They do not:
- Select or rank rides (that is `score_request` / `score_inbox_request`, pure Python).
- Calculate fares (that is `fare.py`, deterministic arithmetic).
- Trigger SOS, block users, or accept/reject requests.
This boundary is documented here and in README.md so it is auditable.

### Login throttle — additional properties confirmed
- Key: `(email COLLATE NOCASE, ip_address)` pair in `login_attempts` table.
- Unknown emails are throttled identically to known ones (failure recorded before
  the user lookup result is examined), preventing user enumeration.
- Successful login deletes the failure rows for that `(email, ip)` pair, resetting
  the counter cleanly.

### Bugs found during Phase 5B
1. **Subprocess tests missing `sys.path`**: probe scripts written to `tmp_path`
   could not `import config` because the project root was not on the path.
   Fixed by injecting `sys.path.insert(0, project_root)` into each probe script.
2. **ride_requests CHECK on status**: test helper used `status='completed'` which
   is not in the schema's CHECK constraint (`pending/accepted/rejected/cancelled`).
   Fixed to `status='accepted'`.
3. **"srm" in `_NOISE_WORDS`**: the single-word token "SRM" was filtered out before
   alias resolution, so "X to SRM at Y" never resolved the drop stop. Fixed by
   removing stop-abbreviation terms from `_NOISE_WORDS`.
4. **Multi-word chunk spanning connectors**: `_extract_stop_tokens` generated chunks
   like "Chromepet to SRM" which fuzzy-matched Chromepet, consuming the SRM token.
   Fixed by skipping chunks whose inner words include noise connectors.
5. **7-day boundary truncation**: `delta.days > 7` truncates fractional days, so
   exactly 7 days + a few hours returned `days=7` and passed the check. Fixed to
   `delta.total_seconds() > 7 * 86400`.
6. **"today at past time"**: "Velachery to SRM today at 8:00" run at 11:00 returned
   "in the past" error. Fixed in `_parse_time`: when `today` + explicit time is in
   the past, advance one day (same as the no-day-keyword path). Test assertion
   updated to accept either today or tomorrow.