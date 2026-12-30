"""Layer 4: Identity-Verified Bilingual (English + Chichewa) Parcel Chatbot."""
from __future__ import annotations

import hmac
import sqlite3
from typing import Any

from engine import append_audit


def _mask_token(val: str | None) -> str:
    if not val:
        return "***"
    if len(val) <= 4:
        return "****"
    return f"***{val[-4:]}"


def query_parcel_chatbot(
    conn: sqlite3.Connection,
    requested_parcel_id: str,
    verified_parcel_id: str | None,
    verified_otp_ok: bool,
    question: str,
    lang: str = "en",
) -> dict[str, Any]:
    """
    Two-stage privacy gate (P4-06, P4-07, P4-08, P4-12):
    - Stage 1: Block completely until identity verification passes.
    - Stage 2: Never leak another person's parcel even if requested in natural language.
    - Returns minimized allowlist status only (masked contacts, zero raw PII).
    """
    lang = "ny" if lang.lower().startswith("ny") or "chichewa" in lang.lower() else "en"

    if not verified_otp_ok or not verified_parcel_id:
        append_audit(conn, "CHATBOT", "CHATBOT_AUTH_BLOCKED", "Parcel", requested_parcel_id,
                     "Denied", None, "Unverified identity attempt")
        msg = (
            "Chonde tsimikizirani umwini wanu kaye pogwiritsa ntchito kachidindo (OTP) musanawone zambiri za katundu."
            if lang == "ny"
            else "Please verify your identity with your one-time code before viewing parcel details."
        )
        return {"allowed": False, "reason": "AUTH_REQUIRED", "reply": msg}

    # Prevent cross-parcel probing / prompt injection
    if not hmac.compare_digest(requested_parcel_id.strip().upper(), verified_parcel_id.strip().upper()):
        append_audit(conn, "CHATBOT", "CHATBOT_CROSS_PARCEL_BLOCKED", "Parcel", requested_parcel_id,
                     "Denied", None, f"Session bound to {verified_parcel_id}")
        msg = (
            "Pepani, ndingathe kuyankha za katundu wanu yekha amene mwamutsimikizira. Simungawone katundu wa munthu wina. Lumikizanani ndi kampani kapena MACRA ngati mukufuna thandizo."
            if lang == "ny"
            else "Sorry, I can only share details about your own verified parcel. I cannot access someone else's parcel. Contact the operator or MACRA if you need help."
        )
        return {"allowed": False, "reason": "CROSS_PARCEL_DENIED", "reply": msg}

    p = conn.execute("""
        SELECT p.*, c.phone_token AS sender_phone_masked
        FROM parcels p
        LEFT JOIN contacts c ON c.contact_id = p.sender_contact_id
        WHERE p.parcel_id = ?
    """, (verified_parcel_id,)).fetchone()
    if not p:
        msg = (
            "Sindinapeze katundu amene mukufuna. Chonde fufuzani nambala yanu."
            if lang == "ny"
            else "I could not find that parcel record. Please double-check your parcel ID."
        )
        return {"allowed": False, "reason": "NOT_FOUND", "reply": msg}

    events = conn.execute(
        "SELECT status, district, occurred_at FROM parcel_events WHERE parcel_id = ? ORDER BY occurred_at ASC",
        (verified_parcel_id,),
    ).fetchall()
    last_district = events[-1]["district"] if events else p["origin_district"]

    data = {
        "parcel_id": p["parcel_id"],
        "status": p["current_status"],
        "origin_district": p["origin_district"],
        "destination_district": p["destination_district"],
        "last_hub": last_district,
        "promised_delivery_at": p["promised_delivery_at"],
        "sender_contact_masked": _mask_token(p["sender_phone_masked"]),
        "history_count": len(events),
    }

    if lang == "ny":
        reply = (
            f"Katundu wanu {p['parcel_id']} pakadali pano ali: {p['current_status']}. "
            f"Malo omaliza: {last_district} (kuchokera {p['origin_district']} kupita {p['destination_district']}). "
            f"Zambiri zolembedwa: {len(events)}."
        )
    else:
        reply = (
            f"Parcel {p['parcel_id']} is currently '{p['current_status']}'. "
            f"Last recorded hub: {last_district} ({p['origin_district']} → {p['destination_district']}). "
            f"Tracking events logged: {len(events)}."
        )

    append_audit(conn, "CHATBOT", "CHATBOT_STATUS_ANSWERED", "Parcel", p["parcel_id"],
                 "Success", p["operator_id"], f"lang={lang}")
    return {"allowed": True, "language": lang, "data": data, "reply": reply}
