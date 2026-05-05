from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from app.config import get_settings
from app.routers import ai_chat, auth, calendar_api, legacy_api, web

settings = get_settings()
app = FastAPI(title="Medical CRM", docs_url="/docs" if settings.app_debug else None)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.session_secret,
    same_site="lax",
    https_only=False,
)

app.include_router(legacy_api.router)
app.include_router(calendar_api.router)
app.include_router(ai_chat.router)
app.include_router(auth.router)
app.include_router(web.router)

ROOT = Path(__file__).resolve().parent.parent.parent
ASSETS = ROOT / "assets"
UPLOADS = ROOT / "uploads"
if ASSETS.is_dir():
    app.mount("/assets", StaticFiles(directory=str(ASSETS)), name="assets")
if UPLOADS.is_dir():
    app.mount("/uploads", StaticFiles(directory=str(UPLOADS)), name="uploads")


@app.get("/")
async def root():
    from fastapi.responses import RedirectResponse

    return RedirectResponse("/login.php", status_code=302)


@app.get("/health")
async def health():
    return {"status": "ok"}
