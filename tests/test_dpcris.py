"""Automated verification suite for DPCRIS against MACRA TOR criteria & DPCRIS_DUMMY_DATA.xlsx."""
from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "backend"))

from bridge import ingest_parcel_record, sync_mock_licence
from chatbot import query_parcel_chatbot
from engine import (
    authorize_operator_access,
    evaluate_parcel_compliance,
    override_trace_or_alert,
    reconcile_operator_revenue,
    record_parcel_event,
    verify_audit_chain,
)
from seed_loader import init_db, seed_from_excel

XLSX = Path("/working_dir/c_2e53dc653cc14f16/user_uploaded_files/ttl=63d/user_uploaded/DPCRIS_DUMMY_DATA.xlsx")


class DPCRISTestSuite(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.tmp.close()
        self.conn = init_db(self.tmp.name, REPO / "backend" / "schema.sql")
        self.counts = seed_from_excel(self.conn, XLSX)

    def tearDown(self) -> None:
        self.conn.close()
        Path(self.tmp.name).unlink(missing_ok=True)

    def test_01_seed_loads_macra_dummy_dataset(self) -> None:
        self.assertEqual(self.counts["operators"], 6)
        self.assertGreaterEqual(self.counts["parcels"], 60)
        self.assertGreater(self.counts["audit_log"], 0)
        self.assertTrue(verify_audit_chain(self.conn)["valid"])

    def test_02_acl001_acl002_multi_tenant_isolation(self) -> None:
        # ACL001: USR0001 (OP0001) denied OP0002 parcel
        self.assertFalse(authorize_operator_access(self.conn, "USR0001", "OP0002", "Read parcel"))
        # Same operator allowed
        self.assertTrue(authorize_operator_access(self.conn, "USR0001", "OP0001", "Read parcel"))
        # Ensure MACRA officer exists for ACL002 check (seed adds OFF001 if absent)
        self.conn.execute(
            "INSERT OR IGNORE INTO users (user_id, display_name, role, account_status, mfa_enabled) VALUES ('OFF001','MACRA Officer 1','MACRA officer','Active',1)"
        )
        self.assertTrue(authorize_operator_access(self.conn, "OFF001", "OP0002", "Read parcel"))

    def test_03_t01_minor_delay_auto_trace_and_override(self) -> None:
        # P0001: 48h Standard exceeded by ~2h -> Minor delay -> AI auto-trace
        res = evaluate_parcel_compliance(self.conn, "P0001", as_of_ts="2026-11-17 08:00:00")
        self.assertEqual(res["delay_state"], "Minor delay")
        self.assertTrue(any(a.startswith("AUTO_TRACE:") for a in res["actions_triggered"]))
        trace_id = [a.split(":")[1] for a in res["actions_triggered"] if a.startswith("AUTO_TRACE:")][0]
        ovr = override_trace_or_alert(self.conn, "OFF001", trace_id, "Verified courier weather delay")
        self.assertEqual(ovr["status"], "Overridden")

    def test_04_t02_serious_delay_officer_alert(self) -> None:
        # P0002: 48h Standard exceeded by 12h -> Serious delay -> Officer alert
        res = evaluate_parcel_compliance(self.conn, "P0002", as_of_ts="2026-11-17 08:00:00")
        self.assertEqual(res["delay_state"], "Serious delay")
        self.assertTrue(any(a.startswith("OFFICER_ALERT:") for a in res["actions_triggered"]))

    def test_05_idempotent_event_and_monotonic_status(self) -> None:
        r1 = record_parcel_event(
            self.conn, "P0001", "OP0001", "Arrived at collection point",
            "2026-11-17 09:00:00", "IDEMP-TEST-001", "USR0001", "Mzuzu"
        )
        r2 = record_parcel_event(
            self.conn, "P0001", "OP0001", "Arrived at collection point",
            "2026-11-17 09:00:00", "IDEMP-TEST-001", "USR0001", "Mzuzu"
        )
        self.assertEqual(r1["status"], "accepted")
        self.assertEqual(r2["status"], "duplicate_ignored")
        # Both sender and receiver notifications created once
        self.assertEqual(len(r1["notifications"]), 2)
        # Re-sending older status does NOT regress current_status
        record_parcel_event(
            self.conn, "P0001", "OP0001", "Dispatched",
            "2026-11-15 07:05:00", "IDEMP-OLD-002", "USR0001", "Lilongwe"
        )
        cur = self.conn.execute("SELECT current_status FROM parcels WHERE parcel_id='P0001'").fetchone()[0]
        self.assertEqual(cur, "Arrived at collection point")

    def test_06_consent_suppression(self) -> None:
        # P0009 contacts have no consent in Excel
        r = record_parcel_event(
            self.conn, "P0009", "OP0003", "Arrived at collection point",
            "2026-11-18 10:00:00", "IDEMP-CONSENT-009", "USR0005", "Blantyre"
        )
        for n in r["notifications"]:
            if n.get("status") != "duplicate_suppressed":
                self.assertEqual(n["status"], "Suppressed - no consent")

    def test_07_format_a_and_b_normalization_parity(self) -> None:
        ra = ingest_parcel_record(self.conn, {
            "consignment_no": "P-FMT-A-1", "operator_code": "OP0001",
            "booking_timestamp": "2026-11-20 08:00:00", "weight_kg": 2.5,
            "service_name": "Standard", "origin": "Lilongwe", "destination": "Zomba",
            "charge_mwk": 5500, "delivery_status": "Registered"
        }, "Operator_Format_A")
        rb = ingest_parcel_record(self.conn, {
            "waybill": "P-FMT-B-1", "tenant_ref": "OP0002",
            "created_at": "2026-11-20 08:00:00", "mass_grams": 2500,
            "product_code": "STD", "from_district": "Lilongwe", "to_district": "Zomba",
            "amount_paid": 5500, "state": "Registered"
        }, "Operator_Format_B")
        self.assertEqual(ra["status"], "accepted")
        self.assertEqual(rb["status"], "accepted")
        self.assertEqual(ra["normalized"]["actual_weight_kg"], rb["normalized"]["actual_weight_kg"])
        self.assertEqual(ra["normalized"]["service_type"], rb["normalized"]["service_type"])

    def test_08_bad001_bad002_rejected_gracefully(self) -> None:
        bad1 = ingest_parcel_record(self.conn, {
            "consignment_no": None, "operator_code": "OP0001", "weight_kg": 1,
            "origin": "Lilongwe", "destination": "Mzuzu", "charge_mwk": 5000
        }, "Operator_Format_A")
        bad2 = ingest_parcel_record(self.conn, {
            "waybill": "P-BAD-02", "tenant_ref": "OP0002", "mass_grams": -2000,
            "from_district": "Blantyre", "to_district": "Zomba", "amount_paid": 5000
        }, "Operator_Format_B")
        self.assertEqual(bad1["error_code"], "REQUIRED_PARCEL_ID")
        self.assertEqual(bad2["error_code"], "INVALID_WEIGHT")
        rej_cnt = self.conn.execute("SELECT COUNT(*) FROM rejected_inputs").fetchone()[0]
        self.assertEqual(rej_cnt, 2)

    def test_09_mock_licence_sync_and_outage_handling(self) -> None:
        ok = sync_mock_licence(self.conn, "OP0001", simulate_outage=False)
        self.assertEqual(ok["status"], "synced")
        fail = sync_mock_licence(self.conn, "OP0001", simulate_outage=True)
        self.assertEqual(fail["status"], "unverified")
        fresh = self.conn.execute("SELECT data_freshness FROM licences WHERE operator_id='OP0001'").fetchone()[0]
        self.assertIn("Unverified", fresh)

    def test_10_chatbot_auth_gate_cross_parcel_block_and_chichewa(self) -> None:
        # Unverified -> blocked
        unauth = query_parcel_chatbot(self.conn, "P0001", None, False, "Where is my parcel?", "en")
        self.assertFalse(unauth["allowed"])
        # Verified for P0001 asking for P0002 -> blocked
        cross = query_parcel_chatbot(self.conn, "P0002", "P0001", True, "Show P0002", "ny")
        self.assertFalse(cross["allowed"])
        self.assertEqual(cross["reason"], "CROSS_PARCEL_DENIED")
        # Verified for P0001 asking in Chichewa -> allowed, masked phone
        ok_ny = query_parcel_chatbot(self.conn, "P0001", "P0001", True, "Katundu wanga ali kuti?", "ny")
        self.assertTrue(ok_ny["allowed"])
        self.assertIn("Katundu wanu P0001", ok_ny["reply"])
        self.assertTrue(ok_ny["data"]["sender_contact_masked"].startswith("***"))

    def test_11_revenue_reconciliation(self) -> None:
        rec = reconcile_operator_revenue(self.conn, "OP0001")
        self.assertEqual(rec["recorded_parcels"], 60)
        self.assertGreater(rec["recorded_revenue_mwk"], 0)

    def test_12_audit_log_immutability_and_hash_chain(self) -> None:
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("UPDATE audit_log SET action='TAMPERED' WHERE seq_id=1")
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("DELETE FROM audit_log WHERE seq_id=1")
        chain = verify_audit_chain(self.conn)
        self.assertTrue(chain["valid"])
        self.assertGreaterEqual(chain["checked_rows"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
