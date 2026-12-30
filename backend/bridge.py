"""Layer 3: Integration Bridge — Format A/B normalization, validation, rejections & mock licensing sync."""
from __future__ import annotations

import sqlite3
import uuid
from typing import Any

from engine import append_audit, now_iso


SERVICE_CODE_MAP = {
    "STD": "Standard",
    "STANDARD": "Standard",
    "EXP": "Express",
    "EXPRESS": "Express",
    "ECO": "Economy",
    "ECONOMY": "Economy",
}

VALID_DISTRICTS = {
    "Lilongwe", "Blantyre", "Mzuzu", "Zomba", "Salima", "Mangochi",
    "Kasungu", "Karonga", "Dedza", "Ntcheu", "Balaka", "Mchinji", "Nsanje",
}


def validate_uniform_parcel(rec: dict[str, Any]) -> tuple[bool, str | None, str | None]:
    """Reject bad records cleanly with machine-readable error code (P3-03, BAD001/BAD002)."""
    if not rec.get("parcel_id") or not str(rec["parcel_id"]).strip():
        return False, "REQUIRED_PARCEL_ID", "Missing parcel identifier"
    if not rec.get("operator_id"):
        return False, "REQUIRED_OPERATOR_ID", "Missing operator identifier"
    try:
        w = float(rec.get("actual_weight_kg", 0))
    except (TypeError, ValueError):
        return False, "INVALID_WEIGHT", "Weight must be numeric"
    if w <= 0:
        return False, "INVALID_WEIGHT", f"Weight must be positive (got {w})"
    try:
        charge = float(rec.get("charge_mwk", -1))
    except (TypeError, ValueError):
        return False, "INVALID_CHARGE", "Charge must be numeric"
    if charge < 0:
        return False, "INVALID_CHARGE", f"Charge cannot be negative (got {charge})"
    if not rec.get("origin_district") or not rec.get("destination_district"):
        return False, "REQUIRED_ROUTE", "Origin and destination districts are required"
    return True, None, None


def normalize_format_a(row: dict[str, Any]) -> dict[str, Any]:
    """Map Operator_Format_A -> Uniform DPCRIS Parcel schema (P3-02, P3-06)."""
    return {
        "parcel_id": str(row.get("consignment_no") or "").strip() or None,
        "operator_id": str(row.get("operator_code") or "").strip() or None,
        "registered_at": str(row.get("booking_timestamp") or now_iso()),
        "actual_weight_kg": row.get("weight_kg"),
        "chargeable_weight_kg": row.get("weight_kg"),
        "service_type": SERVICE_CODE_MAP.get(str(row.get("service_name") or "").upper(), row.get("service_name") or "Standard"),
        "origin_district": str(row.get("origin") or "").strip(),
        "destination_district": str(row.get("destination") or "").strip(),
        "charge_mwk": row.get("charge_mwk"),
        "current_status": str(row.get("delivery_status") or "Registered").strip(),
        "source_format": "Operator_Format_A",
    }


def normalize_format_b(row: dict[str, Any]) -> dict[str, Any]:
    """Map Operator_Format_B (grams, STD code, tenant_ref) -> Uniform DPCRIS Parcel schema."""
    grams = row.get("mass_grams")
    weight_kg = (float(grams) / 1000.0) if grams is not None else None
    return {
        "parcel_id": str(row.get("waybill") or "").strip() or None,
        "operator_id": str(row.get("tenant_ref") or "").strip() or None,
        "registered_at": str(row.get("created_at") or now_iso()),
        "actual_weight_kg": weight_kg,
        "chargeable_weight_kg": weight_kg,
        "service_type": SERVICE_CODE_MAP.get(str(row.get("product_code") or "").upper(), row.get("product_code") or "Standard"),
        "origin_district": str(row.get("from_district") or "").strip(),
        "destination_district": str(row.get("to_district") or "").strip(),
        "charge_mwk": row.get("amount_paid"),
        "current_status": str(row.get("state") or "Registered").strip(),
        "source_format": "Operator_Format_B",
    }


