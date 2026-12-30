"""DPCRIS Unified REST API (FastAPI /v1) — Hardened Multi-Tenant Hub for Layers 1–5."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import sqlite3
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from bridge import ingest_parcel_record, sync_mock_licence
from chatbot import query_parcel_chatbot
from engine import (
    authorize_operator_access,
    evaluate_parcel_compliance,
    now_iso,
    override_trace_or_alert,
    reconcile_operator_revenue,
    record_parcel_event,
    verify_audit_chain,
)
from seed_loader import init_db, seed_from_excel

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "dpcris.db"
SCHEMA_PATH = BASE_DIR / "schema.sql"
DEFAULT_XLSX = Path("/working_dir/c_2e53dc653cc14f16/user_uploaded_files/ttl=63d/user_uploaded/DPCRIS_DUMMY_DATA.xlsx")
MACRA_ROLES = {"MACRA administrator", "MACRA officer"}

app = FastAPI(
    title="MACRA DPCRIS API",
    version="1.1.0",
    description="Digital Postal and Courier Regulatory Information System — Hardened Multi-tenant API (Layers 1–5).",
)


def get_db() -> sqlite3.Connection:
    if not DB_PATH.exists():
        conn = init_db(DB_PATH, SCHEMA_PATH)
        if DEFAULT_XLSX.exists():
            seed_from_excel(conn, DEFAULT_XLSX)
        conn.close()
    conn = sqlite3.connect(str(DB_PATH), timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA busy_timeout=5000;")
    try:
        yield conn
    finally:
        conn.close()


def require_actor(
    x_api_key: str | None = Header(default=None),
    x_actor_id: str | None = Header(default=None),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    """Fail-closed authentication.

    Requires X-API-Key matched in constant time against users.api_key_hash.
    X-Actor-Id alone is rejected unless DPCRIS_ALLOW_INSECURE_DEV_HEADERS=1 is explicitly set.
    """
    if x_api_key:
        presented_hash = hashlib.sha256(x_api_key.encode()).hexdigest()
        rows = conn.execute(
            "SELECT user_id, operator_id, role, account_status, api_key_hash "
            "FROM users WHERE account_status = 'Active' AND api_key_hash IS NOT NULL"
        ).fetchall()
        for row in rows:
            if hmac.compare_digest(row["api_key_hash"], presented_hash):
                return dict(row)
        raise HTTPException(status_code=401, detail="Invalid API key")

    if os.getenv("DPCRIS_ALLOW_INSECURE_DEV_HEADERS") == "1" and x_actor_id:
        row = conn.execute(
            "SELECT user_id, operator_id, role, account_status FROM users WHERE user_id = ? AND account_status = 'Active'",
            (x_actor_id,),
        ).fetchone()
        if row:
            return dict(row)

    raise HTTPException(status_code=401, detail="Authentication required (provide valid X-API-Key)")


def require_macra_actor(actor: dict[str, Any] = Depends(require_actor)) -> dict[str, Any]:
    if actor["role"] not in MACRA_ROLES:
        raise HTTPException(status_code=403, detail="MACRA regulator privileges required")
    return actor


class EventIn(BaseModel):
    parcel_id: str
    operator_id: str
    status: str
    occurred_at: str = Field(default_factory=now_iso)
    idempotency_key: str
    user_id: str | None = None
    district: str | None = None
    collector_name: str | None = None


class IngestIn(BaseModel):
    source_format: str = Field(..., description="'Operator_Format_A' | 'Operator_Format_B' | 'DPCRIS_CORE'")
    record: dict[str, Any]


class ChatbotIn(BaseModel):
    requested_parcel_id: str
    verified_parcel_id: str | None = None
    verified_otp_ok: bool = False
    question: str
    lang: str = "en"


class OverrideIn(BaseModel):
    reason: str = Field(..., min_length=5, max_length=500)


@app.get("/v1/health")
def health(conn: sqlite3.Connection = Depends(get_db)) -> dict[str, Any]:
    """O(1) liveness/readiness check (O(N) audit verification lives on /v1/audit/verify)."""
    parcels = conn.execute("SELECT COUNT(*) FROM parcels").fetchone()[0]
    ops = conn.execute("SELECT COUNT(*) FROM operators").fetchone()[0]
    return {"status": "ok", "operators": ops, "parcels": parcels}


@app.get("/v1/parcels")
def list_parcels(
    operator_id: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    actor: dict[str, Any] = Depends(require_actor),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    actor_id = actor["user_id"]
    if operator_id and not authorize_operator_access(conn, actor_id, operator_id, "List parcels"):
        conn.commit()
        raise HTTPException(status_code=403, detail="Cross-tenant access denied (P2-03)")

    if actor["role"] in MACRA_ROLES:
        if operator_id:
            rows = conn.execute(
                "SELECT * FROM parcels WHERE operator_id = ? ORDER BY parcel_id LIMIT ? OFFSET ?",
                (operator_id, limit, offset),
            ).fetchall()
            total = conn.execute("SELECT COUNT(*) FROM parcels WHERE operator_id = ?", (operator_id,)).fetchone()[0]
        else:
            rows = conn.execute(
                "SELECT * FROM parcels ORDER BY parcel_id LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()
            total = conn.execute("SELECT COUNT(*) FROM parcels").fetchone()[0]
    else:
        rows = conn.execute(
            "SELECT * FROM parcels WHERE operator_id = ? ORDER BY parcel_id LIMIT ? OFFSET ?",
            (actor["operator_id"], limit, offset),
        ).fetchall()
        total = conn.execute("SELECT COUNT(*) FROM parcels WHERE operator_id = ?", (actor["operator_id"],)).fetchone()[0]

    return {
        "total": total,
        "count": len(rows),
        "limit": limit,
        "offset": offset,
        "items": [dict(r) for r in rows],
    }


@app.post("/v1/events")
def post_event(
    body: EventIn,
    actor: dict[str, Any] = Depends(require_actor),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    actor_id = actor["user_id"]
    if not authorize_operator_access(conn, actor_id, body.operator_id, "Record event"):
        conn.commit()
        raise HTTPException(status_code=403, detail="Not authorized for operator")
    return record_parcel_event(
        conn, body.parcel_id, body.operator_id, body.status,
        body.occurred_at, body.idempotency_key, actor_id,
        body.district, body.collector_name,
    )


@app.post("/v1/ingest")
def post_ingest(
    body: IngestIn,
    idempotency_key: str | None = Header(default=None),
    actor: dict[str, Any] = Depends(require_actor),
    conn: sqlite3.Connection = Depends(get_db),
) -> JSONResponse:
    target_op = (
        body.record.get("operator_code")
        or body.record.get("tenant_ref")
        or body.record.get("operator_id")
    )
    if target_op and not authorize_operator_access(conn, actor["user_id"], str(target_op), "Ingest parcel"):
        conn.commit()
        raise HTTPException(status_code=403, detail="Not authorized to ingest for this operator")

    req_hash = hashlib.sha256(json.dumps(body.model_dump(), sort_keys=True).encode()).hexdigest()

    if idempotency_key:
        conn.execute("BEGIN IMMEDIATE")
        cached = conn.execute(
            "SELECT request_hash, status_code, response_json FROM idempotency_cache WHERE idempotency_key = ?",
            (idempotency_key,),
        ).fetchone()
        if cached:
            conn.rollback()
            if cached["request_hash"] != req_hash:
                raise HTTPException(status_code=409, detail="Idempotency-Key reused with different payload")
            res = json.loads(cached["response_json"])
            res["idempotent_replay"] = True
            return JSONResponse(status_code=cached["status_code"], content=res)

    try:
        result = ingest_parcel_record(conn, body.record, body.source_format)
        status_code = 200 if result.get("status") == "accepted" else 422
        if idempotency_key:
            conn.execute(
                "INSERT OR IGNORE INTO idempotency_cache (idempotency_key, request_hash, status_code, response_json, created_at) "
                "VALUES (?,?,?,?,?)",
                (idempotency_key, req_hash, status_code, json.dumps(result), now_iso()),
            )
            conn.commit()
        return JSONResponse(status_code=status_code, content=result)
    except Exception:
        conn.rollback()
        raise


@app.post("/v1/compliance/evaluate/{parcel_id}")
def evaluate_parcel(
    parcel_id: str,
    as_of_ts: str | None = None,
    actor: dict[str, Any] = Depends(require_macra_actor),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    try:
        return evaluate_parcel_compliance(conn, parcel_id, as_of_ts=as_of_ts)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@app.post("/v1/licences/sync/{operator_id}")
def sync_licence(
    operator_id: str,
    simulate_outage: bool = False,
    actor: dict[str, Any] = Depends(require_macra_actor),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    return sync_mock_licence(conn, operator_id, simulate_outage=simulate_outage)


@app.get("/v1/regulator/reconciliation/{operator_id}")
def reconciliation(
    operator_id: str,
    actor: dict[str, Any] = Depends(require_actor),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    if not authorize_operator_access(conn, actor["user_id"], operator_id, "Revenue reconciliation"):
        conn.commit()
        raise HTTPException(status_code=403, detail="Unauthorized")
    return reconcile_operator_revenue(conn, operator_id)


@app.post("/v1/chatbot/query")
def chatbot_query(body: ChatbotIn, conn: sqlite3.Connection = Depends(get_db)) -> dict[str, Any]:
    return query_parcel_chatbot(
        conn, body.requested_parcel_id, body.verified_parcel_id,
        body.verified_otp_ok, body.question, body.lang,
    )


@app.post("/v1/traces/{trace_id}/override")
def trace_override(
    trace_id: str,
    body: OverrideIn,
    actor: dict[str, Any] = Depends(require_macra_actor),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    try:
        return override_trace_or_alert(conn, actor["user_id"], trace_id, body.reason)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@app.get("/v1/audit/verify")
def audit_verify(
    actor: dict[str, Any] = Depends(require_macra_actor),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    return verify_audit_chain(conn)
