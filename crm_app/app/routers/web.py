"""Server-rendered pages (.php URLs for drop-in replacement)."""

from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.database import get_db
from app.i18n import get_lang_strings
from app.models import (
    Appointment,
    Campaign,
    Comment,
    CurlConfig,
    Doctor,
    Lead,
    MessageLog,
    Organization,
    User,
    WaTemplate,
)
from app.routers.settings_post import process_settings_form
from app.services.helpers import send_manual_whatsapp_template

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
router = APIRouter()


def _require_session(request: Request) -> tuple[int, str]:
    oid = request.session.get("org_id")
    if not oid:
        raise PermissionError("login")
    return int(oid), str(request.session.get("org_name", ""))


def _lang_ctx(request: Request, db: Session, org_id: int) -> dict:
    if "language" not in request.session:
        org = db.get(Organization, org_id)
        request.session["language"] = (org.language if org else None) or "en"
    lang = request.session.get("language", "en")
    strings = get_lang_strings(lang)

    def __t(key: str) -> str:
        return strings.get(key, key)

    return {"lang": lang, "lang_strings": strings, "__t": __t}


@router.get("/dashboard.php", response_class=HTMLResponse)
async def dashboard(request: Request, db: Session = Depends(get_db)):
    try:
        org_id, org_name = _require_session(request)
    except PermissionError:
        return RedirectResponse("/login.php", status_code=302)
    ctx = _lang_ctx(request, db, org_id)
    today_appts = db.execute(
        text(
            "SELECT COUNT(*) FROM appointments WHERE DATE(start_time) = CURDATE() AND org_id = :o AND status = 'Scheduled'"
        ),
        {"o": org_id},
    ).scalar()
    upcoming = db.execute(
        text(
            "SELECT COUNT(*) FROM appointments WHERE DATE(start_time) > CURDATE() AND org_id = :o AND status = 'Scheduled'"
        ),
        {"o": org_id},
    ).scalar()
    total_leads = db.execute(
        text("SELECT COUNT(*) FROM leads WHERE org_id = :o"), {"o": org_id}
    ).scalar()
    week = db.execute(
        text(
            "SELECT COUNT(*) FROM appointments WHERE org_id = :o AND YEARWEEK(start_time, 1) = YEARWEEK(CURDATE(), 1) AND status = 'Scheduled'"
        ),
        {"o": org_id},
    ).scalar()
    high_pot = db.execute(
        text(
            """SELECT COUNT(*) FROM leads l JOIN appointments a ON l.id = a.lead_id
               WHERE l.org_id = :o AND a.start_time >= CURDATE()"""
        ),
        {"o": org_id},
    ).scalar()
    leads = db.execute(
        text(
            """
            SELECT l.id, l.name, l.mobile, l.status, l.created_at,
                   (SELECT COUNT(*) FROM appointments WHERE lead_id = l.id) as appt_count
            FROM leads l WHERE l.org_id = :o ORDER BY l.created_at DESC LIMIT 8
            """
        ),
        {"o": org_id},
    ).mappings().all()
    return templates.TemplateResponse(
        "dashboard.html",
        {
            "request": request,
            "current_org_id": org_id,
            "current_org_name": org_name,
            "page": "dashboard.php",
            "today_appts": today_appts or 0,
            "upcoming_appts": upcoming or 0,
            "total_leads": total_leads or 0,
            "bookings_this_week": week or 0,
            "high_potential_leads": high_pot or 0,
            "leads": list(leads),
            **ctx,
        },
    )


