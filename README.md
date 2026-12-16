# Bloodline Connect

Bloodline Connect is a local-first donor and blood-request coordination prototype. It is **not** a validated blood establishment computer system and must not be used to determine donor eligibility, release blood components, allocate transfusions, or represent stock as available for clinical use.

## Run locally

Use Python 3.10 or newer. Open a terminal in this folder and run:

```bash
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# macOS/Linux: source .venv/bin/activate
python -m pip install -r requirements.txt
python backend.py
```

Open `http://127.0.0.1:5000/setup` and create the first administrator. Use a unique password of at least 12 characters. The setup page closes after the first administrator exists. Donors can then create donor accounts through **Register**. Do not expose this development server to the public internet.

The default SQLite database is stored at `instance/bloodline.db`. The application creates the database tables when started with `python backend.py`. Back up this file before changing the code or database.

## Database and demo records

The uploaded archive included a populated SQLite database, which you confirmed is dummy data. It is intentionally omitted from this clean project package. On the first run, the app creates a fresh empty `instance/bloodline.db`; use `/setup` to create the initial administrator. Optional demo fixtures can be seeded with `BLOODLINE_DEMO_DATA=1` on a disposable database. No database migration tool is included yet, so test schema changes against a separate copy.

## Optional configuration

- `BLOODLINE_SECRET_KEY`: set a long random value for repeatable sessions across processes. If omitted, a local key is generated in `instance/secret_key`.
- `DATABASE_URL`: SQLAlchemy database URL, if you intentionally configure another database.
- `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT`, `DB_NAME`: legacy MySQL connection settings used only when both user and password are set.
- `COOKIE_SECURE=1`: set only when serving behind HTTPS. Do not enable this for plain local HTTP.
- `BLOODLINE_DEMO_DATA=1`: opt in to the bundled demo fixture seeding. Demo credentials and records are for disposable test databases only.

## Current scope and cautions

The app provides administrator and donor accounts, donor records, hospital blood-request records, basic donation history, simple filters, and a responsive interface. Donation history does not update blood inventory or fulfill a request. Request state changes remain an explicit staff action.

This build is still a prototype. It has no schema migrations, automated backups or restore test, rate limiting, MFA, audit/event history, notification service, donor appointment scheduling, lab screening workflow, component inventory, quarantine/release, expiry tracking, compatibility workflow, or validated integration layer. Input validation and duplicate-contact handling also need a full pass. Complete the project plan in `AUDIT_AND_ROADMAP.md` before considering any deployment.

## Tests

Run the included smoke tests with:

```bash
python -m unittest discover -s tests -v
```

The tests use a temporary database and do not read or alter the original archive.

## Host for free on PythonAnywhere (demo / presentation)

GitHub Pages only serves static sites and cannot run Flask or SQLite. To host this app publicly for free from your GitHub repository:

1. Create a free Beginner account on [PythonAnywhere](https://www.pythonanywhere.com/) and open a **Bash** console.
2. Clone your repository and create a virtual environment:
   ```bash
   git clone https://github.com/palakkatariya555-droid/bloodline-connect.git
   cd bloodline-connect
   python3 -m venv .venv
   .venv/bin/pip install -r requirements.txt
   ```
3. In the **Web** tab, click **Add a new web app** → **Manual configuration** → **Python 3.12** (or matching version).
4. Set **Source code** to `/home/<your-username>/bloodline-connect` and **Virtualenv** to `/home/<your-username>/bloodline-connect/.venv`.
5. Open the **WSGI configuration file** and replace its contents with:
   ```python
   import os
   import sys

   path = "/home/<your-username>/bloodline-connect"
   if path not in sys.path:
       sys.path.insert(0, path)

   os.environ["BLOODLINE_SECRET_KEY"] = "replace-with-a-long-random-secret"
   os.environ["COOKIE_SECURE"] = "1"
   # Optional: auto-seed dummy data if the database is empty (for presentation only)
   os.environ["BLOODLINE_DEMO_DATA"] = "1"

   from wsgi import application
   ```
6. Enable **Force HTTPS** under the Web tab's Security section, then click **Reload**.
7. Open `https://<your-username>.pythonanywhere.com/`. Only use dummy records on a public demo instance.
