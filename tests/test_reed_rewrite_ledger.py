"""Unit tests for M7 reed_rewrite_ledger hash-chain integrity and WAL audit persistence."""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from musical_reed_query.reed_rewrite_ledger import (
    EditionTransitionEvent,
    LedgerEntryKind,
    ReedRewriteLedgerService,
    RewriteLedgerRecord,
)


class TestReedRewriteLedger(unittest.TestCase):
    """Hash-chain audit, tamper detection, filtering, and atomic snapshot export tests."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.db_path = self.tmp_dir / "ledger.sqlite"
        self.ledger = ReedRewriteLedgerService(self.db_path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_append_and_verify_hash_chain(self) -> None:
        e1 = self.ledger.record_query_rewrite(
            RewriteLedgerRecord(
                query_id="Q-1",
                raw_query="Vandoren V12 3.5",
                edition_id="ed-1",
                config_hash="abc",
                top_target_sku="VAN-V12-BBC-3.5",
                blocked_lot_code=None,
                lot_blocked=False,
                is_ood=False,
                free_energy=-3.1,
                payload={"top": "VAN-V12-BBC-3.5"},
            )
        )
        e2 = self.ledger.record_edition_transition(
            EditionTransitionEvent(
                action="DEPLOY",
                edition_id="ed-2",
                version_num=2,
                config_hash="def",
                invalidated_caches={"mouthpiece_syngraph": 2},
            )
        )
        self.assertEqual(e2["prev_hash"], e1["entry_hash"])
        report = self.ledger.verify_integrity()
        self.assertTrue(report.valid)
        self.assertEqual(report.total_entries, 2)
        self.assertEqual(report.head_hash, e2["entry_hash"])

    def test_tamper_detection_catches_payload_modification(self) -> None:
        self.ledger.record_query_rewrite(
            RewriteLedgerRecord(
                query_id="Q-1",
                raw_query="Vandoren V12 3.5",
                edition_id="ed-1",
                config_hash="abc",
                top_target_sku="VAN-V12-BBC-3.5",
                blocked_lot_code=None,
                lot_blocked=False,
                is_ood=False,
                free_energy=-3.1,
                payload={"tamper_target": "original"},
            )
        )
        conn = sqlite3.connect(str(self.db_path))
        conn.execute(
            "UPDATE ledger_entries SET payload_json = ? WHERE seq_id = 1",
            (json.dumps({"tamper_target": "forged"}),),
        )
        conn.commit()
        conn.close()

        report = self.ledger.verify_integrity()
        self.assertFalse(report.valid)
        self.assertEqual(report.broken_seq_id, 1)

    def test_filter_entries_by_kind(self) -> None:
        self.ledger.record_query_rewrite(
            RewriteLedgerRecord("Q-1", "raw", "ed-1", "h1", "SKU-1", None, False, False, -2.5, {"q": 1})
        )
        self.ledger.record_edition_transition(
            EditionTransitionEvent("DEPLOY", "ed-2", 2, "h2", {"timbre_logit_scorer": 1})
        )
        q_only = self.ledger.recent_entries(kind=LedgerEntryKind.QUERY_REWRITE)
        ed_only = self.ledger.recent_entries(kind=LedgerEntryKind.EDITION_TRANSITION)
        self.assertEqual(len(q_only), 1)
        self.assertEqual(len(ed_only), 1)
        self.assertEqual(q_only[0]["kind"], "QUERY_REWRITE")

    def test_export_manifest_atomic_json(self) -> None:
        self.ledger.record_query_rewrite(
            RewriteLedgerRecord("Q-9", "Rico 2.5", "ed-1", "h1", "RIC-ORG-BBC-2.5", None, False, False, -2.1, {"ok": True})
        )
        out_path = self.tmp_dir / "exports" / "manifest.json"
        written = self.ledger.export_manifest(out_path)
        self.assertTrue(written.is_file())
        loaded = json.loads(written.read_text(encoding="utf-8"))
        self.assertTrue(loaded["verification"]["valid"])
        self.assertEqual(len(loaded["entries"]), 1)

    def test_empty_ledger_verifies_intact(self) -> None:
        report = self.ledger.verify_integrity()
        self.assertTrue(report.valid)
        self.assertEqual(report.total_entries, 0)

    def test_reopen_wal_store_preserves_chain(self) -> None:
        self.ledger.record_query_rewrite(
            RewriteLedgerRecord("Q-1", "V12", "ed-1", "h1", "SKU-1", None, False, False, -2.0, {"step": 1})
        )
        reopened = ReedRewriteLedgerService(self.db_path)
        reopened.record_query_rewrite(
            RewriteLedgerRecord("Q-2", "V21", "ed-1", "h1", "SKU-2", None, False, False, -2.2, {"step": 2})
        )
        report = reopened.verify_integrity()
        self.assertTrue(report.valid)
        self.assertEqual(report.total_entries, 2)


if __name__ == "__main__":
    unittest.main()
