-- CampusPool database schema
-- Loaded automatically by db.py on first startup. Do not run manually.
--
-- TIMESTAMP CONVENTION:
--   Every timestamp column is TEXT stored as 'YYYY-MM-DDTHH:MM:SSZ' (UTC).
--   Convert to IST (UTC+5:30) only at the UI boundary (Jinja filter / JS).
--   Never store local time in the DB.
--
-- NOTE: Inline comments (--) are intentionally kept off column-definition lines
-- to avoid SQLite executescript parser issues. All explanations are in block
-- comments above each table or column group.

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- ─────────────────────────────────────────────────────────────────────────────
-- STOPS
-- Static catalogue seeded at startup from stops_data.py.
-- kind: 'corridor' | 'feeder' | 'campus'
-- lat/lng: approximate WGS-84 coordinates (see stops_data.py VERIFY tags)
-- ─────────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS stops (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    name    TEXT    NOT NULL UNIQUE,
    area    TEXT    NOT NULL,
    kind    TEXT    NOT NULL DEFAULT 'corridor'
                    CHECK(kind IN ('corridor', 'feeder', 'campus')),
    lat     REAL    NOT NULL,
    lng     REAL    NOT NULL
);

-- ─────────────────────────────────────────────────────────────────────────────
-- USERS
-- email: COLLATE NOCASE so lookups are case-insensitive.
-- phone: shown only to matched parties (enforced in db.py helpers, not templates).
-- role: 'student' | 'admin'
-- gender: 'M' | 'F' | 'O' | NULL (NULL = not set)
-- same_gender_only: 1 = prefers rides with same gender only
-- is_verified: 1 after OTP confirmed
-- reliability_score: 0.0-1.0, decreases on late cancellations
-- is_flagged: 1 when auto-flagged for repeated reports/cancellations
-- NOTE: is_driver_approved removed (Phase 0 rev #7).
--       Use vehicles.is_approved as sole source of truth.
-- ─────────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS users (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    email               TEXT    NOT NULL UNIQUE COLLATE NOCASE,
    reg_number          TEXT    NOT NULL UNIQUE,
    name                TEXT    NOT NULL,
    phone               TEXT    NOT NULL,
    password_hash       TEXT    NOT NULL,
    role                TEXT    NOT NULL DEFAULT 'student'
                                CHECK(role IN ('student', 'admin')),
    gender              TEXT    CHECK(gender IN ('M', 'F', 'O')),
    same_gender_only    INTEGER NOT NULL DEFAULT 0
                                CHECK(same_gender_only IN (0, 1)),
    is_verified         INTEGER NOT NULL DEFAULT 0
                                CHECK(is_verified IN (0, 1)),
    reliability_score   REAL    NOT NULL DEFAULT 1.0
                                CHECK(reliability_score BETWEEN 0.0 AND 1.0),
    report_count        INTEGER NOT NULL DEFAULT 0
                                CHECK(report_count >= 0),
    cancel_count        INTEGER NOT NULL DEFAULT 0
                                CHECK(cancel_count >= 0),
    is_flagged          INTEGER NOT NULL DEFAULT 0
                                CHECK(is_flagged IN (0, 1)),
    created_at          TEXT    NOT NULL
                                DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- ─────────────────────────────────────────────────────────────────────────────
-- EMERGENCY CONTACTS
-- ─────────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS emergency_contacts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name        TEXT    NOT NULL,
    phone       TEXT    NOT NULL,
    relation    TEXT
);

-- ─────────────────────────────────────────────────────────────────────────────
-- VEHICLES
-- type: 'car' | 'bike' (v1 only)
-- seats: passenger seats excluding driver; 1-6
-- is_approved: sole driver-approval source of truth (see DECISIONS.md #7)
-- ─────────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS vehicles (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id        INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    type            TEXT    NOT NULL
                    CHECK(type IN ('car', 'bike')),
    number_plate    TEXT    NOT NULL UNIQUE,
    seats           INTEGER NOT NULL
                    CHECK(seats BETWEEN 1 AND 6),
    mileage_kmpl    REAL    NOT NULL
                    CHECK(mileage_kmpl > 0),
    is_approved     INTEGER NOT NULL DEFAULT 0
                    CHECK(is_approved IN (0, 1))
);

-- ─────────────────────────────────────────────────────────────────────────────
-- RIDES
-- total_seats: capacity per segment (not per ride; see DECISIONS.md)
-- fuel_price_per_l: rupees per litre at time of publishing
-- status: 'full' removed (Phase 0 rev #7); availability derived per segment
-- departure_time: UTC, format YYYY-MM-DDTHH:MM:SSZ
-- ─────────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS rides (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    driver_id           INTEGER NOT NULL REFERENCES users(id),
    vehicle_id          INTEGER NOT NULL REFERENCES vehicles(id),
    departure_time      TEXT    NOT NULL,
    total_seats         INTEGER NOT NULL
                        CHECK(total_seats > 0),
    fuel_price_per_l    REAL    NOT NULL
                        CHECK(fuel_price_per_l > 0),
    status              TEXT    NOT NULL DEFAULT 'open'
                        CHECK(status IN ('open', 'in_progress', 'completed', 'cancelled')),
    cancel_reason       TEXT,
    cancelled_at        TEXT,
    created_at          TEXT    NOT NULL
                        DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- Fast lookup of open/upcoming rides by time
CREATE INDEX IF NOT EXISTS idx_rides_departure_status
    ON rides(departure_time, status);

-- ─────────────────────────────────────────────────────────────────────────────
-- RIDE_STOPS
-- Ordered waypoints of a ride.
-- stop_order: 0-based consecutive integer
-- cumulative_km: km from stop_order=0; segment km = next.cumulative_km - this.cumulative_km
-- UNIQUE(ride_id, stop_id): each stop appears at most once per ride
-- ─────────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS ride_stops (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    ride_id         INTEGER NOT NULL REFERENCES rides(id) ON DELETE CASCADE,
    stop_id         INTEGER NOT NULL REFERENCES stops(id),
    stop_order      INTEGER NOT NULL,
    cumulative_km   REAL    NOT NULL
                    CHECK(cumulative_km >= 0),
    UNIQUE(ride_id, stop_id),
    UNIQUE(ride_id, stop_order)
);

-- ─────────────────────────────────────────────────────────────────────────────
-- RIDE_REQUESTS
-- Passenger asks to join a ride.
-- pickup_index / drop_index: stop_order values stored here to avoid sub-selects
--   in the segment capacity query on every evaluation.
-- drop_index > pickup_index enforced by CHECK.
-- detour_km removed (Phase 0 rev #1, Option A).
-- score column removed (Phase 5B): inbox ranking is computed at read time from
--   overlap_km and passenger reliability_score; storing it caused drift when
--   weights changed. See matching.py:score_inbox_request and DECISIONS.md.
-- Status flow: pending -> accepted | rejected | cancelled
-- Partial unique index below replaces UNIQUE(ride_id, passenger_id).
-- ─────────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS ride_requests (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    ride_id         INTEGER NOT NULL REFERENCES rides(id),
    passenger_id    INTEGER NOT NULL REFERENCES users(id),
    pickup_stop_id  INTEGER NOT NULL REFERENCES stops(id),
    drop_stop_id    INTEGER NOT NULL REFERENCES stops(id),
    pickup_index    INTEGER NOT NULL,
    drop_index      INTEGER NOT NULL
                    CHECK(drop_index > pickup_index),
    status          TEXT    NOT NULL DEFAULT 'pending'
                    CHECK(status IN ('pending', 'accepted', 'rejected', 'cancelled')),
    cancel_reason   TEXT,
    cancelled_at    TEXT,
    created_at      TEXT    NOT NULL
                    DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- Partial unique index: at most one active (pending or accepted) request per
-- passenger per ride. Rejected/cancelled don't block re-request (Phase 0 rev #2).
CREATE UNIQUE INDEX IF NOT EXISTS uq_ride_request_active
    ON ride_requests(ride_id, passenger_id)
    WHERE status IN ('pending', 'accepted');

-- Driver inbox query: all pending requests for a ride
CREATE INDEX IF NOT EXISTS idx_ride_requests_ride_status
    ON ride_requests(ride_id, status);

-- ─────────────────────────────────────────────────────────────────────────────
-- BOOKINGS
-- Accepted requests become bookings.
-- ride_code: 4-digit plain text shown to passenger, entered by driver at pickup.
--   Stored plain (not hashed) because it must be displayed to the passenger.
-- code_attempts: locked after RIDE_CODE_MAX_ATTEMPTS failures (default 3).
-- boarded_at: set when driver enters correct code; triggers in_progress state.
-- share_token: random unguessable hex for read-only share-trip link.
-- share_expires_at: link expires (departure_time + SHARE_LINK_LIFETIME_HOURS).
-- ─────────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS bookings (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id      INTEGER NOT NULL UNIQUE REFERENCES ride_requests(id),
    ride_id         INTEGER NOT NULL REFERENCES rides(id),
    passenger_id    INTEGER NOT NULL REFERENCES users(id),
    pickup_index    INTEGER NOT NULL,
    drop_index      INTEGER NOT NULL
                    CHECK(drop_index > pickup_index),
    ride_code       TEXT    NOT NULL,
    code_attempts   INTEGER NOT NULL DEFAULT 0,
    boarded_at      TEXT,
    share_token     TEXT    NOT NULL UNIQUE,
    share_expires_at TEXT   NOT NULL,
    fare_estimate   REAL    NOT NULL DEFAULT 0.0,
    status          TEXT    NOT NULL DEFAULT 'active'
                    CHECK(status IN ('active', 'completed', 'cancelled')),
    created_at      TEXT    NOT NULL
                    DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- Segment capacity query: all active bookings for a ride
CREATE INDEX IF NOT EXISTS idx_bookings_ride_status
    ON bookings(ride_id, status);

-- ─────────────────────────────────────────────────────────────────────────────
-- NOTIFICATIONS
-- In-app messages: acceptance/rejection, cancellations, alternative matches.
-- read_at: NULL = unread; set to UTC timestamp when user views it.
-- ─────────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS notifications (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    message     TEXT    NOT NULL,
    created_at  TEXT    NOT NULL
                DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    read_at     TEXT
);

-- ─────────────────────────────────────────────────────────────────────────────
-- REPORTS
-- CHECK(reporter_id != reported_id): cannot report yourself.
-- UNIQUE(reporter_id, reported_id, ride_id): one report per pair per ride.
-- ─────────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS reports (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    reporter_id     INTEGER NOT NULL REFERENCES users(id),
    reported_id     INTEGER NOT NULL REFERENCES users(id),
    ride_id         INTEGER REFERENCES rides(id),
    reason          TEXT    NOT NULL,
    created_at      TEXT    NOT NULL
                    DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    CHECK(reporter_id != reported_id),
    UNIQUE(reporter_id, reported_id, ride_id)
);

-- ─────────────────────────────────────────────────────────────────────────────
-- BLOCKS
-- CHECK(blocker_id != blocked_id): cannot block yourself.
-- ─────────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS blocks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    blocker_id  INTEGER NOT NULL REFERENCES users(id),
    blocked_id  INTEGER NOT NULL REFERENCES users(id),
    created_at  TEXT    NOT NULL
                DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    CHECK(blocker_id != blocked_id),
    UNIQUE(blocker_id, blocked_id)
);

-- ─────────────────────────────────────────────────────────────────────────────
-- SOS_EVENTS
-- ─────────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS sos_events (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id         INTEGER NOT NULL REFERENCES users(id),
    ride_id         INTEGER NOT NULL REFERENCES rides(id),
    triggered_at    TEXT    NOT NULL
                    DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    resolved_at     TEXT,
    notes           TEXT
);

-- ─────────────────────────────────────────────────────────────────────────────
-- AUDIT_LOG
-- Immutable append-only log. Triggers below prevent UPDATE/DELETE.
-- actor_id: NULL for system actions.
-- detail: JSON string with extra context.
-- ─────────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS audit_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_id    INTEGER REFERENCES users(id),
    action      TEXT    NOT NULL,
    target_type TEXT,
    target_id   INTEGER,
    detail      TEXT,
    created_at  TEXT    NOT NULL
                DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- Immutability triggers: any UPDATE or DELETE on audit_log raises ABORT.
CREATE TRIGGER IF NOT EXISTS trg_audit_log_no_update
    BEFORE UPDATE ON audit_log
    FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'audit_log rows are immutable and cannot be updated');
END;

CREATE TRIGGER IF NOT EXISTS trg_audit_log_no_delete
    BEFORE DELETE ON audit_log
    FOR EACH ROW
BEGIN
    SELECT RAISE(ABORT, 'audit_log rows are immutable and cannot be deleted');
END;

-- RATINGS table removed (Phase 5A A9): listed as future work.
-- See docs/DECISIONS.md.

-- ─────────────────────────────────────────────────────────────────────────────
-- LOGIN_ATTEMPTS
-- Tracks failed login attempts per email+IP for throttling.
-- No external dependency — the application queries this table on every login.
-- attempted_at: UTC timestamp of each failed attempt.
-- ─────────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS login_attempts (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    email           TEXT    NOT NULL COLLATE NOCASE,
    ip_address      TEXT    NOT NULL,
    attempted_at    TEXT    NOT NULL
                    DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_login_attempts_email_ip
    ON login_attempts(email, ip_address, attempted_at);

-- ─────────────────────────────────────────────────────────────────────────────
-- OTP_TOKENS
-- token_hash: SHA-256 hex of the raw OTP. Raw OTP is never stored.
-- attempts: failed verification attempts; token voided after OTP_MAX_ATTEMPTS.
-- ─────────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS otp_tokens (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token_hash  TEXT    NOT NULL,
    attempts    INTEGER NOT NULL DEFAULT 0,
    expires_at  TEXT    NOT NULL,
    used        INTEGER NOT NULL DEFAULT 0
                CHECK(used IN (0, 1))
);
