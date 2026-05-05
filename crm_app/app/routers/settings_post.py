"""POST handlers for settings.php parity (form keys match legacy PHP)."""

import json
import re
import secrets
import urllib.parse
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.models import AgentTimeslot, CurlConfig, Doctor, Organization, User, WaEventMapping, WaTemplate
from app.services.helpers import encrypt_password, send_curl_webhooks


def process_settings_form(
    form: dict[str, Any],
    db: Session,
    org_id: int,
    user_type: str | None,
) -> str:
    msg = ""

    if "gen_api" in form:
        key = "sk_live_" + secrets.token_hex(16)
        db.query(Organization).filter(Organization.id == org_id).update({"api_key": key})
        db.commit()
        return "New API Key generated successfully."

    if "save_gupshup" in form:
        userid = str(form.get("gupshup_userid", "")).strip()
        password = str(form.get("gupshup_password", "")).strip()
        app_id = str(form.get("gupshup_app_id", "")).strip()
        api_key = str(form.get("gupshup_api_key", "")).strip()
        org = db.get(Organization, org_id)
        if org:
            if password and password != "********":
                enc = encrypt_password(password)
                org.gupshup_userid = userid or None
                org.gupshup_password = enc
                org.gupshup_app_id = app_id or None
                org.gupshup_api_key = api_key or None
            else:
                org.gupshup_userid = userid or None
                org.gupshup_app_id = app_id or None
                org.gupshup_api_key = api_key or None
            db.commit()
        return "WhatsApp credentials saved successfully."

    if "save_curl" in form:
        endpoint = str(form.get("curl_endpoint", "")).strip()
        event = str(form.get("webhook_event", "")).strip()
        mapping = str(form.get("variable_mapping", "")).strip()
        integration_type = str(form.get("integration_type", "curl")).strip()
        is_active = 1 if form.get("is_active") else 0
        if not endpoint or not event:
            return "Please fill in all required fields."
        if mapping:
            try:
                json.loads(mapping)
            except json.JSONDecodeError:
                return "Invalid JSON in variable mapping."
        existing = (
            db.query(CurlConfig)
            .filter(CurlConfig.org_id == org_id, CurlConfig.webhook_event == event)
            .first()
        )
        if existing:
            existing.integration_type = integration_type
            existing.curl_endpoint = endpoint
            existing.variable_mapping = mapping or None
            existing.is_active = is_active
        else:
            db.add(
                CurlConfig(
                    org_id=org_id,
                    integration_type=integration_type,
                    curl_endpoint=endpoint,
                    webhook_event=event,
                    variable_mapping=mapping or None,
                    is_active=is_active,
                )
            )
        db.commit()
        return "Webhook configured successfully."

    if "delete_curl" in form:
        cid = int(form.get("delete_curl", 0))
        db.query(CurlConfig).filter(CurlConfig.id == cid, CurlConfig.org_id == org_id).delete()
        db.commit()
        return "Webhook deleted successfully."

    if "test_curl" in form:
        cid = int(form.get("test_curl", 0))
        cfg = db.query(CurlConfig).filter(CurlConfig.id == cid, CurlConfig.org_id == org_id).first()
        if cfg:
            sample = {
                "lead_id": 99999,
                "lead_name": "Test Lead",
                "mobile": "9999999999",
                "email": "test@example.com",
                "status": "New",
                "campaign_name": "Test Campaign",
                "source": "test",
                "created_at": __import__("datetime").datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "appointment_id": 0,
                "start_time": __import__("datetime")
                .datetime.now()
                .strftime("%Y-%m-%d %H:%M:%S"),
                "end_time": __import__("datetime")
                .datetime.now()
                .strftime("%Y-%m-%d %H:%M:%S"),
                "meet_link": "https://example.com/test-meet",
            }
            send_curl_webhooks(db, org_id, cfg.webhook_event, sample, None)
            return f"Test webhook fired for ID #{cid}. Check your endpoint / logs."
        return "Unable to find webhook to test."

    if "sync_templates" in form:
        org = db.get(Organization, org_id)
        if not org or not org.gupshup_userid:
            return "Please save your Gupshup credentials first before syncing."
        from app.services.helpers import decrypt_password

        pw = decrypt_password(org.gupshup_password or "")
        url = (
            "https://wamedia.smsgupshup.com/GatewayAPI/rest?method=get_whatsapp_hsm"
            f"&userid={urllib.parse.quote(org.gupshup_userid or '', safe='')}"
            f"&password={urllib.parse.quote(pw, safe='')}&limit=100"
        )
        try:
            with httpx.Client(timeout=60.0, verify=False) as client:
                r = client.get(url)
                data = r.json()
        except Exception:
            return "Error syncing templates. Please check your Gupshup credentials."
        if not isinstance(data, dict) or "data" not in data:
            return "Error syncing templates. Please check your Gupshup credentials."
        db.query(WaTemplate).filter(WaTemplate.org_id == org_id).delete()
        inserted = 0
        for item in data.get("data") or []:
            if item.get("button_type") == "STATIC" and item.get("type") == "TEXT":
                body = item.get("body") or ""
                matches = re.findall(r"\{\{(\d+)\}\}", body)
                var_count = int(max((int(x) for x in matches), default=0))
                db.add(
                    WaTemplate(
                        org_id=org_id,
                        template_id=str(item.get("id", "")),
                        name=item.get("name", ""),
                        body=body,
                        var_count=var_count,
                    )
                )
                inserted += 1
        db.commit()
        return f"Successfully synced {inserted} compatible text/static templates."

    if "save_mapping" in form:
        event = str(form.get("event_type", ""))
        template_id = str(form.get("template_id", ""))
        mapping: dict[str, str] = {}
        for k, v in form.items():
            if str(k).startswith("var_"):
                mapping[str(k).replace("var_", "")] = str(v)
        jmap = json.dumps(mapping)
        em = (
            db.query(WaEventMapping)
            .filter(WaEventMapping.org_id == org_id, WaEventMapping.event_type == event)
            .first()
        )
        if em:
            em.template_id = template_id
            em.var_mapping = jmap
        else:
            db.add(
                WaEventMapping(
                    org_id=org_id,
                    event_type=event,
                    template_id=template_id,
                    var_mapping=jmap,
                )
            )
        db.commit()
        return f"{event.capitalize()} template mapping saved successfully."

    if "save_reminder_time" in form:
        mins = int(form.get("reminder_minutes", 60))
        db.query(Organization).filter(Organization.id == org_id).update({"reminder_minutes": mins})
        db.commit()
        return "Reminder timing updated!"

    if "save_appt_settings" in form:
        db.query(Organization).filter(Organization.id == org_id).update(
            {
                "timezone": str(form.get("timezone", "UTC")),
                "slot_duration_minutes": int(form.get("slot_duration_minutes", 30)),
                "event_type": str(form.get("event_type", "google_meet")),
                "event_address": str(form.get("event_address", "")),
            }
        )
        db.commit()
        return "Appointment settings updated!"

    if "add_doctor" in form:
        name = str(form.get("doctor_name", "")).strip()
        spec = str(form.get("doctor_specialization", "")).strip()
        if name:
            db.add(Doctor(org_id=org_id, name=name, specialization=spec or None))
            db.commit()
            return "Doctor added successfully."

    if "delete_doctor" in form:
        did = int(form.get("doctor_id", 0))
        db.query(Doctor).filter(Doctor.id == did, Doctor.org_id == org_id).delete()
        db.commit()
        return "Doctor removed."

    if "add_user" in form and user_type == "admin":
        upass = str(form.get("user_password", ""))
        doctor_id = int(form["doctor_id"]) if form.get("doctor_id") else None
        from passlib.context import CryptContext

        ctx = CryptContext(schemes=["bcrypt"], deprecated="auto")
        try:
            u = User(
                org_id=org_id,
                name=str(form.get("user_name", "")),
                email=str(form.get("user_email", "")),
                password=ctx.hash(upass),
                doctor_id=doctor_id,
            )
            db.add(u)
            db.commit()
            return "User added successfully."
        except Exception:
            db.rollback()
            return "Error adding user: Email might be taken."

    if "update_user_doctor" in form and user_type == "admin":
        uid = int(form.get("edit_user_id_doctor", 0))
        doctor_id = int(form["doctor_id"]) if form.get("doctor_id") else None
        db.query(User).filter(User.id == uid, User.org_id == org_id).update({"doctor_id": doctor_id})
        db.commit()
        return "User-Doctor mapping updated!"

    if "delete_user" in form and user_type == "admin":
        uid = int(form.get("delete_user_id", 0))
        db.query(User).filter(User.id == uid, User.org_id == org_id).delete()
        db.commit()
        return "User deleted successfully."

    if "update_user_password" in form and user_type == "admin":
        from passlib.context import CryptContext

        ctx = CryptContext(schemes=["bcrypt"], deprecated="auto")
        uid = int(form.get("edit_user_id", 0))
        db.query(User).filter(User.id == uid, User.org_id == org_id).update(
            {"password": ctx.hash(str(form.get("new_password", "")))}
        )
        db.commit()
        return "User password updated successfully."

    if "add_slot" in form or "update_slot" in form:
        day = str(form.get("day", ""))
        start = str(form.get("start", ""))
        end = str(form.get("end", ""))
        capacity = int(form.get("capacity", 1))
        slot_duration = int(form.get("slot_duration", 30))
        doctor_id = int(form["doctor_id"]) if form.get("doctor_id") else None
        slot_id = form.get("slot_id")
        if slot_id and "update_slot" in form:
            db.query(AgentTimeslot).filter(
                AgentTimeslot.id == int(slot_id), AgentTimeslot.org_id == org_id
            ).update(
                {
                    "day_of_week": day,
                    "start_time": start,
                    "end_time": end,
                    "capacity": capacity,
                    "doctor_id": doctor_id,
                    "slot_duration": slot_duration,
                }
            )
            db.commit()
            return "Timeslot updated successfully."
        days = (
            ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
            if day == "Everyday"
            else [day]
        )
        added = 0
        for d in days:
            exists = (
                db.query(AgentTimeslot)
                .filter(
                    AgentTimeslot.org_id == org_id,
                    AgentTimeslot.day_of_week == d,
                    AgentTimeslot.start_time == start,
                    AgentTimeslot.end_time == end,
                    AgentTimeslot.doctor_id == doctor_id,
                )
                .first()
            )
            if exists:
                continue
            db.add(
                AgentTimeslot(
                    org_id=org_id,
                    day_of_week=d,
                    start_time=start,
                    end_time=end,
                    capacity=capacity,
                    doctor_id=doctor_id,
                    slot_duration=slot_duration,
                )
            )
            added += 1
        db.commit()
        return "Timeslot(s) added successfully." if added else "No new slots added (duplicates ignored)."

    if "del_slot" in form:
        sid = int(form.get("id", 0))
        db.query(AgentTimeslot).filter(AgentTimeslot.id == sid, AgentTimeslot.org_id == org_id).delete()
        db.commit()
        return "Working hours removed."

    if "save_language" in form:
        lang = str(form.get("language", "en"))
        db.query(Organization).filter(Organization.id == org_id).update({"language": lang})
        db.commit()
        return "Language preference saved."

    return msg or "No changes applied."
