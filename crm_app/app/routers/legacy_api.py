"""JSON API parity with legacy api.php (POST JSON or merged GET/POST)."""

from __future__ import annotations

import json
import secrets
from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from passlib.context import CryptContext
from sqlalchemy import func as sa_func, text
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import AgentTimeslot, Appointment, Campaign, Lead, Organization
from app.services.helpers import send_curl_webhooks, send_gupshup_template
from app.util_time import format_appt_display, slot_time_str

router = APIRouter()
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def _fmt_ampm(dt: datetime) -> str:
    h = dt.hour % 12 or 12
    ap = "AM" if dt.hour < 12 else "PM"
    return f"{h}:{dt.minute:02d} {ap}"


async def _parse_input(request: Request) -> dict[str, Any]:
    data: dict[str, Any] = {}
    if request.method == "POST":
        body = await request.body()
        if body:
            try:
                data = json.loads(body.decode("utf-8"))
            except json.JSONDecodeError:
                data = {}
    q = dict(request.query_params)
    merged = {**q, **data}
    for k, v in list(merged.items()):
        if isinstance(v, str):
            merged[k] = v.strip()
    return merged


@router.api_route("/api.php", methods=["GET", "POST", "OPTIONS"])
async def api_php(request: Request, db: Session = Depends(get_db)):
    if request.method == "OPTIONS":
        return Response(status_code=200)

    input_data = await _parse_input(request)

    if request.method == "GET" and not input_data:
        return JSONResponse(
            {
                "status": "success",
                "message": "API is working",
                "received_method": request.method,
                "hint": "To record data, you must use POST with a JSON body.",
                "version": "2.3.1-python",
                "methods": [
                    "create_lead",
                    "book_appointment",
                    "check_slots",
                    "check_specific_slot",
                    "register_project",
                    "send_message",
                    "get_doctors",
                    "get_doctor_bookings",
                ],
            }
        )

    if request.method == "POST" and not input_data:
        return JSONResponse(
            status_code=400,
            content={
                "status": "error",
                "message": "Invalid JSON payload or empty POST request",
            },
        )

    action = (input_data.get("action") or "").strip()

    try:
        return await _dispatch_action(action, input_data, request, db)
    except Exception as e:
        return JSONResponse(
            status_code=500,
            content={
                "status": "error",
                "message": "An error occurred",
                "debug": str(e),
            },
        )


async def _dispatch_action(
    action: str, inp: dict[str, Any], request: Request, db: Session
) -> JSONResponse:
    if action == "register_project":
        return _register_project(inp, db)

    if not inp.get("project_id"):
        return JSONResponse(
            status_code=400, content={"status": "error", "message": "Missing project_id"}
        )

    org = (
        db.query(Organization)
        .filter(Organization.api_key == (inp.get("api_key") or ""))
        .first()
    )
    pid_in = str(inp.get("project_id", "")).strip().lower()
    pid_db = (org.project_id or org.org_name or "").strip().lower() if org else ""
    if not org or pid_in != pid_db:
        return JSONResponse(
            status_code=401,
            content={
                "status": "error",
                "message": "Invalid API Key or Project ID mismatch",
            },
        )

    org_id = org.id

    if action == "create_lead":
        return _create_lead(inp, db, org_id, org)
    if action == "get_doctors":
        rows = db.execute(
            text(
                "SELECT id, name, specialization FROM doctors WHERE org_id = :o AND is_active = 1 ORDER BY name ASC"
            ),
            {"o": org_id},
        ).mappings().all()
        return JSONResponse({"status": "success", "doctors": list(rows)})
    if action == "get_doctor_bookings":
        return _get_doctor_bookings(inp, db, org_id)
    if action == "book_appointment":
        return _book_appointment(inp, db, org)
    if action == "check_slots":
        return _check_slots(inp, db, org)
    if action == "check_specific_slot":
        return _check_specific_slot(inp, db, org)
    if action == "send_message":
        return _send_message(inp, db, org_id)

    return JSONResponse(
        status_code=400,
        content={
            "status": "error",
            "message": "Invalid or missing action",
            "valid_actions": [
                "create_lead",
                "book_appointment",
                "check_slots",
                "check_specific_slot",
                "register_project",
                "send_message",
                "get_doctors",
                "get_doctor_bookings",
            ],
        },
    )


