# Deploying the Python Medical CRM

## Prerequisites

- Python 3.11+
- MySQL 8.x (or compatible) with an empty or existing `medical_dashboard` database
- Reverse proxy (nginx, IIS, Caddy) optional but recommended for HTTPS

## Setup

1. Copy `crm_app/.env.example` to `crm_app/.env` and set:

   - `DATABASE_URL` — SQLAlchemy URL, e.g. `mysql+pymysql://user:pass@host:3306/medical_dashboard?charset=utf8mb4`
   - `SESSION_SECRET` — long random string for cookie signing
   - `ENCRYPTION_KEY` — must match the legacy PHP `helpers.php` key if you reuse encrypted Gupshup passwords

2. Create a virtual environment and install dependencies:

   ```bash
   cd crm_app
   python -m venv .venv
   .venv\Scripts\activate
   pip install -r requirements.txt
   ```

3. Run database migrations (creates tables from SQLAlchemy models):

   ```bash
   set DATABASE_URL=mysql+pymysql://...
   alembic upgrade head
   ```

4. Start the application:

   ```bash
   uvicorn app.main:app --host 0.0.0.0 --port 8000
   ```

   Static assets are served from the parent folder’s `assets/` and `uploads/` at `/assets` and `/uploads`.

## URLs (PHP compatibility)

The app exposes the same paths as the PHP version (`/login.php`, `/dashboard.php`, `/api.php`, `/calendar_actions.php`, etc.) so you can swap the upstream from PHP-FPM to Uvicorn behind your proxy.

## HTTPS and sessions

For production, terminate TLS at the proxy and set `https_only=True` on `SessionMiddleware` in `app/main.py` when appropriate.

## Reminder cron

Schedule `python scripts/cron_reminders.py` from the `crm_app` directory every minute (same behaviour as `cron.php`).

## Rotating off PHP

1. Point traffic to the Python service.
2. Remove or archive PHP entrypoints once validated.
3. Database credentials must no longer live in `db.php`; use environment variables only.
