import json
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db

router = APIRouter()


def _call_ai_api(api_url: str, api_key: str, message: str) -> str | None:
    payload = json.dumps(
        {
            "message": message,
            "session_id": f"analysis_{__import__('time').time()}",
            "email_id": "crm@medical.com",
        }
    )
    try:
        with httpx.Client(timeout=30.0, verify=False) as client:
            r = client.post(
                api_url,
                content=payload,
                headers={"Content-Type": "application/json", "X-API-Key": api_key},
            )
    except Exception:
        return None
    if r.status_code != 200 or not r.text:
        return None
    response = r.text
    for line in response.replace("\r\n", "\n").split("\n"):
        line = line.strip()
        if not line or not line.startswith("data:"):
            continue
        pl = line[5:].strip()
        if pl in ("", "[DONE]"):
            continue
        try:
            parsed = json.loads(pl)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict) and parsed.get("type") == "done":
            done = parsed.get("response")
            if isinstance(done, str) and done.strip():
                return done.strip()
            blocks = parsed.get("content_blocks")
            if isinstance(blocks, list):
                for b in blocks:
                    if isinstance(b, dict) and b.get("type") == "text" and "content" in b:
                        return str(b["content"]).strip()
    try:
        maybe = json.loads(response)
        if isinstance(maybe, dict) and "response" in maybe:
            return str(maybe["response"]).strip()
    except json.JSONDecodeError:
        pass
    clean = [ln for ln in response.split("\n") if ln.strip() and not ln.strip().startswith("data:")]
    return "\n".join(clean).strip() or None


@router.post("/ai_chat.php")
async def ai_chat(
    request: Request,
    db: Session = Depends(get_db),
    page_type: Annotated[str, Form(alias="type")] = "calendar",
    query: Annotated[str, Form()] = "",
):
    if not request.session.get("org_id"):
        return JSONResponse(
            status_code=403, content={"status": "error", "message": "Unauthorized"}
        )
    org_id = int(request.session["org_id"])
    q = (query or "").strip()
    if not q:
        return JSONResponse(
            status_code=400, content={"status": "error", "message": "Missing query"}
        )
    settings = get_settings()
    if not settings.ai_api_key:
        return JSONResponse(
            status_code=503,
            content={
                "status": "error",
                "message": "AI is not configured. Set AI_API_KEY in environment.",
            },
        )
    if page_type == "calendar":
        today = (
            db.execute(
                text(
                    "SELECT COUNT(*) FROM appointments WHERE DATE(start_time) = CURDATE() AND org_id = :o AND status = 'Scheduled'"
                ),
                {"o": org_id},
            ).scalar()
            or 0
        )
        upcoming = (
            db.execute(
                text(
                    "SELECT COUNT(*) FROM appointments WHERE DATE(start_time) > CURDATE() AND org_id = :o AND status = 'Scheduled'"
                ),
                {"o": org_id},
            ).scalar()
            or 0
        )
        context = (
            f"Calendar Statistics:\n- Appointments scheduled for today: {today}\n"
            f"- Upcoming appointments (future dates): {upcoming}\n- Total: {today + upcoming}\n"
        )
    else:
        row = db.execute(
            text(
                """
                SELECT COUNT(DISTINCT l.id) as total_leads,
                       COUNT(DISTINCT CASE WHEN l.status = 'Appointment Booked' THEN l.id END) as interested
                FROM leads l WHERE l.org_id = :o
                """
            ),
            {"o": org_id},
        ).mappings().first()
        total = int(row["total_leads"] or 0) if row else 0
        interested = int(row["interested"] or 0) if row else 0
        context = (
            f"Analytics Data:\n- Total leads: {total}\n"
            f"- Interested (Appointment Booked): {interested}\n"
            f"- Not interested: {max(0, total - interested)}\n"
        )
    full_prompt = context + "\n\nUser Question: " + q + "\n\nProvide a brief, helpful response."
    answer = _call_ai_api(settings.ai_api_url, settings.ai_api_key, full_prompt)
    if not answer:
        return JSONResponse(
            status_code=502,
            content={"status": "error", "message": "Failed to get response from AI. Please try again."},
        )
    return JSONResponse({"status": "success", "answer": answer, "reply": answer})