@router.api_route("/leads.php", methods=["GET", "POST"], response_class=HTMLResponse)
async def leads_page(request: Request, db: Session = Depends(get_db)):
    try:
        org_id, org_name = _require_session(request)
    except PermissionError:
        return RedirectResponse("/login.php", status_code=302)
    ctx = _lang_ctx(request, db, org_id)
    msg = request.query_params.get("msg", "")

    if request.method == "POST":
        form = await request.form()
        if form.get("add_manual_lead"):
            name = str(form.get("name", "")).strip()
            mobile = str(form.get("mobile", "")).strip()
            camp_name = "Manual"
            c = (
                db.query(Campaign)
                .filter(Campaign.campaign_name == camp_name, Campaign.org_id == org_id)
                .first()
            )
            if c:
                camp_id = c.id
            else:
                c = Campaign(org_id=org_id, campaign_name=camp_name)
                db.add(c)
                db.flush()
                camp_id = c.id
            lead = db.query(Lead).filter(Lead.mobile == mobile, Lead.org_id == org_id).first()
            if lead:
                lead_id = lead.id
                msg = "Lead already exists. Tagged as Manual."
            else:
                lead = Lead(org_id=org_id, name=name, mobile=mobile)
                db.add(lead)
                db.flush()
                lead_id = lead.id
                msg = "Manual lead created successfully."
                from app.services.helpers import send_curl_webhooks

                send_curl_webhooks(
                    db,
                    org_id,
                    "lead_created",
                    {
                        "lead_id": int(lead_id),
                        "lead_name": name,
                        "mobile": mobile,
                        "email": None,
                        "status": "New",
                        "campaign_name": camp_name,
                        "source": "manual",
                        "created_at": __import__("datetime").datetime.now().strftime(
                            "%Y-%m-%d %H:%M:%S"
                        ),
                    },
                )
            db.execute(
                text(
                    "INSERT IGNORE INTO lead_campaigns (org_id, lead_id, campaign_id) VALUES (:o,:l,:c)"
                ),
                {"o": org_id, "l": lead_id, "c": camp_id},
            )
            db.commit()

    search = request.query_params.get("search", "")
    status = request.query_params.get("status", "")
    limit = int(request.query_params.get("limit", 25))
    q = """SELECT l.id, l.name, l.mobile, l.status, l.created_at,
        (SELECT d_s.name FROM appointments a_s JOIN doctors d_s ON a_s.doctor_id = d_s.id
         WHERE a_s.lead_id = l.id AND a_s.org_id = :org_id ORDER BY a_s.created_at DESC LIMIT 1) as doctor_name
        FROM leads l WHERE l.org_id = :org_id"""
    params: dict = {"org_id": org_id}
    if search:
        q += " AND (l.name LIKE :search OR l.mobile LIKE :search)"
        params["search"] = f"%{search}%"
    if status:
        q += " AND l.status = :status"
        params["status"] = status
    q += f" ORDER BY l.created_at DESC LIMIT {max(1, min(limit, 500))}"
    leads = db.execute(text(q), params).mappings().all()

    return templates.TemplateResponse(
        "leads.html",
        {
            "request": request,
            "current_org_id": org_id,
            "current_org_name": org_name,
            "page": "leads.php",
            "leads": list(leads),
            "msg": msg,
            "search": search,
            "status": status,
            "limit": limit,
            **ctx,
        },
    )


@router.get("/calendar.php", response_class=HTMLResponse)
async def calendar_page(request: Request, db: Session = Depends(get_db)):
    try:
        org_id, org_name = _require_session(request)
    except PermissionError:
        return RedirectResponse("/login.php", status_code=302)
    ctx = _lang_ctx(request, db, org_id)
    stats = db.execute(
        text(
            """
            SELECT COUNT(*) as total_scheduled,
                COUNT(CASE WHEN DATE(start_time) = CURDATE() THEN 1 END) as today_count,
                COUNT(CASE WHEN DATE(start_time) > CURDATE() THEN 1 END) as upcoming_count,
                COUNT(CASE WHEN status = 'Completed' THEN 1 END) as completed_count,
                COUNT(CASE WHEN status = 'Cancelled' THEN 1 END) as cancelled_count
            FROM appointments WHERE org_id = :o AND status IN ('Scheduled', 'Completed', 'Cancelled')
            """
        ),
        {"o": org_id},
    ).mappings().first()
    doctors = (
        db.query(Doctor).filter(Doctor.org_id == org_id).order_by(Doctor.name).all()
    )
    return templates.TemplateResponse(
        "calendar.html",
        {
            "request": request,
            "current_org_id": org_id,
            "current_org_name": org_name,
            "page": "calendar.php",
            "stats": dict(stats) if stats else {},
            "doctors": doctors,
            **ctx,
        },
    )


@router.get("/analytics.php", response_class=HTMLResponse)
async def analytics_page(request: Request, db: Session = Depends(get_db)):
    try:
        org_id, org_name = _require_session(request)
    except PermissionError:
        return RedirectResponse("/login.php", status_code=302)
    ctx = _lang_ctx(request, db, org_id)
    rows = db.execute(
        text(
            """
            SELECT c.id as campaign_id, c.campaign_name,
                   COUNT(DISTINCT lc.lead_id) as leads,
                   COUNT(DISTINCT a.id) as appts,
                   COUNT(DISTINCT CASE WHEN a.status = 'Completed' THEN a.id END) as completed
            FROM campaigns c
            LEFT JOIN lead_campaigns lc ON c.id = lc.campaign_id
            LEFT JOIN appointments a ON lc.lead_id = a.lead_id AND a.org_id = c.org_id
            WHERE c.org_id = :o GROUP BY c.id ORDER BY leads DESC
            """
        ),
        {"o": org_id},
    ).mappings().all()
    analytics = list(rows)
    total_l = sum(int(r["leads"] or 0) for r in analytics)
    total_a = sum(int(r["appts"] or 0) for r in analytics)
    conv = round((total_a / total_l) * 100, 2) if total_l else 0
    import json as _json

    chart_campaigns = _json.dumps([r["campaign_name"] for r in analytics])
    chart_leads = _json.dumps([int(r["leads"] or 0) for r in analytics])
    chart_appts = _json.dumps([int(r["appts"] or 0) for r in analytics])
    return templates.TemplateResponse(
        "analytics.html",
        {
            "request": request,
            "current_org_id": org_id,
            "current_org_name": org_name,
            "page": "analytics.php",
            "analytics": analytics,
            "conversion_rate": conv,
            "chart_campaigns": chart_campaigns,
            "chart_leads": chart_leads,
            "chart_appts": chart_appts,
            **ctx,
        },
    )


