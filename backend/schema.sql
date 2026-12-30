-- DPCRIS Uniform Core Schema (Aligned with MACRA DPCRIS_DUMMY_DATA.xlsx & TOR v1)
PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS operators (
    operator_id TEXT PRIMARY KEY,
    operator_name TEXT NOT NULL,
    licensing_operator_id TEXT UNIQUE NOT NULL,
    category TEXT NOT NULL,
    head_office_district TEXT,
    email TEXT,
    phone_token TEXT,
    data_class TEXT NOT NULL DEFAULT 'Synthetic'
);

CREATE TABLE IF NOT EXISTS branches (
    branch_id TEXT PRIMARY KEY,
    operator_id TEXT NOT NULL REFERENCES operators(operator_id),
    district TEXT NOT NULL,
    branch_name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'Active'
);

CREATE TABLE IF NOT EXISTS users (
    user_id TEXT PRIMARY KEY,
    operator_id TEXT REFERENCES operators(operator_id),
    branch_id TEXT REFERENCES branches(branch_id),
    display_name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN (
        'MACRA administrator', 'MACRA officer',
        'Operator administrator', 'Operator agent', 'Operator staff',
        'Customer'
    )),
    account_status TEXT NOT NULL DEFAULT 'Active',
    mfa_enabled INTEGER NOT NULL DEFAULT 0,
    api_key_hash TEXT
);

CREATE TABLE IF NOT EXISTS licences (
    licence_id TEXT PRIMARY KEY,
    operator_id TEXT NOT NULL REFERENCES operators(operator_id),
    source_operator_id TEXT NOT NULL,
    licence_category TEXT NOT NULL,
    valid_from TEXT NOT NULL,
    valid_until TEXT NOT NULL,
    licence_status TEXT NOT NULL,
    renewal_status TEXT NOT NULL,
    conditions TEXT,
    authoritative_source TEXT NOT NULL,
    last_successful_sync TEXT,
    data_freshness TEXT NOT NULL DEFAULT 'Current'
);

