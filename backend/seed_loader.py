"""Deterministic loader for MACRA's DPCRIS_DUMMY_DATA.xlsx into SQLite."""
from __future__ import annotations

import datetime as dt
import hashlib
import secrets
import json
import sqlite3
from pathlib import Path
from typing import Any

import openpyxl


def _iso(val: Any) -> str | None:
    if val is None:
        return None
    if isinstance(val, dt.datetime):
        return val.isoformat(sep=" ")
    if isinstance(val, dt.date):
        return val.isoformat()
    return str(val).strip()


def _load_sheet_rows(wb: openpyxl.Workbook, sheet_name: str) -> list[dict[str, Any]]:
    ws = wb[sheet_name]
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        return []
    headers = [str(h).strip() if h is not None else "" for h in rows[0]]
    out: list[dict[str, Any]] = []
    for r in rows[1:]:
        if all(c is None for c in r):
            continue
        out.append({headers[i]: r[i] for i in range(min(len(headers), len(r))) if headers[i]})
    return out


def init_db(db_path: str | Path, schema_path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    with open(schema_path, "r", encoding="utf-8") as f:
        conn.executescript(f.read())
    return conn


def seed_from_excel(conn: sqlite3.Connection, xlsx_path: str | Path) -> dict[str, int]:
    wb = openpyxl.load_workbook(str(xlsx_path), read_only=True, data_only=True)
    counts: dict[str, int] = {}

    def insert_many(table: str, cols: list[str], rows: list[tuple[Any, ...]]) -> None:
        placeholders = ",".join("?" for _ in cols)
        col_sql = ",".join(cols)
        conn.executemany(
            f"INSERT OR IGNORE INTO {table} ({col_sql}) VALUES ({placeholders})",
            rows,
        )
        counts[table] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    # Operators
    op_rows = [
        (r["operator_id"], r["operator_name"], r["licensing_operator_id"],
         r["category"], r.get("head_office_district"), r.get("email"),
         r.get("phone_token"), r.get("data_class") or "Synthetic")
        for r in _load_sheet_rows(wb, "Operators")
    ]
    insert_many("operators", [
        "operator_id", "operator_name", "licensing_operator_id", "category",
        "head_office_district", "email", "phone_token", "data_class"
    ], op_rows)

    # Branches
    br_rows = [
        (r["branch_id"], r["operator_id"], r["district"], r["branch_name"], r.get("status") or "Active")
        for r in _load_sheet_rows(wb, "Branches")
    ]
    insert_many("branches", ["branch_id", "operator_id", "district", "branch_name", "status"], br_rows)

    # Users (no hardcoded plaintext secrets; store synthetic SHA-256 token digests)
    usr_rows = []
    for r in _load_sheet_rows(wb, "Users"):
        uid = r["user_id"]
        role = r["role"]
        api_key_hash = hashlib.sha256(secrets.token_urlsafe(32).encode()).hexdigest() if r.get("account_status", "Active") == "Active" else None
        usr_rows.append((
            uid, r.get("operator_id"), r.get("branch_id"), r["display_name"],
            role, r.get("account_status") or "Active", 1 if r.get("mfa_enabled") else 0, api_key_hash
        ))
    insert_many("users", [
        "user_id", "operator_id", "branch_id", "display_name",
        "role", "account_status", "mfa_enabled", "api_key_hash"
    ], usr_rows)

    # Licences
    lic_rows = [
        (r["licence_id"], r["operator_id"], r["source_operator_id"], r["licence_category"],
         _iso(r["valid_from"]), _iso(r["valid_until"]), r["licence_status"], r["renewal_status"],
         r.get("conditions"), r["authoritative_source"], _iso(r.get("last_successful_sync")),
         r.get("data_freshness") or "Current")
        for r in _load_sheet_rows(wb, "Licences")
    ]
    insert_many("licences", [
        "licence_id", "operator_id", "source_operator_id", "licence_category",
        "valid_from", "valid_until", "licence_status", "renewal_status",
        "conditions", "authoritative_source", "last_successful_sync", "data_freshness"
    ], lic_rows)

    # Rules
    rule_rows = [
        (r["rule_id"], r["rule_area"], r["definition"], float(r["value"]), r["unit"], str(r["version"]))
        for r in _load_sheet_rows(wb, "Rules")
    ]
    insert_many("rules", ["rule_id", "rule_area", "definition", "value", "unit", "version"], rule_rows)

    # Tariffs
    tar_rows = [
        (r["tariff_id"], r["operator_id"], r["service_type"], r["route_class"],
         float(r["weight_min_exclusive_kg"]), float(r["weight_max_inclusive_kg"]),
         _iso(r["effective_from"]), _iso(r.get("effective_to")),
         float(r["approved_charge_mwk"]), r.get("currency") or "MWK",
         r["approval_status"], int(r.get("version") or 1))
        for r in _load_sheet_rows(wb, "Tariffs")
    ]
    insert_many("tariffs", [
        "tariff_id", "operator_id", "service_type", "route_class",
        "weight_min_exclusive_kg", "weight_max_inclusive_kg",
        "effective_from", "effective_to", "approved_charge_mwk",
        "currency", "approval_status", "version"
    ], tar_rows)

    # Service_Standards
    std_rows = [
        (r["standard_id"], r["service_type"], r["route_class"],
         float(r["target_hours"]), _iso(r["effective_from"]), str(r["version"]))
        for r in _load_sheet_rows(wb, "Service_Standards")
    ]
    insert_many("service_standards", [
        "standard_id", "service_type", "route_class", "target_hours", "effective_from", "version"
    ], std_rows)

    # Contacts
    con_rows = [
        (r["contact_id"], r["name"], r.get("phone_token"), r.get("email"),
         r.get("whatsapp_token"), r.get("address"), r.get("role"))
        for r in _load_sheet_rows(wb, "Contacts")
    ]
    insert_many("contacts", [
        "contact_id", "name", "phone_token", "email", "whatsapp_token", "address", "role"
    ], con_rows)

    # Parcels
    pcl_rows = [
        (r["parcel_id"], r["operator_id"], r.get("agent_user_id"), r.get("branch_id"),
         r["service_type"], r["origin_district"], r["destination_district"],
         _iso(r["registered_at"]), float(r["actual_weight_kg"]), float(r["chargeable_weight_kg"]),
         int(r.get("pieces") or 1), r.get("sender_contact_id"), r.get("receiver_contact_id"),
         r.get("tariff_id"), float(r["charge_mwk"]), None, None, None, "Registered",
         "SEED_EXCEL", f"seed:{r['parcel_id']}")
        for r in _load_sheet_rows(wb, "Parcels")
    ]
    insert_many("parcels", [
        "parcel_id", "operator_id", "agent_user_id", "branch_id", "service_type",
        "origin_district", "destination_district", "registered_at", "actual_weight_kg",
        "chargeable_weight_kg", "pieces", "sender_contact_id", "receiver_contact_id",
        "tariff_id", "charge_mwk", "expected_charge_mwk", "tariff_variance_mwk",
        "promised_delivery_at", "current_status", "source_format", "idempotency_key"
    ], pcl_rows)

    # Consents
    cns_rows = [
        (r["consent_id"], r["contact_id"], r.get("parcel_id"), 1 if r.get("consented") else 0,
         r["purpose"], r.get("preferred_channel"), _iso(r["recorded_at"]), _iso(r.get("withdrawn_at")))
        for r in _load_sheet_rows(wb, "Consents")
    ]
    insert_many("consents", [
        "consent_id", "contact_id", "parcel_id", "consented",
        "purpose", "preferred_channel", "recorded_at", "withdrawn_at"
    ], cns_rows)

    # Parcel_Events
    evt_rows = [
        (r["event_id"], r["parcel_id"], r["operator_id"], r["status"],
         _iso(r["occurred_at"]), r.get("user_id"), r.get("district"),
         r.get("collector_name"), r.get("reason"), r["source"],
         _iso(r["received_at"]), r["idempotency_key"])
        for r in _load_sheet_rows(wb, "Parcel_Events")
    ]
    insert_many("parcel_events", [
        "event_id", "parcel_id", "operator_id", "status", "occurred_at",
        "user_id", "district", "collector_name", "reason", "source",
        "received_at", "idempotency_key"
    ], evt_rows)

    # Update each parcel's current_status from its latest event
    conn.execute("""
        UPDATE parcels SET current_status = (
            SELECT pe.status FROM parcel_events pe
            WHERE pe.parcel_id = parcels.parcel_id
            ORDER BY pe.occurred_at DESC, pe.event_id DESC LIMIT 1
        ) WHERE EXISTS (
            SELECT 1 FROM parcel_events pe WHERE pe.parcel_id = parcels.parcel_id
        )
    """)

    # Fee_Assessments, Fee_Payments, Revenue_Declarations
    insert_many("fee_assessments", [
        "assessment_id", "operator_id", "licence_id", "period", "fee_type",
        "assessment_base_mwk", "illustrative_rate", "assessed_mwk",
        "due_at", "authoritative_source", "external_reference"
    ], [
        (r["assessment_id"], r["operator_id"], r.get("licence_id"), r["period"], r["fee_type"],
         float(r["assessment_base_mwk"]), float(r["illustrative_rate"]), float(r["assessed_mwk"]),
         _iso(r.get("due_at")), r.get("authoritative_source"), r.get("external_reference"))
        for r in _load_sheet_rows(wb, "Fee_Assessments")
    ])

    insert_many("fee_payments", [
        "payment_id", "assessment_id", "operator_id", "paid_at", "amount_mwk",
        "currency", "receipt_reference", "source"
    ], [
        (r["payment_id"], r["assessment_id"], r["operator_id"], _iso(r["paid_at"]),
         float(r["amount_mwk"]), r.get("currency") or "MWK",
         r.get("receipt_reference"), r.get("source"))
        for r in _load_sheet_rows(wb, "Fee_Payments")
    ])

    insert_many("revenue_declarations", [
        "declaration_id", "operator_id", "period", "declared_parcels",
        "declared_revenue_mwk", "submitted_at", "source"
    ], [
        (r["declaration_id"], r["operator_id"], r["period"], int(r["declared_parcels"]),
         float(r["declared_revenue_mwk"]), _iso(r.get("submitted_at")), r.get("source"))
        for r in _load_sheet_rows(wb, "Revenue_Declarations")
    ])

    # Complaints & Satisfaction
    insert_many("complaints", [
        "complaint_id", "operator_id", "parcel_id", "contact_id", "category",
        "received_at", "response_due_at", "status", "assigned_officer",
        "closed_at", "resolution", "escalation_level", "evidence_reference"
    ], [
        (r["complaint_id"], r["operator_id"], r.get("parcel_id"), r.get("contact_id"),
         r["category"], _iso(r["received_at"]), _iso(r.get("response_due_at")),
         r["status"], r.get("assigned_officer"), _iso(r.get("closed_at")),
         r.get("resolution"), r.get("escalation_level"), r.get("evidence_reference"))
        for r in _load_sheet_rows(wb, "Complaints")
    ])

    insert_many("satisfaction", [
        "survey_id", "operator_id", "parcel_id", "complaint_id", "contact_id",
        "survey_type", "submitted_at", "rating_1_to_5", "feedback"
    ], [
        (r["survey_id"], r["operator_id"], r.get("parcel_id"), r.get("complaint_id"),
         r.get("contact_id"), r["survey_type"], _iso(r["submitted_at"]),
         int(r["rating_1_to_5"]), r.get("feedback"))
        for r in _load_sheet_rows(wb, "Satisfaction")
    ])

    # Seed hash-chained Audit_Log entries from Excel
    prev = "0" * 64
    for r in _load_sheet_rows(wb, "Audit_Log"):
        payload = json.dumps({
            "audit_id": r["audit_id"],
            "actor_id": r["actor_id"],
            "operator_id": r.get("operator_id"),
            "action": r["action"],
            "entity_type": r["entity_type"],
            "entity_id": r["entity_id"],
            "occurred_at": _iso(r["occurred_at"]),
            "outcome": r["outcome"],
            "reason": r.get("reason"),
        }, sort_keys=True, separators=(",", ":"))
        entry_hash = hashlib.sha256(f"{prev}|{payload}".encode("utf-8")).hexdigest()
        conn.execute("""
            INSERT OR IGNORE INTO audit_log
            (audit_id, actor_id, operator_id, action, entity_type, entity_id,
             occurred_at, outcome, reason, prev_hash, entry_hash)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)
        """, (
            r["audit_id"], r["actor_id"], r.get("operator_id"), r["action"],
            r["entity_type"], r["entity_id"], _iso(r["occurred_at"]),
            r["outcome"], r.get("reason"), prev, entry_hash
        ))
        prev = entry_hash
    counts["audit_log"] = conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]

    conn.commit()
    return counts


if __name__ == "__main__":
    base = Path(__file__).resolve().parent
    db = base / "dpcris.db"
    xlsx = Path("/working_dir/c_2e53dc653cc14f16/user_uploaded_files/ttl=63d/user_uploaded/DPCRIS_DUMMY_DATA.xlsx")
    connection = init_db(db, base / "schema.sql")
    summary = seed_from_excel(connection, xlsx)
    print("Seeded DPCRIS database:", json.dumps(summary, indent=2))
