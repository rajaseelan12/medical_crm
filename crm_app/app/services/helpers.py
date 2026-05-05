import base64
import json
import logging
import re
import urllib.parse
from pathlib import Path
from typing import Any

import httpx
from Crypto.Cipher import AES
from Crypto.Random import get_random_bytes
from Crypto.Util.Padding import pad, unpad
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import CurlConfig, CurlLog, MessageLog, Organization

logger = logging.getLogger(__name__)


def _aes_key(raw: str) -> bytes:
    key = raw.encode("utf-8")
    return key.ljust(32, b"\x00")[:32]


def encrypt_password(plain_text: str) -> str:
    """Match PHP openssl_encrypt(..., 0, $iv) then base64_encode($cipher.'::'.$iv)."""
    key = _aes_key(get_settings().encryption_key)
    iv = get_random_bytes(16)
    cipher = AES.new(key, AES.MODE_CBC, iv)
    ct = cipher.encrypt(pad(plain_text.encode("utf-8"), AES.block_size))
    b64_ct = base64.b64encode(ct).decode("ascii")
    inner = b64_ct.encode("ascii") + b"::" + iv
    return base64.b64encode(inner).decode("ascii")


def decrypt_password(encrypted_text: str | None) -> str:
    if not encrypted_text:
        return ""
    try:
        raw = base64.b64decode(encrypted_text)
        if b"::" not in raw:
            return ""
        b64_ct_ascii, iv = raw.split(b"::", 1)
        ct = base64.b64decode(b64_ct_ascii)
        cipher = AES.new(_aes_key(get_settings().encryption_key), AES.MODE_CBC, iv)
        return unpad(cipher.decrypt(ct), AES.block_size).decode("utf-8")
    except Exception:
        return ""


def generate_meet_link() -> str:
    import hashlib
    import time

    return "https://meet.google.com/" + hashlib.md5(str(time.time()).encode()).hexdigest()[:16]


def send_gupshup_template(
    db: Session,
    org_id: int,
    event_type: str,
    mobile: str,
    dynamic_data: dict[str, Any],
    lead_id: int | None,
) -> dict[str, str] | bool:
    org = db.get(Organization, org_id)
    if not org or not org.gupshup_userid:
        return False

    password = decrypt_password(org.gupshup_password or "")
    row = db.execute(
        text(
            """
            SELECT m.template_id, m.var_mapping, t.body, t.name
            FROM wa_event_mappings m
            JOIN wa_templates t ON m.template_id = t.template_id AND m.org_id = t.org_id
            WHERE m.org_id = :oid AND m.event_type = :ev AND t.org_id = :oid2
            """
        ),
        {"oid": org_id, "ev": event_type, "oid2": org_id},
    ).mappings().first()
    if not row:
        return False

    template_id = row["template_id"]
    var_map = json.loads(row["var_mapping"] or "{}")
    final_body = row["body"] or ""
    var_string = ""
    if isinstance(var_map, dict):
        for var_num, data_key in var_map.items():
            value = str(dynamic_data.get(data_key, "") or "")
            if value:
                var_string += f"&var{var_num}={urllib.parse.quote(value)}"
            final_body = final_body.replace("{{" + str(var_num) + "}}", value)

    for i in range(1, 6):
        hkey = f"hvar{i}"
        if hkey in dynamic_data and dynamic_data[hkey]:
            var_string += f"&{hkey}={urllib.parse.quote(str(dynamic_data[hkey]))}"

    base_url = (
        "https://media.smsgupshup.com/GatewayAPI/rest?method=SENDMESSAGE&msg_type=TEXT"
    )
    full_url = (
        f"{base_url}&userid={org.gupshup_userid}&auth_scheme=plain&password={urllib.parse.quote(password, safe='')}"
        f"&format=text&data_encoding=TEXT&send_to={urllib.parse.quote(mobile, safe='')}"
        f"&v=1.1&isHSM=true&template_id={template_id}{var_string}"
    )

    try:
        with httpx.Client(timeout=30.0, verify=False) as client:
            response = client.get(full_url)
            resp_text = response.text
    except Exception as e:
        logger.exception("Gupshup request failed: %s", e)
        resp_text = str(e)

    db.add(
        MessageLog(
            org_id=org_id,
            lead_id=lead_id,
            template_name=row["name"],
            message_body=final_body,
        )
    )
    db.commit()
    return {"response": resp_text, "url": full_url}


