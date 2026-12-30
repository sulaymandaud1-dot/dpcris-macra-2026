"""Layer 2: Core Engine — RBAC/RLS, tariff compliance, SLA delays, explainable risk, audit hash chain."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import sqlite3
import uuid
from typing import Any


MACRA_ROLES = {"MACRA administrator", "MACRA officer"}
OPERATOR_ROLES = {"Operator administrator", "Operator agent", "Operator staff"}


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _parse_ts(ts: str) -> dt.datetime:
    return dt.datetime.fromisoformat(ts.replace("Z", "+00:00").split("+")[0])


def append_audit(
    conn: sqlite3.Connection,
    actor_id: str,
    action: str,
    entity_type: str,
    entity_id: str,
    outcome: str,
    operator_id: str | None = None,
    reason: str | None = None,
    occurred_at: str | None = None,
) -> dict[str, str]:
    ts = occurred_at or now_iso()
    audit_id = f"AUD-{uuid.uuid4().hex[:10].upper()}"
    row = conn.execute("SELECT entry_hash FROM audit_log ORDER BY seq_id DESC LIMIT 1").fetchone()
    prev_hash = row["entry_hash"] if row else "0" * 64
    payload = json.dumps({
        "audit_id": audit_id,
        "actor_id": actor_id,
        "operator_id": operator_id,
        "action": action,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "occurred_at": ts,
        "outcome": outcome,
        "reason": reason,
    }, sort_keys=True, separators=(",", ":"))
    entry_hash = hashlib.sha256(f"{prev_hash}|{payload}".encode("utf-8")).hexdigest()
    conn.execute("""
        INSERT INTO audit_log
        (audit_id, actor_id, operator_id, action, entity_type, entity_id,
         occurred_at, outcome, reason, prev_hash, entry_hash)
        VALUES (?,?,?,?,?,?,?,?,?,?,?)
    """, (audit_id, actor_id, operator_id, action, entity_type, entity_id, ts, outcome, reason, prev_hash, entry_hash))
    return {"audit_id": audit_id, "prev_hash": prev_hash, "entry_hash": entry_hash}


def verify_audit_chain(conn: sqlite3.Connection) -> dict[str, Any]:
    rows = conn.execute("SELECT * FROM audit_log ORDER BY seq_id ASC").fetchall()
    expected_prev = "0" * 64
    for r in rows:
        if r["prev_hash"] != expected_prev:
            return {"valid": False, "broken_at_seq_id": r["seq_id"], "reason": "prev_hash mismatch"}
        payload = json.dumps({
            "audit_id": r["audit_id"],
            "actor_id": r["actor_id"],
            "operator_id": r["operator_id"],
            "action": r["action"],
            "entity_type": r["entity_type"],
            "entity_id": r["entity_id"],
            "occurred_at": r["occurred_at"],
            "outcome": r["outcome"],
            "reason": r["reason"],
        }, sort_keys=True, separators=(",", ":"))
        recomputed = hashlib.sha256(f"{expected_prev}|{payload}".encode("utf-8")).hexdigest()
        if r["entry_hash"] != recomputed:
            return {"valid": False, "broken_at_seq_id": r["seq_id"], "reason": "entry_hash mismatch"}
        expected_prev = r["entry_hash"]
    return {"valid": True, "checked_rows": len(rows), "tip_hash": expected_prev}


def authorize_operator_access(
    conn: sqlite3.Connection,
    actor_user_id: str,
    target_operator_id: str,
    action: str = "Read parcel",
) -> bool:
    """Enforce P2-03 multi-tenant isolation & P2-04 RBAC (matches ACL001/ACL002)."""
    user = conn.execute("SELECT * FROM users WHERE user_id = ?", (actor_user_id,)).fetchone()
    if not user or user["account_status"] != "Active":
        append_audit(conn, actor_user_id, action, "Operator", target_operator_id, "Denied",
                     target_operator_id, "Unknown or inactive user")
        return False
    if user["role"] in MACRA_ROLES:
        append_audit(conn, actor_user_id, action, "Operator", target_operator_id, "Allowed",
                     target_operator_id, f"MACRA role: {user['role']}")
        return True
    if user["role"] in OPERATOR_ROLES and user["operator_id"] == target_operator_id:
        append_audit(conn, actor_user_id, action, "Operator", target_operator_id, "Allowed",
                     target_operator_id, "Tenant match")
        return True
    append_audit(conn, actor_user_id, action, "Operator", target_operator_id, "Denied",
                 target_operator_id, "Cross-tenant isolation violation blocked (P2-03)")
    return False


def get_expected_tariff(
    conn: sqlite3.Connection,
    operator_id: str,
    service_type: str,
    weight_kg: float,
    registered_at: str,
    route_class: str = "Domestic",
) -> dict[str, Any] | None:
    """Effective-dated tariff band lookup (P2-05, P2-20)."""
    reg_date = registered_at[:10]
    row = conn.execute("""
        SELECT * FROM tariffs
        WHERE operator_id = ? AND service_type = ? AND route_class = ?
          AND ? > weight_min_exclusive_kg AND ? <= weight_max_inclusive_kg
          AND substr(effective_from, 1, 10) <= ?
          AND (effective_to IS NULL OR substr(effective_to, 1, 10) >= ?)
        ORDER BY version DESC, effective_from DESC
        LIMIT 1
    """, (operator_id, service_type, route_class, weight_kg, weight_kg, reg_date, reg_date)).fetchone()
    return dict(row) if row else None


def evaluate_parcel_compliance(
    conn: sqlite3.Connection,
    parcel_id: str,
    as_of_ts: str | None = None,
) -> dict[str, Any]:
    """Check tariff variance, SLA delay status, and trigger explainable auto-trace or alert (T01/T02)."""
    p = conn.execute("SELECT * FROM parcels WHERE parcel_id = ?", (parcel_id,)).fetchone()
    if not p:
        raise ValueError(f"Parcel {parcel_id} not found")

    tariff = get_expected_tariff(
        conn, p["operator_id"], p["service_type"], p["chargeable_weight_kg"], p["registered_at"]
    )
    expected_charge = tariff["approved_charge_mwk"] if tariff else None
    variance = (p["charge_mwk"] - expected_charge) if expected_charge is not None else None

    std = conn.execute(
        "SELECT * FROM service_standards WHERE service_type = ? AND route_class = 'Domestic' ORDER BY effective_from DESC LIMIT 1",
        (p["service_type"],),
    ).fetchone()
    target_hours = float(std["target_hours"]) if std else 48.0

    rule_delay = conn.execute("SELECT value FROM rules WHERE rule_id = 'RULE_DELAY'").fetchone()
    minor_threshold_h = float(rule_delay["value"]) if rule_delay else 4.0

    reg_dt = _parse_ts(p["registered_at"])
    promised_dt = reg_dt + dt.timedelta(hours=target_hours)

    # Use Collected event if present, else as_of_ts
    collected_evt = conn.execute("""
        SELECT occurred_at FROM parcel_events
        WHERE parcel_id = ? AND status = 'Collected'
        ORDER BY occurred_at ASC LIMIT 1
    """, (parcel_id,)).fetchone()
    end_dt = _parse_ts(collected_evt["occurred_at"]) if collected_evt else _parse_ts(as_of_ts or now_iso())

    delay_hours = (end_dt - promised_dt).total_seconds() / 3600.0
    if delay_hours <= 0:
        delay_state = "On time" if delay_hours < -2 else "At risk"
    elif delay_hours <= minor_threshold_h:
        delay_state = "Minor delay"
    else:
        delay_state = "Serious delay"

    actions: list[str] = []
    if variance is not None and abs(variance) > 0.01:
        exc_id = f"EX-{parcel_id}"
        conn.execute("""
            INSERT OR IGNORE INTO exceptions
            (exception_id, operator_id, parcel_id, exception_type, variance, unit, status, owner_user_id, detected_at, rule_id)
            VALUES (?,?,?,?,?,?,?,?,?,?)
        """, (exc_id, p["operator_id"], parcel_id, "Tariff mismatch", variance, "MWK", "Open", "OFF001", now_iso(), "RULE_TARIFF"))
        actions.append(f"TARIFF_EXCEPTION:{variance:+.0f} MWK")

    if delay_state == "Minor delay":
        trace_id = f"TR-AUTO-{parcel_id}"
        conn.execute("""
            INSERT OR IGNORE INTO traces
            (trace_id, parcel_id, operator_id, opened_at, initiator, status, channel, request_text, human_override, trigger_rule)
            VALUES (?,?,?,?,?,?,?,?,?,?)
        """, (trace_id, parcel_id, p["operator_id"], now_iso(), "AI", "Open",
              "Existing operator messaging",
              f"Auto-trace: parcel {parcel_id} exceeded {target_hours:.0f}h standard by {delay_hours:.1f}h (<= {minor_threshold_h:.0f}h minor limit).",
              0, "RULE_DELAY"))
        append_audit(conn, "AI_ENGINE", "AI_AUTO_TRACE", "Parcel", parcel_id, "Success",
                     p["operator_id"], f"Minor delay ({delay_hours:.1f}h <= {minor_threshold_h:.0f}h threshold)")
        actions.append(f"AUTO_TRACE:{trace_id}")

    elif delay_state == "Serious delay":
        alert_id = f"AL-SER-{parcel_id}"
        dedup = f"{parcel_id}:Serious delay:RULE_DELAY"
        conn.execute("""
            INSERT OR IGNORE INTO alerts
            (alert_id, operator_id, parcel_id, alert_type, severity, created_at, status,
             owner_user_id, recommended_action, dedup_key)
            VALUES (?,?,?,?,?,?,?,?,?,?)
        """, (alert_id, p["operator_id"], parcel_id, "Serious delay", "High", now_iso(), "Open",
              "OFF001",
              f"Officer intervention required: {delay_hours:.1f}h late (> {minor_threshold_h:.0f}h threshold). Contact {p['operator_id']}.",
              dedup))
        append_audit(conn, "AI_ENGINE", "OFFICER_ALERT", "Parcel", parcel_id, "Success",
                     p["operator_id"], f"Serious delay ({delay_hours:.1f}h > {minor_threshold_h:.0f}h threshold)")
        actions.append(f"OFFICER_ALERT:{alert_id}")

    conn.execute("""
        UPDATE parcels SET expected_charge_mwk = ?, tariff_variance_mwk = ?, promised_delivery_at = ?
        WHERE parcel_id = ?
    """, (expected_charge, variance, promised_dt.isoformat(sep=" "), parcel_id))
    conn.commit()

    return {
        "parcel_id": parcel_id,
        "operator_id": p["operator_id"],
        "charge_mwk": p["charge_mwk"],
        "expected_charge_mwk": expected_charge,
        "tariff_variance_mwk": variance,
        "target_hours": target_hours,
        "delay_hours": round(delay_hours, 2),
        "delay_state": delay_state,
        "actions_triggered": actions,
    }


def record_parcel_event(
    conn: sqlite3.Connection,
    parcel_id: str,
    operator_id: str,
    status: str,
    occurred_at: str,
    idempotency_key: str,
    user_id: str | None = None,
    district: str | None = None,
    collector_name: str | None = None,
    source: str = "Field Android App",
) -> dict[str, Any]:
    """Idempotent append-only event recorder (P1-10, P2-01, P2-09)."""
    existing = conn.execute(
        "SELECT event_id FROM parcel_events WHERE idempotency_key = ?", (idempotency_key,)
    ).fetchone()
    if existing:
        return {"status": "duplicate_ignored", "event_id": existing["event_id"], "idempotency_key": idempotency_key}

    event_id = f"EV-{uuid.uuid4().hex[:10].upper()}"
    conn.execute("""
        INSERT INTO parcel_events
        (event_id, parcel_id, operator_id, status, occurred_at, user_id, district,
         collector_name, source, received_at, idempotency_key)
        VALUES (?,?,?,?,?,?,?,?,?,?,?)
    """, (event_id, parcel_id, operator_id, status, occurred_at, user_id, district,
          collector_name, source, now_iso(), idempotency_key))

    # Monotonic status progression (never regress Collected -> earlier state)
    order = {"Registered": 1, "Dispatched": 2, "In transit": 3, "Arrived at collection point": 4, "Collected": 5}
    cur = conn.execute("SELECT current_status FROM parcels WHERE parcel_id = ?", (parcel_id,)).fetchone()
    if cur and order.get(status, 0) >= order.get(cur["current_status"], 0):
        conn.execute("UPDATE parcels SET current_status = ? WHERE parcel_id = ?", (status, parcel_id))

    notifications_sent = []
    if status in {"Arrived at collection point", "Collected"}:
        notifications_sent = _dispatch_consent_notifications(conn, parcel_id, operator_id, status)

    conn.commit()
    return {"status": "accepted", "event_id": event_id, "notifications": notifications_sent}


def _dispatch_consent_notifications(
    conn: sqlite3.Connection,
    parcel_id: str,
    operator_id: str,
    event_type: str,
) -> list[dict[str, str]]:
    """Consent-aware, deduplicated sender + receiver notifications (P4-01..P4-05)."""
    p = conn.execute("SELECT sender_contact_id, receiver_contact_id FROM parcels WHERE parcel_id = ?", (parcel_id,)).fetchone()
    if not p:
        return []
    results = []
    for cid in [p["sender_contact_id"], p["receiver_contact_id"]]:
        if not cid:
            continue
        dedup = f"{parcel_id}:{event_type}:{cid}"
        consent = conn.execute("""
            SELECT * FROM consents WHERE contact_id = ? AND (parcel_id = ? OR parcel_id IS NULL)
            ORDER BY recorded_at DESC LIMIT 1
        """, (cid, parcel_id)).fetchone()
        allowed = bool(consent and consent["consented"] == 1 and not consent["withdrawn_at"])
        channel = consent["preferred_channel"] if (consent and consent["preferred_channel"]) else "SMS"
        del_status = "Simulated - Sent" if allowed else "Suppressed - no consent"
        notif_id = f"NOT-{uuid.uuid4().hex[:8].upper()}"
        try:
            conn.execute("""
                INSERT INTO notifications
                (notification_id, operator_id, parcel_id, event_type, recipient_id, channel,
                 created_at, delivery_status, attempt_count, deduplication_key, consent_id)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """, (notif_id, operator_id, parcel_id, event_type, cid, channel, now_iso(),
                  del_status, 1 if allowed else 0, dedup, consent["consent_id"] if consent else None))
            results.append({"notification_id": notif_id, "recipient": cid, "channel": channel, "status": del_status})
        except sqlite3.IntegrityError:
            results.append({"recipient": cid, "status": "duplicate_suppressed"})
    return results


def override_trace_or_alert(
    conn: sqlite3.Connection,
    actor_id: str,
    trace_id: str,
    reason: str,
) -> dict[str, Any]:
    """Human-in-the-loop override logged immutably (P5-15)."""
    row = conn.execute("SELECT * FROM traces WHERE trace_id = ?", (trace_id,)).fetchone()
    if not row:
        raise ValueError(f"Trace {trace_id} not found")
    conn.execute("""
        UPDATE traces SET human_override = 1, override_reason = ?, status = 'Overridden'
        WHERE trace_id = ?
    """, (reason, trace_id))
    audit = append_audit(conn, actor_id, "AI_TRACE_OVERRIDE", "Trace", trace_id,
                         "Success", row["operator_id"], reason)
    conn.commit()
    return {"trace_id": trace_id, "status": "Overridden", "audit_id": audit["audit_id"]}


def reconcile_operator_revenue(conn: sqlite3.Connection, operator_id: str) -> dict[str, Any]:
    """Operator revenue & fee reconciliation summary (P2-18, P2-19)."""
    parcels_cnt, recorded_rev = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(charge_mwk), 0) FROM parcels WHERE operator_id = ?", (operator_id,)
    ).fetchone()
    declared_cnt, declared_rev = conn.execute(
        "SELECT COALESCE(SUM(declared_parcels), 0), COALESCE(SUM(declared_revenue_mwk), 0) FROM revenue_declarations WHERE operator_id = ?",
        (operator_id,)
    ).fetchone()
    assessed = conn.execute(
        "SELECT COALESCE(SUM(assessed_mwk), 0) FROM fee_assessments WHERE operator_id = ?", (operator_id,)
    ).fetchone()[0]
    paid = conn.execute(
        "SELECT COALESCE(SUM(amount_mwk), 0) FROM fee_payments WHERE operator_id = ?", (operator_id,)
    ).fetchone()[0]
    return {
        "operator_id": operator_id,
        "recorded_parcels": parcels_cnt,
        "declared_parcels": declared_cnt,
        "recorded_revenue_mwk": round(recorded_rev, 2),
        "declared_revenue_mwk": round(declared_rev, 2),
        "declared_minus_recorded_mwk": round(declared_rev - recorded_rev, 2),
        "fees_assessed_mwk": round(assessed, 2),
        "fees_paid_mwk": round(paid, 2),
        "fees_outstanding_mwk": round(assessed - paid, 2),
    }