CREATE TABLE IF NOT EXISTS rules (
    rule_id TEXT PRIMARY KEY,
    rule_area TEXT NOT NULL,
    definition TEXT NOT NULL,
    value REAL NOT NULL,
    unit TEXT NOT NULL,
    version TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tariffs (
    tariff_id TEXT PRIMARY KEY,
    operator_id TEXT NOT NULL REFERENCES operators(operator_id),
    service_type TEXT NOT NULL,
    route_class TEXT NOT NULL,
    weight_min_exclusive_kg REAL NOT NULL,
    weight_max_inclusive_kg REAL NOT NULL,
    effective_from TEXT NOT NULL,
    effective_to TEXT,
    approved_charge_mwk REAL NOT NULL,
    currency TEXT NOT NULL DEFAULT 'MWK',
    approval_status TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS service_standards (
    standard_id TEXT PRIMARY KEY,
    service_type TEXT NOT NULL,
    route_class TEXT NOT NULL,
    target_hours REAL NOT NULL,
    effective_from TEXT NOT NULL,
    version TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS contacts (
    contact_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    phone_token TEXT,
    email TEXT,
    whatsapp_token TEXT,
    address TEXT,
    role TEXT
);

CREATE TABLE IF NOT EXISTS consents (
    consent_id TEXT PRIMARY KEY,
    contact_id TEXT NOT NULL REFERENCES contacts(contact_id),
    parcel_id TEXT,
    consented INTEGER NOT NULL,
    purpose TEXT NOT NULL,
    preferred_channel TEXT,
    recorded_at TEXT NOT NULL,
    withdrawn_at TEXT
);

CREATE TABLE IF NOT EXISTS parcels (
    parcel_id TEXT PRIMARY KEY,
    operator_id TEXT NOT NULL REFERENCES operators(operator_id),
    agent_user_id TEXT,
    branch_id TEXT,
    service_type TEXT NOT NULL,
    origin_district TEXT NOT NULL,
    destination_district TEXT NOT NULL,
    registered_at TEXT NOT NULL,
    actual_weight_kg REAL NOT NULL CHECK (actual_weight_kg > 0),
    chargeable_weight_kg REAL NOT NULL CHECK (chargeable_weight_kg > 0),
    pieces INTEGER NOT NULL DEFAULT 1,
    sender_contact_id TEXT,
    receiver_contact_id TEXT,
    tariff_id TEXT,
    charge_mwk REAL NOT NULL,
    expected_charge_mwk REAL,
    tariff_variance_mwk REAL,
    promised_delivery_at TEXT,
    current_status TEXT NOT NULL DEFAULT 'Registered',
    source_format TEXT NOT NULL DEFAULT 'DPCRIS_CORE',
    idempotency_key TEXT UNIQUE
);

CREATE TABLE IF NOT EXISTS parcel_events (
    event_id TEXT PRIMARY KEY,
    parcel_id TEXT NOT NULL REFERENCES parcels(parcel_id),
    operator_id TEXT NOT NULL REFERENCES operators(operator_id),
    status TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    user_id TEXT,
    district TEXT,
    collector_name TEXT,
    reason TEXT,
    source TEXT NOT NULL,
    received_at TEXT NOT NULL,
    idempotency_key TEXT UNIQUE NOT NULL
);

CREATE TABLE IF NOT EXISTS notifications (
    notification_id TEXT PRIMARY KEY,
    operator_id TEXT NOT NULL,
    parcel_id TEXT,
    complaint_id TEXT,
    event_type TEXT NOT NULL,
    recipient_id TEXT NOT NULL,
    channel TEXT NOT NULL,
    created_at TEXT NOT NULL,
    delivery_status TEXT NOT NULL,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    deduplication_key TEXT UNIQUE NOT NULL,
    consent_id TEXT
);

CREATE TABLE IF NOT EXISTS traces (
    trace_id TEXT PRIMARY KEY,
    parcel_id TEXT NOT NULL REFERENCES parcels(parcel_id),
    operator_id TEXT NOT NULL,
    opened_at TEXT NOT NULL,
    initiator TEXT NOT NULL CHECK (initiator IN ('AI', 'Officer')),
    status TEXT NOT NULL DEFAULT 'Open',
    channel TEXT NOT NULL,
    request_text TEXT NOT NULL,
    closed_at TEXT,
    human_override INTEGER NOT NULL DEFAULT 0,
    override_reason TEXT,
    trigger_rule TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS fee_assessments (
    assessment_id TEXT PRIMARY KEY,
    operator_id TEXT NOT NULL,
    licence_id TEXT,
    period TEXT NOT NULL,
    fee_type TEXT NOT NULL,
    assessment_base_mwk REAL NOT NULL,
    illustrative_rate REAL NOT NULL,
    assessed_mwk REAL NOT NULL,
    due_at TEXT,
    authoritative_source TEXT,
    external_reference TEXT
);

CREATE TABLE IF NOT EXISTS fee_payments (
    payment_id TEXT PRIMARY KEY,
    assessment_id TEXT NOT NULL,
    operator_id TEXT NOT NULL,
    paid_at TEXT NOT NULL,
    amount_mwk REAL NOT NULL,
    currency TEXT NOT NULL DEFAULT 'MWK',
    receipt_reference TEXT,
    source TEXT
);

CREATE TABLE IF NOT EXISTS revenue_declarations (
    declaration_id TEXT PRIMARY KEY,
    operator_id TEXT NOT NULL,
    period TEXT NOT NULL,
    declared_parcels INTEGER NOT NULL,
    declared_revenue_mwk REAL NOT NULL,
    submitted_at TEXT,
    source TEXT
);

CREATE TABLE IF NOT EXISTS complaints (
    complaint_id TEXT PRIMARY KEY,
    operator_id TEXT NOT NULL,
    parcel_id TEXT,
    contact_id TEXT,
    category TEXT NOT NULL,
    received_at TEXT NOT NULL,
    response_due_at TEXT,
    status TEXT NOT NULL,
    assigned_officer TEXT,
    closed_at TEXT,
    resolution TEXT,
    escalation_level TEXT,
    evidence_reference TEXT
);

CREATE TABLE IF NOT EXISTS satisfaction (
    survey_id TEXT PRIMARY KEY,
    operator_id TEXT NOT NULL,
    parcel_id TEXT,
    complaint_id TEXT,
    contact_id TEXT,
    survey_type TEXT NOT NULL,
    submitted_at TEXT NOT NULL,
    rating_1_to_5 INTEGER NOT NULL CHECK (rating_1_to_5 BETWEEN 1 AND 5),
    feedback TEXT
);

CREATE TABLE IF NOT EXISTS alerts (
    alert_id TEXT PRIMARY KEY,
    operator_id TEXT NOT NULL,
    parcel_id TEXT,
    complaint_id TEXT,
    alert_type TEXT NOT NULL,
    severity TEXT NOT NULL,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'Open',
    owner_user_id TEXT,
    acknowledgement_due_at TEXT,
    acknowledged_at TEXT,
    recommended_action TEXT,
    dedup_key TEXT UNIQUE
);

CREATE TABLE IF NOT EXISTS exceptions (
    exception_id TEXT PRIMARY KEY,
    operator_id TEXT NOT NULL,
    parcel_id TEXT,
    exception_type TEXT NOT NULL,
    variance REAL,
    unit TEXT,
    status TEXT NOT NULL DEFAULT 'Open',
    owner_user_id TEXT,
    detected_at TEXT NOT NULL,
    rule_id TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS rejected_inputs (
    input_id TEXT PRIMARY KEY,
    operator_id TEXT,
    scenario TEXT,
    parcel_reference TEXT,
    submitted_weight REAL,
    error_code TEXT NOT NULL,
    reason TEXT NOT NULL,
    received_at TEXT NOT NULL
);

-- Immutable SHA-256 Hash-Chained Audit Log (P2-11, X-04)
CREATE TABLE IF NOT EXISTS audit_log (
    seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
    audit_id TEXT UNIQUE NOT NULL,
    actor_id TEXT NOT NULL,
    operator_id TEXT,
    action TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    outcome TEXT NOT NULL,
    reason TEXT,
    prev_hash TEXT NOT NULL,
    entry_hash TEXT NOT NULL
);

CREATE TRIGGER IF NOT EXISTS trg_audit_no_update
BEFORE UPDATE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'audit_log is immutable: UPDATE forbidden');
END;

CREATE TRIGGER IF NOT EXISTS trg_audit_no_delete
BEFORE DELETE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'audit_log is immutable: DELETE forbidden');
END;

CREATE TABLE IF NOT EXISTS idempotency_cache (
    idempotency_key TEXT PRIMARY KEY,
    request_hash TEXT NOT NULL,
    status_code INTEGER NOT NULL,
    response_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
