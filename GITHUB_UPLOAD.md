# What this folder contains (ready for GitHub)

Use **`medical-crm-new`** as the **root** of a new Git repository (`git init` here, then push).

## Included paths

| Item | Purpose |
|------|--------|
| **`crm_app/`** | Python FastAPI app, Alembic, `requirements.txt`, `.env.example`, templates, scripts |
| **`assets/`** | Static CSS, JS, images for the web UI |
| **`uploads/`** | User files directory (may be empty or contain samples; do not commit secrets) |
| **`*.php`** | Legacy PHP pages (optional if you run only Python) |
| **`db.php`** | Legacy DB bootstrap (uses `MEDICAL_CRM_DB_*` env vars; no DDL) |
| **`.github/`** | CI workflow + Dependabot |
| **`.gitignore`** | Ignores `.env`, `.venv`, `uploads/*` (except tracked `.gitkeep` if present), logs, etc. |
| **`README.md`** | Project overview and quick start |

## Before `git push`

1. **Delete** `crm_app/.env` if it was copied from your machine (never push real secrets).
2. Keep **`crm_app/.env.example`** only; recreate `.env` on the server or locally after clone.
3. From this folder:

   ```bash
   cd medical-crm-new   # or stay inside if you opened this folder as project root
   git init
   git add .
   git status          # confirm no .env or credentials
   git commit -m "Initial commit: Medical CRM"
   git remote add origin https://github.com/YOUR_USER/YOUR_REPO.git
   git branch -M main
   git push -u origin main
   ```

## Optional: exclude heavy or private `uploads/`

If `uploads/` contains real customer logos, remove them before commit and keep only `.gitkeep`, or rely on `.gitignore` (uploads are ignored except `.gitkeep` when using the repo root `.gitignore` from the template).