def ingest_parcel_record(
    conn: sqlite3.Connection,
    raw_row: dict[str, Any],
    source_format: str,
    actor_id: str = "BRIDGE_API",
) -> dict[str, Any]:
    if source_format == "Operator_Format_A":
        rec = normalize_format_a(raw_row)
    elif source_format == "Operator_Format_B":
        rec = normalize_format_b(raw_row)
    else:
        rec = dict(raw_row)

    ok, err_code, reason = validate_uniform_parcel(rec)
    if not ok:
        inp_id = f"REJ-{uuid.uuid4().hex[:8].upper()}"
        conn.execute("""
            INSERT INTO rejected_inputs
            (input_id, operator_id, scenario, parcel_reference, submitted_weight, error_code, reason, received_at)
            VALUES (?,?,?,?,?,?,?,?)
        """, (inp_id, rec.get("operator_id"), reason, rec.get("parcel_id"),
              float(rec["actual_weight_kg"]) if isinstance(rec.get("actual_weight_kg"), (int, float)) else None,
              err_code, reason, now_iso()))
        append_audit(conn, actor_id, "INGEST_REJECTED", "Parcel", str(rec.get("parcel_id") or "MISSING"),
                     "Rejected", rec.get("operator_id"), f"{err_code}: {reason}")
        conn.commit()
        return {"status": "rejected", "error_code": err_code, "reason": reason, "input_id": inp_id}

    # Check authoritative licence status (P2-17, P3-13)
    lic = conn.execute(
        "SELECT licence_status, data_freshness FROM licences WHERE operator_id = ? ORDER BY valid_until DESC LIMIT 1",
        (rec["operator_id"],),
    ).fetchone()
    lic_status = lic["licence_status"] if lic else "Unverified"

    existing = conn.execute("SELECT parcel_id FROM parcels WHERE parcel_id = ?", (rec["parcel_id"],)).fetchone()
    if existing:
        return {"status": "duplicate_ignored", "parcel_id": rec["parcel_id"]}

    conn.execute("""
        INSERT INTO parcels
        (parcel_id, operator_id, service_type, origin_district, destination_district,
         registered_at, actual_weight_kg, chargeable_weight_kg, pieces, charge_mwk,
         current_status, source_format, idempotency_key)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
    """, (
        rec["parcel_id"], rec["operator_id"], rec["service_type"],
        rec["origin_district"], rec["destination_district"], rec["registered_at"],
        float(rec["actual_weight_kg"]), float(rec["chargeable_weight_kg"]), 1,
        float(rec["charge_mwk"]), rec["current_status"], source_format,
        f"ingest:{source_format}:{rec['parcel_id']}"
    ))

    if lic_status in {"Expired", "Suspended", "Revoked"}:
        conn.execute("""
            INSERT OR IGNORE INTO alerts
            (alert_id, operator_id, parcel_id, alert_type, severity, created_at, status,
             owner_user_id, recommended_action, dedup_key)
            VALUES (?,?,?,?,?,?,?,?,?,?)
        """, (f"AL-LIC-{rec['parcel_id']}", rec["operator_id"], rec["parcel_id"],
              "Inactive licence activity", "Critical", now_iso(), "Open", "OFF001",
              f"Verify operator licence ({lic_status}) before enforcement action.",
              f"{rec['operator_id']}:LIC:{rec['parcel_id']}"))

    append_audit(conn, actor_id, "INGEST_ACCEPTED", "Parcel", rec["parcel_id"],
                 "Success", rec["operator_id"], f"Normalized from {source_format} (licence={lic_status})")
    conn.commit()
    return {"status": "accepted", "parcel_id": rec["parcel_id"], "licence_status": lic_status, "normalized": rec}


def sync_mock_licence(
    conn: sqlite3.Connection,
    operator_id: str,
    simulate_outage: bool = False,
) -> dict[str, Any]:
    """Mock MACRA licensing connector preserving authoritative source & marking stale if down (P2-17, P3-13)."""
    if simulate_outage:
        conn.execute(
            "UPDATE licences SET data_freshness = 'Unverified (sync failed)' WHERE operator_id = ?",
            (operator_id,),
        )
        append_audit(conn, "LICENCE_CONNECTOR", "LICENCE_SYNC_FAILED", "Operator", operator_id,
                     "Failed", operator_id, "Marked unverified — does NOT assume unlicensed operation")
        conn.commit()
        return {"status": "unverified", "operator_id": operator_id, "note": "Authoritative lookup failed"}

    ts = now_iso()
    conn.execute(
        "UPDATE licences SET last_successful_sync = ?, data_freshness = 'Current' WHERE operator_id = ?",
        (ts, operator_id),
    )
    append_audit(conn, "LICENCE_CONNECTOR", "LICENCE_SYNC_OK", "Operator", operator_id,
                 "Success", operator_id, "Refreshed snapshot from mock MACRA licensing system")
    conn.commit()
    return {"status": "synced", "operator_id": operator_id, "last_successful_sync": ts}
