from pathlib import Path

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from passlib.context import CryptContext
from sqlalchemy import func as sa_func, text
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Organization

router = APIRouter()
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
templates = Jinja2Templates(directory=str(Path(__file__).resolve().parent.parent / "templates"))


@router.get("/login.php", response_class=HTMLResponse)
async def login_get(request: Request):
    if request.session.get("org_id"):
        return RedirectResponse("/dashboard.php", status_code=302)
    return templates.TemplateResponse(
        "login.html",
        {"request": request, "msg": None},
    )


@router.post("/login.php", response_class=HTMLResponse)
async def login_post(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db),
):
    email = email.strip()
    org = db.query(Organization).filter(Organization.email == email).first()
    if org and pwd_context.verify(password, org.password):
        request.session["org_id"] = org.id
        request.session["org_name"] = org.org_name
        request.session["user_type"] = "admin"
        request.session.pop("user_id", None)
        request.session.pop("user_name", None)
        request.session.pop("doctor_id", None)
        return RedirectResponse("/dashboard.php", status_code=302)

    row = db.execute(
        text(
            """
            SELECT u.id, u.org_id, u.name, u.password, u.doctor_id, o.org_name
            FROM users u
            JOIN organizations o ON u.org_id = o.id
            WHERE u.email = :e
            """
        ),
        {"e": email},
    ).mappings().first()
    if row and pwd_context.verify(password, row["password"]):
        request.session["org_id"] = row["org_id"]
        request.session["org_name"] = row["org_name"]
        request.session["user_id"] = row["id"]
        request.session["user_name"] = row["name"]
        request.session["user_type"] = "user"
        request.session["doctor_id"] = row["doctor_id"]
        return RedirectResponse("/dashboard.php", status_code=302)

    return templates.TemplateResponse(
        "login.html",
        {"request": request, "msg": "Invalid credentials."},
        status_code=401,
    )


@router.get("/logout.php")
async def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login.php", status_code=302)


@router.api_route("/register.php", methods=["GET", "POST"], response_class=HTMLResponse)
async def register(request: Request, db: Session = Depends(get_db)):
    if request.session.get("org_id"):
        return RedirectResponse("/dashboard.php", status_code=302)
    msg = None
    if request.method == "POST":
        form = await request.form()
        project_id = str(form.get("project_id", "")).strip().lower()
        org_name = str(form.get("org_name", "")).strip()
        email = str(form.get("email", "")).strip()
        password = str(form.get("password", ""))
        exists = (
            db.query(Organization)
            .filter(
                (sa_func.lower(Organization.email) == email.lower())
                | (
                    Organization.project_id.isnot(None)
                    & (sa_func.lower(Organization.project_id) == project_id.lower())
                )
            )
            .first()
        )
        if exists:
            msg = "Email or Project ID already exists."
        else:
            api_key = "sk_live_" + __import__("secrets").token_hex(16)
            o = Organization(
                project_id=project_id,
                org_name=org_name,
                email=email,
                password=pwd_context.hash(password),
                api_key=api_key,
            )
            db.add(o)
            db.commit()
            msg = "Registered! Login here."
    return templates.TemplateResponse(
        "register.html",
        {"request": request, "msg": msg},
    )
