"""
verify_app.py — Full smoke test of every route.
Run:  python verify_app.py
"""
import os, sys

TEST_DB = 'verify_smoke_test.db'
if os.path.exists(TEST_DB):
    os.remove(TEST_DB)

os.environ['DATABASE_PATH'] = TEST_DB
import config
config.DATABASE_PATH = TEST_DB

import db
db.init_db()
from seed import seed_demo_data
seed_demo_data()

from app import create_app
app = create_app()
app.config['TESTING'] = True
app.config['WTF_CSRF_ENABLED'] = False

PASS = 0
FAIL = 0

def check(label, cond, detail=""):
    global PASS, FAIL
    if cond:
        print(f"  ✓  {label}")
        PASS += 1
    else:
        print(f"  ✗  {label}  {detail}")
        FAIL += 1

with app.test_client() as c:
    # ── Unauthenticated ───────────────────────────────────────────────────
    r = c.get('/login');       check("GET /login 200",    r.status_code == 200)
    r = c.get('/register');    check("GET /register 200", r.status_code == 200)
    r = c.get('/');            check("GET / -> 302",      r.status_code == 302)
    r = c.get('/dashboard');   check("GET /dashboard -> 302 (not logged in)", r.status_code == 302)
    r = c.get('/rides/search');check("GET /rides/search -> 302 (not logged in)", r.status_code == 302)

    # ── Login as driver ───────────────────────────────────────────────────
    # Email format: <first_initial><last_initial><DDMM>@srmist.edu.in
    # Arjun Sharma, DOB 15-Jan → as0115@srmist.edu.in
    r = c.post('/login', data={'email':'as0115@srmist.edu.in','password':'Password1'},
               follow_redirects=True)
    check("Login driver 200", r.status_code == 200)
    check("Dashboard after login", b'Welcome' in r.data or b'Dashboard' in r.data or b'Find' in r.data)

    # ── Authenticated pages ───────────────────────────────────────────────
    r = c.get('/dashboard');          check("GET /dashboard 200", r.status_code == 200)
    r = c.get('/rides/search');       check("GET /rides/search 200", r.status_code == 200)
    r = c.get('/rides/publish')
    # 200 = form shown; 302 = redirect to vehicles (no approved vehicle) or rate-limited
    check("GET /rides/publish reachable", r.status_code in (200, 302))
    r = c.get('/my-bookings');        check("GET /my-bookings 200", r.status_code == 200)
    r = c.get('/profile');            check("GET /profile 200", r.status_code == 200)
    r = c.get('/profile/vehicles');   check("GET /profile/vehicles 200", r.status_code == 200)
    r = c.get('/profile/emergency');  check("GET /profile/emergency 200", r.status_code == 200)

    # ── Ride detail ───────────────────────────────────────────────────────
    conn = db.open_db(TEST_DB)
    # Find a ride owned by Arjun — his reg number is RA2112001001
    arjun = conn.execute("SELECT id FROM users WHERE reg_number='RA2112001001'").fetchone()
    ride1 = conn.execute("SELECT id FROM rides WHERE driver_id=? LIMIT 1", (arjun['id'],)).fetchone()
    bk_row = conn.execute("SELECT share_token FROM bookings LIMIT 1").fetchone()
    conn.close()
    if ride1:
        r = c.get(f'/rides/{ride1["id"]}')
        check(f"GET /rides/{ride1['id']} 200", r.status_code == 200)
        r = c.get(f'/rides/{ride1["id"]}/requests')
        check(f"GET /rides/{ride1['id']}/requests 200 (driver)", r.status_code == 200)
        r = c.get(f'/rides/{ride1["id"]}/enter-code')
        check(f"GET /rides/{ride1['id']}/enter-code 200 (driver)", r.status_code == 200)

    # ── Admin (should be 302 for non-admin) ───────────────────────────────
    r = c.get('/admin/');  check("GET /admin/ 302 for non-admin", r.status_code == 302)

    # ── Safety pages ──────────────────────────────────────────────────────
    if ride1:
        r = c.get(f'/safety/sos/{ride1["id"]}')
        check(f"GET /safety/sos/{ride1['id']} 200 (driver is participant)", r.status_code == 200)

    # ── Logout ────────────────────────────────────────────────────────────
    r = c.get('/logout', follow_redirects=True)
    check("Logout -> login page", r.status_code == 200)

    # ── Login as admin ────────────────────────────────────────────────────
    # Admin User, DOB 01-Jan → au0101@srmist.edu.in
    r = c.post('/login', data={'email':'au0101@srmist.edu.in','password':'Password1'},
               follow_redirects=True)
    check("Login admin", r.status_code == 200)
    r = c.get('/admin/');      check("GET /admin/ 200 for admin", r.status_code == 200)
    r = c.get('/admin/audit'); check("GET /admin/audit 200",      r.status_code == 200)

    # ── Share-trip link (unauthenticated) ─────────────────────────────────
    c.get('/logout')
    if bk_row:
        r = c.get(f'/share/{bk_row["share_token"]}')
        check(f"GET /share/<token> 200 (no login)", r.status_code == 200)

    r = c.get('/share/invalidtoken00000000000000000000000000000000000')
    check("GET /share/bad_token 404", r.status_code == 404)

os.remove(TEST_DB)
print(f"\n{'='*48}")
print(f"  {PASS} passed  |  {FAIL} failed")
print('='*48)
if FAIL:
    sys.exit(1)
