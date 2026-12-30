# DPCRIS — Digital Postal & Courier Regulatory Information System (Starter Build)

Aligned with **MACRA 2026 Build Digital Innovation Challenge** (`MACRA/ICT4D/DPCRIS/2026/12/01`), `DCPRIS_COMPREHENSIVE_TERMS_OF_REFERENCE.pdf`, and `DPCRIS_DUMMY_DATA.xlsx`.

## Structure
- `backend/schema.sql` — Normalized multi-tenant database schema + immutable SHA-256 hash-chained `audit_log` triggers.
- `backend/seed_loader.py` — Loads MACRA's synthetic `DPCRIS_DUMMY_DATA.xlsx` cleanly into SQLite.
- `backend/engine.py` — Layer 2 Core Engine (RBAC/tenant isolation, effective-dated tariffs, SLA delays, auto-trace `T01`, officer alert `T02`, human override, consent notifications, revenue reconciliation).
- `backend/bridge.py` — Layer 3 Integration Bridge (`Operator_Format_A` & `Operator_Format_B` normalization, `BAD001`/`BAD002` validation, mock licensing sync & outage handling).
- `backend/chatbot.py` — Layer 4 identity-verified English + Chichewa chatbot (masked contact data, zero cross-parcel leaks).
- `backend/api.py` — FastAPI `/v1` server with automatic OpenAPI docs (`/docs`) and `Idempotency-Key` support.
- `tests/test_dpcris.py` — 12 automated verification tests mapped directly to TOR requirements.

## Quick Run
```bash
python3 backend/seed_loader.py
python3 -m unittest discover -s tests -v
uvicorn backend.api:app --reload --port 8000
```
Open `http://localhost:8000/docs` for interactive OpenAPI testing.
