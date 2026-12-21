"""
app.py — CampusPool application entry point.

Usage:
    pip install -r requirements.txt
    python app.py

The DB is created and seeded automatically on first run.
"""

from datetime import datetime, timezone, timedelta

from flask import Flask, render_template, session, redirect, url_for
from flask_wtf.csrf import CSRFProtect

import config
import db as database
from seed import seed_demo_data
from routes.auth import auth_bp
from routes.profile import profile_bp
from routes.rides import rides_bp
from routes.bookings import bookings_bp
from routes.safety import safety_bp
from routes.admin import admin_bp


def create_app() -> Flask:
    app = Flask(__name__)
    app.secret_key = config.SECRET_KEY

    # A8: Session cookie hardening
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

    # ── CSRF protection ───────────────────────────────────────────────────────
    # Disabled in test mode via app.config["WTF_CSRF_ENABLED"] = False.
    csrf = CSRFProtect()
    csrf.init_app(app)

    # ── DB lifecycle ──────────────────────────────────────────────────────────
    app.teardown_appcontext(database.close_db)

    # ── Blueprints ────────────────────────────────────────────────────────────
    app.register_blueprint(auth_bp)
    app.register_blueprint(profile_bp)
    app.register_blueprint(rides_bp)
    app.register_blueprint(bookings_bp)
    app.register_blueprint(safety_bp)
    app.register_blueprint(admin_bp)

    # ── Main routes ───────────────────────────────────────────────────────────
    from flask import Blueprint
    main_bp = Blueprint("main", __name__)

    @main_bp.route("/")
    def index():
        if "user_id" in session:
            return redirect(url_for("main.dashboard"))
        return redirect(url_for("auth.login"))

    @main_bp.route("/dashboard")
    def dashboard():
        if "user_id" not in session:
            return redirect(url_for("auth.login"))
        db = database.get_db()
        user = db.execute(
            "SELECT * FROM users WHERE id = ?", (session["user_id"],)
        ).fetchone()
        if not user:
            session.clear()
            return redirect(url_for("auth.login"))

        # Upcoming rides (as driver)
        my_rides = db.execute(
            """SELECT r.*, COUNT(b.id) AS booked_count
               FROM rides r
               LEFT JOIN bookings b ON b.ride_id = r.id AND b.status = 'active'
               WHERE r.driver_id = ? AND r.status IN ('open','in_progress')
               GROUP BY r.id
               ORDER BY r.departure_time LIMIT 5""",
            (session["user_id"],),
        ).fetchall()

        # Upcoming bookings (as passenger)
        my_bookings = db.execute(
            """SELECT b.*, r.departure_time, u.name AS driver_name,
                      s1.name AS pickup_name, s2.name AS drop_name
               FROM bookings b
               JOIN rides r ON r.id = b.ride_id
               JOIN users u ON u.id = r.driver_id
               JOIN ride_requests rr ON rr.id = b.request_id
               JOIN stops s1 ON s1.id = rr.pickup_stop_id
               JOIN stops s2 ON s2.id = rr.drop_stop_id
               WHERE b.passenger_id = ? AND b.status = 'active'
               ORDER BY r.departure_time LIMIT 5""",
            (session["user_id"],),
        ).fetchall()

        # Unread notification count
        notif_count = db.execute(
            "SELECT COUNT(*) FROM notifications WHERE user_id = ? AND read_at IS NULL",
            (session["user_id"],),
        ).fetchone()[0]

        # Has approved vehicle?
        has_vehicle = db.execute(
            "SELECT 1 FROM vehicles WHERE owner_id = ? AND is_approved = 1",
            (session["user_id"],),
        ).fetchone() is not None

        return render_template(
            "dashboard.html",
            user=user,
            my_rides=my_rides,
            my_bookings=my_bookings,
            notif_count=notif_count,
            has_vehicle=has_vehicle,
        )

    app.register_blueprint(main_bp)

    # ── A8: Security headers ──────────────────────────────────────────────────
    @app.after_request
    def add_security_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"]        = "DENY"
        response.headers["Referrer-Policy"]        = "strict-origin-when-cross-origin"
        return response

    # ── Context processor ─────────────────────────────────────────────────────
    @app.context_processor
    def inject_user():
        user = None
        notif_count = 0
        if "user_id" in session:
            user = database.get_db().execute(
                "SELECT id, name, role FROM users WHERE id = ?",
                (session["user_id"],),
            ).fetchone()
            notif_count = database.get_db().execute(
                "SELECT COUNT(*) FROM notifications WHERE user_id = ? AND read_at IS NULL",
                (session["user_id"],),
            ).fetchone()[0]
        return {
            "current_user": user,
            "notif_count": notif_count,
            "config": config,   # exposes config.* in every template
        }

    # ── Template filters ──────────────────────────────────────────────────────
    @app.template_filter("ist")
    def to_ist(utc_str: str) -> str:
        """Convert 'YYYY-MM-DDTHH:MM:SSZ' UTC to IST display string."""
        if not utc_str:
            return ""
        try:
            dt = datetime.fromisoformat(utc_str.replace("Z", "+00:00"))
            ist = dt + timedelta(hours=5, minutes=30)
            return ist.strftime("%d %b %Y, %I:%M %p IST")
        except ValueError:
            return utc_str

    @app.template_filter("ist_input")
    def to_ist_input(utc_str: str) -> str:
        """Convert UTC string to datetime-local input format (IST)."""
        if not utc_str:
            return ""
        try:
            dt = datetime.fromisoformat(utc_str.replace("Z", "+00:00"))
            ist = dt + timedelta(hours=5, minutes=30)
            return ist.strftime("%Y-%m-%dT%H:%M")
        except ValueError:
            return ""

    return app


if __name__ == "__main__":
    database.init_db()
    seed_demo_data()
    app = create_app()
    app.run(debug=config.FLASK_DEBUG, host=config.HOST, port=config.PORT)
