# CampusPool

A ride-sharing web app for SRM KTR (Kattankulathur) students. Drivers publish routes along the GST Road corridor; passengers request seats; fares are split proportionally by distance. No money changes hands in the app — it's a cost-sharing tool.

---

## What it is

- **Student-only**: registration requires a `@srmist.edu.in` email and OTP verification.
- **Route-based matching**: only stops already on the driver's route can be chosen; no detours in v1.
- **Proportional fare split**: calculated from fuel price, mileage, and each passenger's boarding/alighting stops.
- **Safety features**: ride-code boarding confirmation, SOS event log, emergency contacts, user reporting, and phone-number privacy (shown only to matched parties while the ride is active).
- **Admin panel**: vehicle approval, user unflagging, audit log.

**AI is NOT used in matching, fare calculation, or safety decisions.** The optional natural-language search only pre-fills the search form — it does not book, request, or rank anything. Matching uses a deterministic weighted-score formula; fare is pure arithmetic; SOS and reporting have no AI involvement. See [docs/DECISIONS.md](docs/DECISIONS.md) for the full rationale.

---

## Setup

### Prerequisites
- Python 3.10 or later
- pip

### Windows

```powershell
cd campus_pool
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
python app.py
```

### macOS / Linux

```bash
cd campus_pool
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
python app.py
```

That's it. No `.env` file is required. The database is created and seeded automatically on first run. Open <http://localhost:5000>.

On first start without a `.env` you will see one warning:

```
[WARNING] SECRET_KEY is not set or is a placeholder. Using a random per-process key...
```

This is harmless for local use. Sessions reset when you restart the app. To get persistent sessions, generate a key and put it in `.env`:

```bash
cp .env.example .env
# Then edit .env and set SECRET_KEY to the output of:
python -c "import secrets; print(secrets.token_hex(32))"
```

### Port conflicts

If port 5000 is busy (macOS AirPlay uses it by default):

```bash
# macOS / Linux
PORT=5001 python app.py

# Windows PowerShell
$env:PORT=5001; python app.py

# Or set HOST/PORT in .env
PORT=5001
```

---

## Demo logins

All demo accounts use password **`Password1`**.

| Role      | Email                | Name         | Notes                    |
|-----------|----------------------|--------------|--------------------------|
| Admin     | au0101@srmist.edu.in | Admin User   | Vehicle approval, unflag |
| Driver 1  | as0115@srmist.edu.in | Arjun Sharma | Has approved car         |
| Driver 2  | pn2203@srmist.edu.in | Priya Nair   | Has approved car         |
| Passenger | kr0806@srmist.edu.in | Kavya Reddy  | Female, same-gender pref |
| Passenger | rm3009@srmist.edu.in | Rohan Mehta  | Male                     |
| Passenger | dk1412@srmist.edu.in | Divya Kumar  | Female, same-gender pref |

---

## Demo walkthrough

A complete end-to-end flow with the seed accounts:

1. **Publish a ride (driver)** — Log in as `as0115@srmist.edu.in`. Go to *Offer a ride*, select the pre-approved car, set a departure time in the future, and add stops Pallavaram → Chromepet → Tambaram → SRM KTR Main Gate. Submit.

2. **Search or use NL search (passenger)** — Log out, log in as `kr0806@srmist.edu.in`. Go to *Find a ride*. Either use the dropdowns (pickup: Chromepet, drop: SRM KTR Main Gate, time: tomorrow morning) or type *"Chromepet to SRM tomorrow at 8am"* in the natural-language box. The form pre-fills with a "We understood: …" banner; edit if needed.

3. **Request a seat** — Click *View & Request* on a matching ride. Choose pickup and drop stops, then submit. The driver receives an in-app notification.

4. **Accept the request (driver)** — Log in as `as0115@srmist.edu.in`. Go to *Rides → ride detail → View requests* (or the inbox link). The passenger with the highest overlap-and-reliability score is marked Recommended. Click *Accept*.

5. **Enter the boarding code (driver)** — On departure, click *Confirm boarding (enter code)*. The passenger shows their 4-digit ride code (visible in *My Bookings*). Enter it; the ride moves to `in_progress`.

6. **Complete the ride** — On the ride detail page, click *Mark ride completed*. Active bookings are set to `completed`, passengers are notified, phone numbers are hidden, and SOS is disabled for this ride.

---

## Tests

```bash
python -m pytest tests/ -v
```

**152 tests, all pass.** Per-file breakdown:

| File                | Tests |
|---------------------|-------|
| test_allocation.py  | 24    |
| test_fare.py        | 21    |
| test_matching.py    | 39    |
| test_phase3.py      | 10    |
| test_phase5a.py     | 22    |
| test_followup.py    | 36    |
| **Total**           | **152** |

---

## Optional: Natural-language search

The search page has a text box for queries like *"Tambaram to SRM tomorrow at 8am"*. It works **without an API key** using a rule-based parser (stop-name alias table, difflib fuzzy matching, time-phrase extraction).

An LLM parser is also available but entirely optional. It is **only used to pre-fill the search form** and is **only tested with mocked responses** — no live LLM calls are made during the test suite. The rule-based parser is the default and the fallback.

To enable the LLM parser:

```bash
# In .env:
NL_SEARCH_ENABLED=true
OPENAI_API_KEY=sk-...
```

Privacy: only the query text and stop names are sent to the LLM — never user IDs, emails, phone numbers, or any ride data. The result only pre-fills the search form; no booking or ranking is performed by AI.

---

## Known limitations

- **No real-time location tracking**: the ride code is a manual boarding check only.
- **Fare is voluntary**: the app shows a suggested split; payment happens offline.
- **haversine × 1.3 distance**: road distance is estimated, not routed. Accurate enough for the corridor but not for detours.
- **Email delivery**: in dev mode (`MAIL_ENABLED=false`) OTPs are printed to the terminal.
- **SQLite concurrency**: WAL mode + `BEGIN IMMEDIATE` handles concurrent booking correctly, but the app is not designed for high concurrency. Use PostgreSQL for production scale.
- **No password reset**: out of scope for v1.

---

## Future work

- Post-ride ratings (schema design in `docs/DECISIONS.md`).
- Real road-distance routing via OSRM or Google Maps (swap `road_distance()` in `matching.py`).
- Password reset via email OTP.
- Push notifications (currently in-app only).
- Off-route pickup support (Option B in `docs/DECISIONS.md`).