@router.api_route("/settings.php", methods=["GET", "POST"], response_class=HTMLResponse)
async def settings_page(request: Request, db: Session = Depends(get_db)):
    try:
        org_id, org_name = _require_session(request)
    except PermissionError:
        return RedirectResponse("/login.php", status_code=302)
    ctx = _lang_ctx(request, db, org_id)
    msg = request.query_params.get("msg", "")

    if request.method == "POST":
        form = await request.form()
        logo = form.get("org_logo")
        from starlette.datastructures import UploadFile

        if isinstance(logo, UploadFile) and logo.filename:
            ext = Path(logo.filename).suffix.lower().lstrip(".")
            if ext in ("jpg", "jpeg", "png", "webp", "gif"):
                upload_dir = Path(__file__).resolve().parent.parent.parent / "uploads"
                upload_dir.mkdir(parents=True, exist_ok=True)
                fname = f"logo_{org_id}_{__import__('time').time()}.{ext}"
                dest = upload_dir / fname
                dest.write_bytes(await logo.read())
                db.query(Organization).filter(Organization.id == org_id).update({"org_logo": fname})
                db.commit()
                msg = "Logo uploaded successfully!"
            else:
                msg = "Invalid file type."
        else:
            fd = {k: v for k, v in form.multi_items()}
            msg = process_settings_form(
                fd,
                db,
                org_id,
                request.session.get("user_type"),
            )
        return RedirectResponse(
            f"/settings.php?msg={__import__('urllib.parse').parse.quote(msg)}", status_code=302
        )

    org_data = db.get(Organization, org_id)
    org_users = (
        db.query(User)
        .filter(User.org_id == org_id)
        .all()
    )
    for u in org_users:
        u.doctor_name = None
        if u.doctor_id:
            d = db.get(Doctor, u.doctor_id)
            u.doctor_name = d.name if d else None
    cached_templates = db.query(WaTemplate).filter(WaTemplate.org_id == org_id).all()
    doctors = db.query(Doctor).filter(Doctor.org_id == org_id).order_by(Doctor.name).all()
    if not doctors:
        db.add(Doctor(org_id=org_id, name="Generic Doctor", specialization="General Practice"))
        db.commit()
        doctors = db.query(Doctor).filter(Doctor.org_id == org_id).order_by(Doctor.name).all()
    all_slots = db.execute(
        text(
            """
            SELECT s.*, d.name as doctor_name FROM agent_timeslots s
            LEFT JOIN doctors d ON s.doctor_id = d.id WHERE s.org_id = :o
            ORDER BY d.name,
            FIELD(s.day_of_week, 'Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday'),
            s.start_time
            """
        ),
        {"o": org_id},
    ).mappings().all()
    curl_rows = db.query(CurlConfig).filter(CurlConfig.org_id == org_id).all()
    events_to_map = {
        "cancel": "Cancel Event",
        "reschedule": "Reschedule Event",
        "reminder": "Appointment Reminder",
        "book": "Book",
    }
    return templates.TemplateResponse(
        "settings.html",
        {
            "request": request,
            "current_org_id": org_id,
            "current_org_name": org_name,
            "page": "settings.php",
            "msg": msg,
            "org_data": org_data,
            "org_users": org_users,
            "cached_templates": cached_templates,
            "doctors": doctors,
            "all_slots": list(all_slots),
            "curl_rows": curl_rows,
            "events_to_map": events_to_map,
            "user_type": request.session.get("user_type"),
            **ctx,
        },
    )


