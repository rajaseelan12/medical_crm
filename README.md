# Medical CRM

PHP + MySQL CRM with a **Python (FastAPI)** port for organizations that do not want to run PHP in production.

**GitHub bundle:** this tree is a self-contained copy you can use as the Git repo root. See [`GITHUB_UPLOAD.md`](GITHUB_UPLOAD.md) for what to push and how.

## Repository layout

| Path | Description |
|------|----------------|
| [`crm_app/`](crm_app/) | Python application (API, Jinja2 UI, Alembic, cron script) |
| [`crm_app/DEPLOY_PYTHON.md`](crm_app/DEPLOY_PYTHON.md) | Ubuntu / server deployment steps |
| [`assets/`](assets/) | Shared static assets (CSS, JS, images) |
| [`uploads/`](uploads/) | User-uploaded files (logos); not committed by default (see `.gitignore`) |
| `*.php` | Legacy PHP entrypoints (optional if you run only Python) |

## Quick start (Python)

1. Clone the repo and place `crm_app` next to `assets/` and `uploads/` (same parent folder).
2. Copy [`crm_app/.env.example`](crm_app/.env.example) to `crm_app/.env` and set `DATABASE_URL`, `SESSION_SECRET`, and `ENCRYPTION_KEY`.
3. From `crm_app/`:

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   alembic upgrade head
   uvicorn app.main:app --host 0.0.0.0 --port 8000
   ```

4. Open `http://localhost:8000/login.php` (URLs match the legacy PHP paths for easier migration).

## GitHub Actions

CI runs on push and pull requests: installs dependencies from `crm_app/requirements.txt` and compiles the Python package to catch syntax errors.

## Configuration

- **Never commit** `crm_app/.env` or real database passwords. PHP `db.php` expects `MEDICAL_CRM_DB_*` environment variables if you still run PHP.
- For **Dependabot** (optional), this repo includes [`.github/dependabot.yml`](.github/dependabot.yml) for pip updates under `crm_app/`.

## License

Specify your organization’s license in a `LICENSE` file if you open-source or mirror this repository.