def _register_project(inp: dict[str, Any], db: Session) -> JSONResponse:
    project_id = str(inp.get("project_id", "")).strip()
    email = str(inp.get("email", "")).strip()
    password = str(inp.get("password", "")).strip()
    if not project_id or not email or not password:
        return JSONResponse(
            status_code=400,
            content={
                "status": "error",
                "message": "project_id, email, and password are required",
            },
        )
    exists = (
        db.query(Organization)
        .filter(
            (
                Organization.project_id.isnot(None)
                & (sa_func.lower(Organization.project_id) == project_id.lower())
            )
            | (sa_func.lower(Organization.email) == email.lower())
        )
        .first()
    )
    if exists:
        return JSONResponse(
            status_code=409,
            content={"status": "error", "message": "Project ID or Email already exists."},
        )
    api_key = "sk_live_" + secrets.token_hex(16)
    hashed = pwd_context.hash(password)
    org_name_input = str(inp.get("org_name", project_id)).strip()
    o = Organization(
        project_id=project_id,
        org_name=org_name_input,
        email=email,
        password=hashed,
        api_key=api_key,
    )
    db.add(o)
    db.commit()
    return JSONResponse(
        status_code=201,
        content={
            "status": "success",
            "message": "Project registered successfully",
            "project_id": project_id,
            "org_name": org_name_input,
            "api_key": api_key,
        },
    )


