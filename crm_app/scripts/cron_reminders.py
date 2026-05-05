"""
Appointment reminder job (parity with cron.php).

Run every minute, e.g.:
  cd crm_app && python -m scripts.cron_reminders
Or schedule via Windows Task Scheduler / Linux cron.
"""

import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text

from app.database import SessionLocal
from app.services.helpers import send_gupshup_template
from app.util_time import format_appt_display


def main() -> None:
    db = SessionLocal()
    try:
        rows = db.execute(
            text(
                """
                SELECT a.id as appt_id, a.org_id, a.lead_id, a.start_time, a.meet_link,
                       o.reminder_minutes, l.mobile, l.name as lead_name
                FROM appointments a
                JOIN organizations o ON a.org_id = o.id
                JOIN leads l ON a.lead_id = l.id
                WHERE a.status = 'Scheduled'
                  AND a.reminder_sent = 0
                  AND a.start_time > NOW()
                """
            )
        ).mappings().all()
        sent = 0
        now = datetime.now().timestamp()
        for appt in rows:
            appt_time = appt["start_time"]
            if hasattr(appt_time, "timestamp"):
                ts = appt_time.timestamp()
            else:
                ts = datetime.fromisoformat(str(appt_time)[:19]).timestamp()
            diff_minutes = round((ts - now) / 60)
            if diff_minutes <= int(appt["reminder_minutes"] or 60):
                db.execute(
                    text("UPDATE appointments SET reminder_sent = 1 WHERE id = :id"),
                    {"id": appt["appt_id"]},
                )
                db.commit()
                st = appt["start_time"]
                if isinstance(st, datetime):
                    st_human = format_appt_display(st)
                else:
                    st_human = str(st)
                send_gupshup_template(
                    db,
                    int(appt["org_id"]),
                    "reminder",
                    str(appt["mobile"]),
                    {
                        "lead_name": appt["lead_name"] or "",
                        "start_time": st_human,
                        "meet_link": appt["meet_link"] or "",
                    },
                    int(appt["lead_id"]),
                )
                sent += 1
                print(f"Sent reminder for appointment {appt['appt_id']}")
        print(f"Cron finished. Sent {sent} reminders.")
    finally:
        db.close()


if __name__ == "__main__":
    main()
