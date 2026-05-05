from datetime import datetime, time as dt_time, timedelta


def slot_time_str(tv) -> str:
    if isinstance(tv, dt_time):
        return tv.strftime("%H:%M:%S")
    if isinstance(tv, timedelta):
        total = int(tv.total_seconds()) % 86400
        h, r = divmod(total, 3600)
        m, s = divmod(r, 60)
        return f"{h:02d}:{m:02d}:{s:02d}"
    s = str(tv).strip()
    return s[-8:] if len(s) >= 8 else s


def format_appt_display(dt: datetime) -> str:
    h = dt.hour % 12 or 12
    ap = "AM" if dt.hour < 12 else "PM"
    return f"{dt.strftime('%b')} {dt.day}, {dt.year} {h}:{dt.minute:02d} {ap}"