def _create_lead(inp: dict[str, Any], db: Session, org_id: int, org: Organization) -> JSONResponse:
    mobile = str(inp.get("mobile", "")).strip()
    name = str(inp.get("name", "")).strip()
    email = str(inp.get("email", "")).strip()
    camp = str(inp.get("campaign_name", "Organic")).strip()
    cpf = str(inp.get("cpf_number", "")).strip()
    doctor_type = str(inp.get("doctor_type", "")).strip()
    patient_type = str(inp.get("patient_type", "")).strip()
    branch = str(inp.get("branch", "")).strip()
    patient_name = str(inp.get("patient_name", "")).strip()
    visit_reason = str(inp.get("visit_reason", "")).strip()

    if not mobile or not name:
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": "Mobile and name are required"},
        )

    c = (
        db.query(Campaign)
        .filter(Campaign.campaign_name == camp, Campaign.org_id == org_id)
        .first()
    )
    if c:
        camp_id = c.id
    else:
        c = Campaign(org_id=org_id, campaign_name=camp)
        db.add(c)
        db.flush()
        camp_id = c.id

    lead = db.query(Lead).filter(Lead.mobile == mobile, Lead.org_id == org_id).first()
    is_new = False
    if lead:
        lead_id = lead.id
        msg = "Existing lead found and mapped to new campaign"
    else:
        lead = Lead(
            org_id=org_id,
            name=name,
            mobile=mobile,
            email=email or None,
            cpf_number=cpf or None,
            doctor_type=doctor_type or None,
            patient_type=patient_type or None,
            branch=branch or None,
            patient_name=patient_name or None,
            visit_reason=visit_reason or None,
        )
        db.add(lead)
        db.flush()
        lead_id = lead.id
        msg = "New lead created successfully"
        is_new = True
        send_curl_webhooks(
            db,
            org_id,
            "lead_created",
            {
                "lead_id": int(lead_id),
                "lead_name": name,
                "mobile": mobile,
                "email": email,
                "status": "New",
                "campaign_name": camp,
                "source": "api",
                "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            },
        )

    db.execute(
        text(
            "INSERT IGNORE INTO lead_campaigns (org_id, lead_id, campaign_id) VALUES (:o,:l,:c)"
        ),
        {"o": org_id, "l": lead_id, "c": camp_id},
    )
    db.commit()

    return JSONResponse(
        {
            "status": "success",
            "message": msg,
            "lead_id": int(lead_id),
            "is_new": is_new,
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
    )


def _get_doctor_bookings(inp: dict[str, Any], db: Session, org_id: int) -> JSONResponse:
    doctor_name = str(inp.get("doctor_name", "")).strip()
    date_filter = str(inp.get("date", "")).strip()
    if not doctor_name:
        return JSONResponse(
            status_code=400, content={"status": "error", "message": "doctor_name is required"}
        )
    dr = db.execute(
        text("SELECT id FROM doctors WHERE name = :n AND org_id = :o LIMIT 1"),
        {"n": doctor_name, "o": org_id},
    ).mappings().first()
    if not dr:
        return JSONResponse(
            status_code=404, content={"status": "error", "message": "Doctor not found"}
        )
    q = """SELECT a.id, a.start_time, a.end_time, a.status, l.name as patient_name, l.mobile as patient_mobile
           FROM appointments a JOIN leads l ON a.lead_id = l.id
           WHERE a.doctor_id = :did AND a.org_id = :o"""
    params: dict[str, Any] = {"did": dr["id"], "o": org_id}
    if date_filter:
        q += " AND DATE(a.start_time) = :d"
        params["d"] = date_filter
    q += " ORDER BY a.start_time ASC"
    rows = db.execute(text(q), params).mappings().all()
    return JSONResponse(
        {"status": "success", "doctor": doctor_name, "bookings": [dict(r) for r in rows]}
    )


def _resolve_doctor_id(db: Session, org_id: int, inp: dict[str, Any]) -> int | None:
    doctor_id = int(inp["doctor_id"]) if inp.get("doctor_id") else None
    doctor_name_input = str(inp.get("doctor_name", "")).strip()
    if not doctor_id and doctor_name_input:
        r = db.execute(
            text("SELECT id FROM doctors WHERE name = :n AND org_id = :o LIMIT 1"),
            {"n": doctor_name_input, "o": org_id},
        ).mappings().first()
        doctor_id = r["id"] if r else None
    if not doctor_id:
        r = db.execute(
            text(
                """SELECT id FROM doctors WHERE org_id = :o
                   ORDER BY (name = 'Generic Doctor') DESC, id ASC LIMIT 1"""
            ),
            {"o": org_id},
        ).mappings().first()
        doctor_id = r["id"] if r else None
    return doctor_id


def _book_appointment(inp: dict[str, Any], db: Session, org: Organization) -> JSONResponse:
    org_id = org.id
    mobile = str(inp.get("mobile", "")).strip()
    start = str(inp.get("start_time", "")).strip()
    end = str(inp.get("end_time", "")).strip()
    campaign_name = str(inp.get("campaign_name", "Public Booking")).strip()
    if not mobile or not start or not end:
        return JSONResponse(
            status_code=400,
            content={
                "status": "error",
                "message": "Mobile, start_time, and end_time are required",
            },
        )
    try:
        datetime.strptime(start[:19], "%Y-%m-%d %H:%M:%S")
        datetime.strptime(end[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        try:
            datetime.fromisoformat(start.replace("Z", "+00:00"))
            datetime.fromisoformat(end.replace("Z", "+00:00"))
        except ValueError:
            return JSONResponse(
                status_code=400,
                content={
                    "status": "error",
                    "message": "Invalid datetime format. Use: Y-m-d H:i:s",
                },
            )

    c = (
        db.query(Campaign)
        .filter(Campaign.campaign_name == campaign_name, Campaign.org_id == org_id)
        .first()
    )
    if c:
        camp_id = c.id
    else:
        c = Campaign(org_id=org_id, campaign_name=campaign_name)
        db.add(c)
        db.flush()
        camp_id = c.id

    doctor_id = _resolve_doctor_id(db, org_id, inp)

    lead = db.query(Lead).filter(Lead.mobile == mobile, Lead.org_id == org_id).first()
    if not lead:
        patient_name = str(inp.get("patient_name", "Online Patient")).strip()
        lead = Lead(org_id=org_id, name=patient_name, mobile=mobile, status="New")
        db.add(lead)
        db.flush()
    lead_id = lead.id

    db.execute(
        text(
            "INSERT IGNORE INTO lead_campaigns (org_id, lead_id, campaign_id) VALUES (:o,:l,:c)"
        ),
        {"o": org_id, "l": lead_id, "c": camp_id},
    )

    day = datetime.strptime(start[:19], "%Y-%m-%d %H:%M:%S").strftime("%A")
    time_part = datetime.strptime(start[:19], "%Y-%m-%d %H:%M:%S").strftime("%H:%M:%S")
    rule = db.execute(
        text(
            """SELECT capacity FROM agent_timeslots
               WHERE day_of_week = :d AND org_id = :o AND start_time <= :t AND end_time >= :t2 LIMIT 1"""
        ),
        {"d": day, "o": org_id, "t": time_part, "t2": time_part},
    ).mappings().first()
    if not rule:
        return JSONResponse(
            status_code=409, content={"status": "error", "message": "Outside working hours"}
        )

    sql_cap = "SELECT COUNT(*) as c FROM appointments WHERE status = 'Scheduled' AND org_id = :o AND start_time = :st"
    params_cap: dict[str, Any] = {"o": org_id, "st": start}
    if doctor_id:
        sql_cap += " AND doctor_id = :did"
        params_cap["did"] = doctor_id
    else:
        sql_cap += " AND doctor_id IS NULL"
    cnt = db.execute(text(sql_cap), params_cap).mappings().first()
    count = int(cnt["c"] if cnt else 0)
    if count >= int(rule["capacity"]):
        return JSONResponse(
            status_code=409,
            content={"status": "error", "message": "Time slot fully booked for this doctor"},
        )

    if (org.event_type or "google_meet") == "in_person":
        link = org.event_address or "In-Person Appointment"
    else:
        import hashlib

        link = "https://meet.google.com/" + hashlib.md5(str(datetime.now().timestamp()).encode()).hexdigest()[:16]

    appt = Appointment(
        org_id=org_id,
        lead_id=lead_id,
        start_time=datetime.strptime(start[:19], "%Y-%m-%d %H:%M:%S"),
        end_time=datetime.strptime(end[:19], "%Y-%m-%d %H:%M:%S"),
        meet_link=link,
        status="Scheduled",
        doctor_id=doctor_id,
    )
    db.add(appt)
    db.flush()
    appt_id = appt.id
    lead.status = "Appointment Booked"
    db.commit()

    st_dt = datetime.strptime(start[:19], "%Y-%m-%d %H:%M:%S")
    human_time = format_appt_display(st_dt)
    try:
        send_gupshup_template(
            db,
            org_id,
            "book",
            mobile,
            {
                "lead_name": lead.name or "",
                "start_time": human_time,
                "meet_link": link,
            },
            lead_id,
        )
    except Exception:
        pass

    send_curl_webhooks(
        db,
        org_id,
        "appointment_booked",
        {
            "appointment_id": int(appt_id),
            "lead_id": int(lead_id),
            "lead_name": lead.name or "",
            "mobile": mobile,
            "campaign_name": campaign_name,
            "start_time": start,
            "end_time": end,
            "meet_link": link,
            "status": "Scheduled",
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        },
    )

    return JSONResponse(
        status_code=201,
        content={
            "status": "success",
            "message": "Appointment booked successfully",
            "appointment_id": int(appt_id),
            "meet_link": link,
            "lead_id": int(lead_id),
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        },
    )


def _check_slots(inp: dict[str, Any], db: Session, org: Organization) -> JSONResponse:
    org_id = org.id
    date_s = str(inp.get("date", datetime.now().strftime("%Y-%m-%d"))).strip()
    try:
        datetime.strptime(date_s, "%Y-%m-%d")
    except ValueError:
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": "Invalid date format. Use Y-m-d"},
        )

    day = datetime.strptime(date_s, "%Y-%m-%d").strftime("%A")
    timezone = org.timezone or "Asia/Kolkata"
    doctor_id = _resolve_doctor_id(db, org_id, inp)
    org_slot_duration = int(org.slot_duration_minutes or 30)
    if org_slot_duration < 5:
        org_slot_duration = 30

    q = db.query(AgentTimeslot).filter(
        AgentTimeslot.day_of_week == day, AgentTimeslot.org_id == org_id
    )
    if doctor_id:
        q = q.filter(AgentTimeslot.doctor_id == doctor_id)
    else:
        q = q.filter(AgentTimeslot.doctor_id.is_(None))
    timeslots = q.order_by(AgentTimeslot.start_time).all()

    unique_slots: dict[str, dict[str, Any]] = {}
    doc_id_input = int(inp["doctor_id"]) if inp.get("doctor_id") else None

    for ts in timeslots:
        current_slot_duration = int(ts.slot_duration or org_slot_duration)
        if current_slot_duration < 5:
            current_slot_duration = org_slot_duration

        st_s = slot_time_str(ts.start_time)
        en_s = slot_time_str(ts.end_time)
        start_ts = datetime.strptime(f"{date_s} {st_s}", "%Y-%m-%d %H:%M:%S")
        end_ts = datetime.strptime(f"{date_s} {en_s}", "%Y-%m-%d %H:%M:%S")
        cur = start_ts
        while cur + timedelta(minutes=current_slot_duration) <= end_ts:
            slot_start_time = cur.strftime("%H:%M:%S")
            slot_end_time = (cur + timedelta(minutes=current_slot_duration)).strftime("%H:%M:%S")
            slot_key = f"{slot_start_time}-{slot_end_time}"
            check_time = f"{date_s} {slot_start_time}"
            if slot_key in unique_slots:
                unique_slots[slot_key]["capacity"] += int(ts.capacity or 1)
                unique_slots[slot_key]["available"] = max(
                    0,
                    unique_slots[slot_key]["capacity"] - unique_slots[slot_key]["booked"],
                )
            else:
                sql_app = "SELECT COUNT(*) as n FROM appointments WHERE org_id = :o AND start_time = :st AND status = 'Scheduled'"
                pa: dict[str, Any] = {"o": org_id, "st": check_time}
                if doc_id_input:
                    sql_app += " AND doctor_id = :d"
                    pa["d"] = doc_id_input
                booked = int(db.execute(text(sql_app), pa).scalar() or 0)
                cap = int(ts.capacity or 1)
                end_cur = cur + timedelta(minutes=current_slot_duration)
                unique_slots[slot_key] = {
                    "time": f"{_fmt_ampm(cur)} - {_fmt_ampm(end_cur)}",
                    "start_time": slot_start_time,
                    "end_time": slot_end_time,
                    "capacity": cap,
                    "booked": booked,
                    "available": max(0, cap - booked),
                }
            cur += timedelta(minutes=current_slot_duration)

    slots_raw = list(unique_slots.values())
    return JSONResponse(
        {"status": "success", "timezone": timezone, "date": date_s, "slots": slots_raw}
    )


def _check_specific_slot(inp: dict[str, Any], db: Session, org: Organization) -> JSONResponse:
    org_id = org.id
    dt_s = str(inp.get("datetime", "")).strip()
    try:
        dt = datetime.strptime(dt_s[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": "Invalid datetime format. Use Y-m-d H:i:s"},
        )
    day = dt.strftime("%A")
    time_part = dt.strftime("%H:%M:%S")
    doctor_id = _resolve_doctor_id(db, org_id, inp)

    sql_ts = """SELECT capacity, start_time, end_time FROM agent_timeslots
        WHERE day_of_week = :d AND org_id = :o AND start_time <= :t AND end_time >= :t2"""
    p: dict[str, Any] = {"d": day, "o": org_id, "t": time_part, "t2": time_part}
    if doctor_id:
        sql_ts += " AND doctor_id = :did"
        p["did"] = doctor_id
    else:
        sql_ts += " AND doctor_id IS NULL"
    sql_ts += " LIMIT 1"
    rule = db.execute(text(sql_ts), p).mappings().first()
    if not rule:
        return JSONResponse(
            {
                "status": "success",
                "datetime": dt_s,
                "is_available": False,
                "reason": "Outside configured working hours",
            }
        )

    sql_app = "SELECT COUNT(*) FROM appointments WHERE org_id = :o AND start_time = :st AND status = 'Scheduled'"
    pa: dict[str, Any] = {"o": org_id, "st": dt_s}
    if doctor_id:
        sql_app += " AND doctor_id = :d"
        pa["d"] = doctor_id
    else:
        sql_app += " AND doctor_id IS NULL"
    booked = int(db.execute(text(sql_app), pa).scalar() or 0)
    capacity = int(rule["capacity"])
    is_available = booked < capacity
    return JSONResponse(
        {
            "status": "success",
            "datetime": dt_s,
            "is_available": is_available,
            "total_capacity": capacity,
            "currently_booked": booked,
            "remaining_slots": max(0, capacity - booked),
            "working_hours": f"{rule['start_time']} - {rule['end_time']}",
        }
    )


def _send_message(inp: dict[str, Any], db: Session, org_id: int) -> JSONResponse:
    mobile = str(inp.get("mobile", "")).strip()
    template_trigger = str(inp.get("template_trigger", "")).strip()
    lead_id = int(inp["lead_id"]) if inp.get("lead_id") else None
    variables = inp.get("variables") or {}
    if isinstance(variables, str):
        try:
            variables = json.loads(variables)
        except json.JSONDecodeError:
            variables = {}
    if not mobile or not template_trigger:
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": "mobile and template_trigger are required"},
        )
    chk = db.execute(
        text("SELECT id FROM wa_event_mappings WHERE org_id = :o AND event_type = :e LIMIT 1"),
        {"o": org_id, "e": template_trigger},
    ).first()
    if not chk:
        return JSONResponse(
            status_code=404,
            content={
                "status": "error",
                "message": f"No template mapping found for trigger: '{template_trigger}'",
            },
        )
    res = send_gupshup_template(db, org_id, template_trigger, mobile, variables, lead_id)
    if res and isinstance(res, dict) and "response" in res:
        return JSONResponse(
            {
                "status": "success",
                "message": "Message request sent to Gupshup",
                "fired_url": res.get("url", ""),
                "gupshup_response": res["response"],
            }
        )
    return JSONResponse(
        status_code=500,
        content={
            "status": "error",
            "message": "Failed to fire message. Check credentials and mapping.",
        },
    )
