"""Parity with calendar_actions.php (session + JSON)."""

from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Appointment, Lead
from app.services.helpers import generate_meet_link, send_gupshup_template
from app.util_time import format_appt_display, slot_time_str

router = APIRouter()


@router.api_route("/calendar_actions.php", methods=["GET", "POST"])
async def calendar_actions(
    request: Request,
    db: Session = Depends(get_db),
):
    if not request.session.get("org_id"):
        return JSONResponse(
            status_code=403, content={"status": "error", "message": "Unauthorized"}
        )
    org_id = int(request.session["org_id"])

    if request.method == "GET":
        action = request.query_params.get("action", "")
        if action == "fetch":
            return _fetch_events(request, db, org_id)
        return JSONResponse({"status": "error", "message": "Invalid action"})

    form = await request.form()
    action = str(form.get("action", ""))
    if action == "create":
        return _create_appt(form, db, org_id)
    if action in ("update", "cancel"):
        return _update_or_cancel(action, form, db, org_id)
    return JSONResponse({"status": "error", "message": "Invalid action"})


def _iso_dt(v) -> str:
    if hasattr(v, "isoformat"):
        return v.isoformat(sep=" ")[:19]
    return str(v)[:19]


def _fetch_events(request: Request, db: Session, org_id: int) -> JSONResponse:
    doctor_id = (
        int(request.query_params["doctor_id"])
        if request.query_params.get("doctor_id")
        else None
    )
    start_date = request.query_params.get("start", date.today().isoformat())
    end_date = request.query_params.get(
        "end", (date.today() + timedelta(days=7)).isoformat()
    )
    start_d = start_date.split("T")[0]
    end_d = end_date.split("T")[0]

    sql_appts = """
        SELECT a.id, a.start_time as start, a.end_time as end, l.name as title, l.id as lead_id,
               l.mobile, l.patient_name, d.name as doctor_name, a.status
        FROM appointments a
        JOIN leads l ON a.lead_id = l.id
        LEFT JOIN doctors d ON a.doctor_id = d.id
        WHERE a.status IN ('Scheduled', 'Completed') AND a.org_id = :o
    """
    pa: dict = {"o": org_id}
    if doctor_id:
        sql_appts += " AND a.doctor_id = :d"
        pa["d"] = doctor_id
    appointments = db.execute(text(sql_appts), pa).mappings().all()

    events = []
    for app in appointments:
        events.append(
            {
                "id": f"appt_{app['id']}",
                "start": _iso_dt(app["start"]),
                "end": _iso_dt(app["end"]),
                "title": "📌 "
                + (app["title"] or "")
                + (f" (Dr. {app['doctor_name']})" if app.get("doctor_name") else ""),
                "color": "#3B82F6",
                "extendedProps": {
                    "type": "appointment",
                    "db_id": app["id"],
                    "lead_id": app["lead_id"],
                    "mobile": app["mobile"],
                    "patient_name": app.get("patient_name"),
                    "doctor_name": app.get("doctor_name"),
                },
            }
        )

    sql_slots = "SELECT * FROM agent_timeslots WHERE org_id = :o"
    p2: dict = {"o": org_id}
    if doctor_id:
        sql_slots += " AND doctor_id = :d"
        p2["d"] = doctor_id
    timeslots = db.execute(text(sql_slots), p2).mappings().all()

    cur = date.fromisoformat(start_d)
    end_dt = date.fromisoformat(end_d)
    while cur < end_dt:
        day_name = cur.strftime("%A")
        date_str = cur.isoformat()
        for ts in timeslots:
            if ts["day_of_week"] != day_name:
                continue
            st_part = slot_time_str(ts["start_time"])
            en_part = slot_time_str(ts["end_time"])
            ts_start = f"{date_str} {st_part}"
            ts_end = f"{date_str} {en_part}"
            stmt_count = text(
                """SELECT COUNT(*) FROM appointments WHERE org_id = :o AND status = 'Scheduled'
                   AND start_time = :st AND (doctor_id = :did OR (doctor_id IS NULL AND :did2 IS NULL))"""
            )
            booked = int(
                db.execute(
                    stmt_count,
                    {
                        "o": org_id,
                        "st": ts_start,
                        "did": ts["doctor_id"],
                        "did2": ts["doctor_id"],
                    },
                ).scalar()
                or 0
            )
            remaining = int(ts["capacity"] or 1) - booked
            if remaining > 0:
                events.append(
                    {
                        "id": f"slot_{ts['id']}_{date_str}",
                        "start": ts_start,
                        "end": ts_end,
                        "title": f"🟢 Open Slot ({remaining} left)",
                        "color": "#10B981",
                        "display": "block",
                        "extendedProps": {"type": "slot_available"},
                    }
                )
            else:
                events.append(
                    {
                        "id": f"slot_full_{ts['id']}_{date_str}",
                        "start": ts_start,
                        "end": ts_end,
                        "title": "🔴 Slot Full",
                        "color": "#EF4444",
                        "display": "block",
                        "extendedProps": {"type": "slot_full"},
                    }
                )
        cur += timedelta(days=1)

    return JSONResponse(events)