@router.api_route("/profile.php", methods=["GET", "POST"], response_class=HTMLResponse)
async def profile_page(request: Request, db: Session = Depends(get_db)):
    try:
        org_id, org_name = _require_session(request)
    except PermissionError:
        return RedirectResponse("/login.php", status_code=302)
    ctx = _lang_ctx(request, db, org_id)
    lead_id = request.query_params.get("id")
    if not lead_id:
        return HTMLResponse("Lead ID is required.", status_code=400)
    lead_id = int(lead_id)
    lead = db.query(Lead).filter(Lead.id == lead_id, Lead.org_id == org_id).first()
    if not lead:
        return HTMLResponse("Lead not found or unauthorized.", status_code=404)

    if request.method == "POST":
        form = await request.form()
        if form.get("update_status"):
            lead.status = str(form.get("status", ""))
            db.commit()
            return RedirectResponse(f"/profile.php?id={lead_id}&msg=Status+Updated", status_code=302)
        if form.get("add_comment") and str(form.get("comment_text", "")).strip():
            db.add(
                Comment(
                    org_id=org_id,
                    lead_id=lead_id,
                    comment_text=str(form.get("comment_text", "")).strip(),
                )
            )
            db.commit()
            return RedirectResponse(f"/profile.php?id={lead_id}&msg=Note+Saved", status_code=302)
        if form.get("update_appt_comment"):
            aid = int(form.get("appt_id", 0))
            db.query(Appointment).filter(
                Appointment.id == aid, Appointment.org_id == org_id
            ).update({"comment": str(form.get("appt_comment", "")).strip()})
            db.commit()
            return RedirectResponse(
                f"/profile.php?id={lead_id}&msg=Meeting+Comment+Updated", status_code=302
            )
        if form.get("save_prescription"):
            aid = int(form.get("appt_id", 0))
            db.query(Appointment).filter(
                Appointment.id == aid,
                Appointment.org_id == org_id,
                Appointment.lead_id == lead_id,
            ).update({"prescription_details": str(form.get("prescription_details", "")).strip()})
            db.commit()
            return RedirectResponse(f"/profile.php?id={lead_id}&msg=Prescription+saved", status_code=302)
        if form.get("delete_lead"):
            db.query(Lead).filter(Lead.id == lead_id, Lead.org_id == org_id).delete()
            db.commit()
            return RedirectResponse("/leads.php?msg=Lead+permanently+deleted.", status_code=302)
        if form.get("send_template"):
            tid = str(form.get("template_id", ""))
            tpl = db.query(WaTemplate).filter(WaTemplate.template_id == tid, WaTemplate.org_id == org_id).first()
            org = db.get(Organization, org_id)
            if not tpl or not org:
                return RedirectResponse(
                    f"/profile.php?id={lead_id}&msg=Template+not+found", status_code=302
                )
            ok, err = send_manual_whatsapp_template(
                db,
                org,
                lead.mobile,
                lead_id,
                tid,
                tpl.name,
                tpl.body or "",
                dict(form),
            )
            if ok:
                return RedirectResponse(
                    f"/profile.php?id={lead_id}&msg=WhatsApp+Message+Sent", status_code=302
                )
            return RedirectResponse(
                f"/profile.php?id={lead_id}&msg={__import__('urllib.parse').parse.quote(err)}",
                status_code=302,
            )

    msg = request.query_params.get("msg", "")
    lead_campaigns = db.execute(
        text(
            """
            SELECT c.campaign_name, lc.created_at AS mapped_at
            FROM lead_campaigns lc JOIN campaigns c ON lc.campaign_id = c.id AND c.org_id = lc.org_id
            WHERE lc.lead_id = :lid AND lc.org_id = :o ORDER BY lc.created_at DESC
            """
        ),
        {"lid": lead_id, "o": org_id},
    ).mappings().all()
    appointments = db.execute(
        text(
            """
            SELECT a.*, d.name as doctor_name FROM appointments a
            LEFT JOIN doctors d ON a.doctor_id = d.id
            WHERE a.lead_id = :lid AND a.org_id = :o ORDER BY a.start_time DESC
            """
        ),
        {"lid": lead_id, "o": org_id},
    ).mappings().all()
    comments = (
        db.query(Comment)
        .filter(Comment.lead_id == lead_id, Comment.org_id == org_id)
        .order_by(Comment.created_at.desc())
        .all()
    )
    message_logs = (
        db.query(MessageLog)
        .filter(MessageLog.lead_id == lead_id, MessageLog.org_id == org_id)
        .order_by(MessageLog.created_at.desc())
        .all()
    )
    cached_templates = db.query(WaTemplate).filter(WaTemplate.org_id == org_id).all()
    return templates.TemplateResponse(
        "profile.html",
        {
            "request": request,
            "current_org_id": org_id,
            "current_org_name": org_name,
            "page": "profile.php",
            "lead": lead,
            "lead_id": lead_id,
            "msg": msg,
            "lead_campaigns": list(lead_campaigns),
            "appointments": list(appointments),
            "comments": comments,
            "message_logs": message_logs,
            "cached_templates": cached_templates,
            **ctx,
        },
    )