def send_curl_webhooks(
    db: Session,
    org_id: int,
    event_type: str,
    payload: dict[str, Any],
    project_id: str | None = None,
) -> None:
    try:
        cfgs = (
            db.query(CurlConfig)
            .filter(
                CurlConfig.org_id == org_id,
                CurlConfig.webhook_event == event_type,
                CurlConfig.is_active == 1,
            )
            .all()
        )
        for cfg in cfgs:
            endpoint = (cfg.curl_endpoint or "").strip()
            if not endpoint:
                continue
            body: dict[str, Any] = dict(payload)
            map_raw = (cfg.variable_mapping or "").strip()
            if map_raw:
                m = json.loads(map_raw)
                if isinstance(m, dict) and m:
                    custom: dict[str, Any] = {}
                    for ext_key, src_key in m.items():
                        if not isinstance(ext_key, str) or not ext_key:
                            continue
                        if isinstance(src_key, str) and src_key in payload:
                            custom[ext_key] = payload[src_key]
                        else:
                            custom[ext_key] = None
                    if custom:
                        body = custom
            body["event_type"] = event_type
            body["org_id"] = org_id

            try:
                with httpx.Client(timeout=10.0, verify=False) as client:
                    r = client.post(
                        endpoint,
                        json=body,
                        headers={"Content-Type": "application/json"},
                    )
                    http_code = r.status_code
                    err = ""
                    resp_snip = (r.text or "")[:255]
            except Exception as e:
                http_code = None
                err = str(e)
                resp_snip = ""

            try:
                db.add(
                    CurlLog(
                        org_id=org_id,
                        project_id=project_id,
                        webhook_event=event_type,
                        endpoint=endpoint,
                        response_code=http_code,
                        error_text=err or resp_snip,
                    )
                )
                db.commit()
            except Exception as log_e:
                logger.warning("curl_logs insert failed: %s", log_e)
                db.rollback()

            log_path = Path(__file__).resolve().parent.parent.parent / "webhook_debug.log"
            try:
                from datetime import datetime

                line = f"{datetime.now():%Y-%m-%d %H:%M:%S} | EVENT: {event_type} | URL: {endpoint} | HTTP: {http_code} | ERR: {err} | RESP: {resp_snip[:100]}\n"
                log_path.parent.mkdir(parents=True, exist_ok=True)
                with open(log_path, "a", encoding="utf-8") as f:
                    f.write(line)
            except OSError:
                pass
    except Exception as e:
        logger.warning("send_curl_webhooks: %s", e)


def send_manual_whatsapp_template(
    db: Session,
    org: Organization,
    lead_mobile: str,
    lead_id: int,
    template_id: str,
    template_name: str,
    template_body: str,
    form_items: dict[str, Any],
) -> tuple[bool, str]:
    """Fire HSM from profile.php-style var_N form fields; log to message_logs."""
    if not org.gupshup_userid:
        return False, "Gupshup credentials missing."
    password = decrypt_password(org.gupshup_password or "")
    if not password:
        return False, "Could not decrypt Gupshup password. Re-save in Settings."
    var_string = ""
    final_body = template_body
    for k, v in form_items.items():
        if not str(k).startswith("var_"):
            continue
        num = str(k).replace("var_", "")
        var_string += f"&var{num}={urllib.parse.quote(str(v))}"
        final_body = final_body.replace("{{" + num + "}}", str(v))
    base_url = "https://media.smsgupshup.com/GatewayAPI/rest?method=SENDMESSAGE&msg_type=TEXT"
    full_url = (
        f"{base_url}&userid={urllib.parse.quote(org.gupshup_userid, safe='')}"
        f"&auth_scheme=plain&password={urllib.parse.quote(password, safe='')}"
        f"&format=text&data_encoding=TEXT&send_to={urllib.parse.quote(lead_mobile, safe='')}"
        f"&v=1.1&isHSM=true&template_id={template_id}{var_string}"
    )
    try:
        with httpx.Client(timeout=30.0, verify=False) as client:
            resp = client.get(full_url)
            _ = resp.text
    except Exception as e:
        return False, str(e)
    db.add(
        MessageLog(
            org_id=org.id,
            lead_id=lead_id,
            template_name=template_name,
            message_body=final_body,
        )
    )
    db.commit()
    return True, ""


def extract_bot_journey_json(raw_stream: str) -> str | bool:
    final_text = ""
    for line in raw_stream.split("\n"):
        line = line.strip()
        if line.startswith("data: "):
            payload = line[6:]
            try:
                parsed = json.loads(payload)
                if isinstance(parsed, dict) and parsed.get("type") == "done":
                    final_text = parsed.get("response") or ""
                    break
            except json.JSONDecodeError:
                continue
    if not final_text:
        final_text = raw_stream
    extracted = ""
    m = re.search(r"START_JSON_JOURNEY(.*?)END_JSON_JOURNEY", final_text, re.S)
    if m:
        extracted = m.group(1).strip()
    else:
        m2 = re.search(r"```(?:json)?\s*(.*?)\s*```", final_text, re.S)
        if m2:
            extracted = m2.group(1).strip()
        else:
            start = final_text.find("{")
            end = final_text.rfind("}")
            if start != -1 and end != -1 and end > start:
                extracted = final_text[start : end + 1].strip()
    if extracted:
        try:
            json.loads(extracted)
            return extracted
        except json.JSONDecodeError:
            pass
    return False