def _create_appt(form, db: Session, org_id: int) -> JSONResponse:
    name = str(form.get("name", "")).strip()
    mobile = str(form.get("mobile", "")).strip()
    start = str(form.get("start", "")).strip()
    end = str(form.get("end", "")).strip()
    doctor_id = int(form["doctor_id"]) if form.get("doctor_id") else None
    comment = str(form.get("comment", "")).strip()
    if not name or not mobile or not start or not end:
        return JSONResponse(
            {"status": "error", "message": "Name, mobile, start and end are required"}
        )
    lead = db.query(Lead).filter(Lead.org_id == org_id, Lead.mobile == mobile).first()
    if lead:
        lead_id = lead.id
    else:
        lead = Lead(org_id=org_id, name=name, mobile=mobile)
        db.add(lead)
        db.flush()
        lead_id = lead.id
    meet_link = generate_meet_link()
    appt = Appointment(
        org_id=org_id,
        lead_id=lead_id,
        doctor_id=doctor_id,
        start_time=datetime.strptime(start[:19], "%Y-%m-%d %H:%M:%S"),
        end_time=datetime.strptime(end[:19], "%Y-%m-%d %H:%M:%S"),
        meet_link=meet_link,
        status="Scheduled",
        comment=comment or None,
    )
    db.add(appt)
    db.flush()
    appt_id = appt.id
    db.commit()
    try:
        st = datetime.strptime(start[:19], "%Y-%m-%d %H:%M:%S")
        send_gupshup_template(
            db,
            org_id,
            "book",
            mobile,
            {
                "lead_name": name,
                "start_time": format_appt_display(st),
                "meet_link": meet_link,
            },
            lead_id,
        )
    except Exception:
        pass
    return JSONResponse({"status": "success", "appointment_id": int(appt_id)})


def _update_or_cancel(action: str, form, db: Session, org_id: int) -> JSONResponse:
    appt_id = form.get("id")
    if not appt_id:
        return JSONResponse({"status": "error", "message": "Appointment ID missing"})
    appt_id = int(appt_id)
    row = db.execute(
        text(
            """
            SELECT a.id, a.lead_id, l.mobile, l.name as lead_name, a.meet_link, a.start_time
            FROM appointments a JOIN leads l ON a.lead_id = l.id
            WHERE a.id = :aid AND a.org_id = :o
            """
        ),
        {"aid": appt_id, "o": org_id},
    ).mappings().first()
    if not row:
        return JSONResponse(
            {"status": "error", "message": "Appointment not found or unauthorized"}
        )

    if action == "update":
        new_start = str(form.get("start", ""))
        new_end = str(form.get("end", ""))
        if form.get("comment") is not None:
            db.execute(
                text(
                    "UPDATE appointments SET start_time = :ns, end_time = :ne, comment = :c WHERE id = :id"
                ),
                {
                    "ns": new_start[:19],
                    "ne": new_end[:19],
                    "c": str(form.get("comment", "")).strip(),
                    "id": appt_id,
                },
            )
        else:
            db.execute(
                text("UPDATE appointments SET start_time = :ns, end_time = :ne WHERE id = :id"),
                {"ns": new_start[:19], "ne": new_end[:19], "id": appt_id},
            )
        db.commit()
        st = datetime.strptime(new_start[:19], "%Y-%m-%d %H:%M:%S")
        send_gupshup_template(
            db,
            org_id,
            "reschedule",
            row["mobile"],
            {
                "lead_name": row["lead_name"],
                "start_time": format_appt_display(st),
                "meet_link": row["meet_link"] or "",
            },
            row["lead_id"],
        )
    else:
        db.execute(
            text("UPDATE appointments SET status = 'Cancelled' WHERE id = :id"),
            {"id": appt_id},
        )
        db.commit()
        st0 = row["start_time"]
        if isinstance(st0, datetime):
            human = format_appt_display(st0)
        else:
            try:
                human = format_appt_display(datetime.strptime(str(st0)[:19], "%Y-%m-%d %H:%M:%S"))
            except ValueError:
                human = str(st0)
        send_gupshup_template(
            db,
            org_id,
            "cancel",
            row["mobile"],
            {"lead_name": row["lead_name"], "start_time": human, "meet_link": ""},
            row["lead_id"],
        )
    return JSONResponse({"status": "success"})
