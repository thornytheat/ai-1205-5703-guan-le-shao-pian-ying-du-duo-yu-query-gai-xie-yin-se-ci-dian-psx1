"""Acceptance tests for versioned inspection receipts, governed standalone calibration,
crash-recoverable audit reconciliation, batch edition pinning, and historical replay.

These tests mirror the seven reliability requirements of the reed batch inspection task:

1. every receipt names the dictionary edition AND calibration version used;
2. bundled calibration ships with dictionary releases (old orders stay reviewable);
3. online fine-tuning improves scores promptly and persists across restart;
4. the system adjudicates when a calibration may take effect independently;
5. an edition switch committed before an audit write interruption is recoverable;
6. a batch never mixes two dictionary editions during a concurrent release;
7. replaying an old inquiry against its historical edition reproduces the block verdict.
"""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.request

from musical_reed_query.calibration_governance import (
    CalibrationStatus,
    CalibrationVersion,
    CalibrationSource,
)
from musical_reed_query.cli import main as cli_main
from musical_reed_query.core import ReedDomainError
from musical_reed_query.pipeline import ReedQueryPipeline
from musical_reed_query.reed_rewrite_ledger import LedgerEntryKind
from musical_reed_query.server import create_http_server

INITIAL_EDITION = "reed-lexicon-2026.01"
FIXED_NOW = "2026-06-01T00:00:00Z"

# 12 labelled validation points whose temperature fit lowers ECE clearly.
GOOD_LOGITS = [
    [6.0, 0.2, -1.0], [5.5, 4.8, -1.0], [6.2, 5.4, -0.8], [5.8, 0.4, -0.5],
    [4.9, 4.3, -1.2], [5.2, 4.7, -0.9], [6.1, 0.3, -0.9], [5.6, 4.9, -1.1],
    [6.3, 5.2, -0.7], [5.9, 0.5, -0.6], [5.0, 4.4, -1.1], [5.3, 4.8, -0.8],
]
GOOD_LABELS = [0, 1, 1, 0, 1, 1, 0, 1, 1, 0, 1, 1]


class VersionedReceiptBase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self._tmp.name)
        self.pipe = ReedQueryPipeline(state_dir=self.state_dir)

    def tearDown(self) -> None:
        self._tmp.cleanup()


class TestReceiptVersionBasis(VersionedReceiptBase):
    """Requirement 1+2: receipts state the exact dictionary and calibration editions."""

    def test_single_query_receipt_records_both_axes(self) -> None:
        res = self.pipe.run_query("Vandoren V12 3.5 Bb clarinet", query_id="Q-RCP-1")
        basis = res["version_basis"]
        self.assertEqual(basis["dictionary_edition_id"], INITIAL_EDITION)
        self.assertEqual(basis["dictionary_version_num"], 1)
        self.assertTrue(basis["dictionary_config_hash"])
        self.assertTrue(basis["calibration_id"])
        self.assertTrue(basis["calibration_hash"])
        self.assertEqual(basis["calibration_source"], "BUNDLED")
        # Backward/forward-friendly aliases are present on the result and receipt.
        self.assertEqual(res["calibration_version"], basis["calibration_id"])
        receipt = res["receipt"]
        self.assertEqual(receipt["schema"], "reed-inspection-receipt/v1")
        self.assertEqual(receipt["dictionary"]["edition_id"], INITIAL_EDITION)
        self.assertEqual(receipt["calibration"]["calibration_id"], basis["calibration_id"])
        self.assertEqual(receipt["query_id"], "Q-RCP-1")
        self.assertTrue(receipt["receipt_id"].startswith("RCP-"))
        self.assertIsNotNone(receipt["ledger_seq_id"])
        # The ledger row pins both version axes inside its hashed payload.
        stored = self.pipe.ledger.find_query_record("Q-RCP-1")
        self.assertIsNotNone(stored)
        self.assertEqual(stored["edition_id"], INITIAL_EDITION)
        self.assertEqual(stored["payload"]["calibration_id"], basis["calibration_id"])
        self.assertEqual(stored["payload"]["calibration_source"], "BUNDLED")
        self.assertTrue(self.pipe.ledger.verify_integrity().valid)

    def test_bundled_calibration_is_deterministic_per_edition(self) -> None:
        ed1 = self.pipe.publisher.active_edition()
        cal1 = self.pipe.governance.bundled_for(ed1)
        cal1_again = self.pipe.governance.bundled_for(ed1)
        self.assertEqual(cal1.calibration_id, cal1_again.calibration_id)
        self.assertEqual(cal1.calibration_hash, cal1_again.calibration_hash)
        self.assertEqual(cal1.source, CalibrationSource.BUNDLED)
        # A new dictionary edition gets its own bundled calibration version.
        out = self.pipe.deploy_edition(
            edition_id="reed-lexicon-2026.02",
            expected_version=1,
            payload_override={"policy": {**self.pipe.policy_cfg, "temperature": 1.8}},
            notes="new dictionary release",
        )
        cal2 = self.pipe.governance.bundled_for(out.edition)
        self.assertNotEqual(cal2.calibration_id, cal1.calibration_id)
        self.assertNotEqual(cal2.calibration_hash, cal1.calibration_hash)
        self.assertAlmostEqual(cal2.temperature, 1.8, places=6)


class TestOnlineCalibrationAdjudication(VersionedReceiptBase):
    """Requirement 3+4: online fine-tune improves scoring; the system rules on standalone effect."""

    def test_approved_finetune_activates_independently_and_survives_restart(self) -> None:
        before = self.pipe.run_query("Vandoren V12 3.5 Bb clarinet", query_id="Q-BEFORE-TUNE")
        bundled_cal_id = before["version_basis"]["calibration_id"]
        p_before = before["timbre_scoring"]["ranked_candidates"][0]["calibrated_prob"]

        verdict = self.pipe.submit_online_calibration(
            logits_batch=GOOD_LOGITS,
            labels=GOOD_LABELS,
            notes="online temperature fine-tune",
        )
        adj = verdict["adjudication"]
        self.assertEqual(adj["mode"], "INDEPENDENT_ACTIVATION")
        self.assertTrue(adj["activated"])
        self.assertIn("CAL_INDEPENDENT_ACTIVATION_APPROVED", adj["reasons"])
        cal = adj["calibration"]
        self.assertTrue(cal["calibration_id"].startswith("CAL-ONLINE-"))
        self.assertLess(cal["calibrated_ece"], cal["raw_ece"])
        fitted_t = cal["temperature"]

        after = self.pipe.run_query("Vandoren V12 3.5 Bb clarinet", query_id="Q-AFTER-TUNE")
        self.assertEqual(after["version_basis"]["calibration_source"], "ONLINE_FINETUNE")
        self.assertEqual(after["version_basis"]["calibration_id"], cal["calibration_id"])
        self.assertAlmostEqual(after["timbre_scoring"]["temperature"], round(fitted_t, 4), places=3)
        p_after = after["timbre_scoring"]["ranked_candidates"][0]["calibrated_prob"]
        self.assertNotAlmostEqual(p_before, p_after, places=4)

        # The pre-tune receipt/ledger record still references the old bundled calibration.
        old_record = self.pipe.ledger.find_query_record("Q-BEFORE-TUNE")
        self.assertEqual(old_record["payload"]["calibration_id"], bundled_cal_id)
        self.assertEqual(old_record["payload"]["calibration_source"], "BUNDLED")

        # Audit trail records both the adjudication and the activation in the hash chain.
        kinds = {e["kind"] for e in self.pipe.ledger.recent_entries(limit=50)}
        self.assertIn("CALIBRATION_ADJUDICATION", kinds)
        self.assertIn("CALIBRATION_ACTIVATION", kinds)
        self.assertTrue(self.pipe.ledger.verify_integrity().valid)

        # Restart: the persisted online calibration is reloaded and scoring reproduces.
        reopened = ReedQueryPipeline(state_dir=self.state_dir)
        basis = reopened.current_basis()
        self.assertEqual(basis.calibration_source, "ONLINE_FINETUNE")
        self.assertEqual(basis.calibration_id, cal["calibration_id"])
        self.assertAlmostEqual(basis.calibration_temperature, fitted_t, places=6)
        restarted = reopened.run_query("Vandoren V12 3.5 Bb clarinet", query_id="Q-RESTART")
        self.assertEqual(
            restarted["timbre_scoring"]["ranked_candidates"][0]["calibrated_prob"],
            after["timbre_scoring"]["ranked_candidates"][0]["calibrated_prob"],
        )
        self.assertTrue(reopened.ledger.verify_integrity().valid)

    def test_out_of_bounds_finetune_rejected_and_basis_stays_bundled(self) -> None:
        verdict = self.pipe.submit_online_calibration(temperature=99.0, sample_count=20)
        adj = verdict["adjudication"]
        self.assertEqual(adj["mode"], "REJECTED")
        self.assertFalse(adj["activated"])
        self.assertIn("CAL_TEMPERATURE_OUT_OF_BOUNDS", adj["reasons"])
        self.assertIsNone(self.pipe.governance.active_online())
        basis = self.pipe.current_basis()
        self.assertEqual(basis.calibration_source, "BUNDLED")
        self.assertEqual(basis.calibration_id, f"{self.pipe.policy_cfg['calibration_id']}-bundled-v001")

    def test_ece_regression_evidence_rejected(self) -> None:
        verdict = self.pipe.submit_online_calibration(
            temperature=1.5,
            sample_count=20,
            raw_ece=0.10,
            calibrated_ece=0.50,
        )
        self.assertEqual(verdict["adjudication"]["mode"], "REJECTED")
        self.assertIn("CAL_ECE_GATE_FAILED", verdict["adjudication"]["reasons"])

    def test_stale_base_edition_fails_compatibility_gate(self) -> None:
        self.pipe.deploy_edition(
            edition_id="reed-lexicon-2026.02",
            expected_version=1,
            payload_override={"policy": {**self.pipe.policy_cfg, "temperature": 1.5}},
        )
        old_edition = self.pipe.publisher.get_edition(version_num=1)
        proposal = CalibrationVersion(
            calibration_id="CAL-STALE-BASE",
            source=CalibrationSource.ONLINE_FINETUNE,
            based_edition_id=old_edition.edition_id,
            based_config_hash=old_edition.config_hash,
            temperature=1.6,
            ood_energy_threshold=-1.45,
            ood_distance_threshold=3.2,
            calibration_hash="deadbeef",
            status=CalibrationStatus.STAGED,
            sample_count=12,
            created_at_utc="2026-01-01T00:00:00+00:00",
        )
        decision = self.pipe.governance.governor.adjudicate(
            proposal,
            active_edition=self.pipe.publisher.active_edition(),
            bundled=self.pipe.governance.bundled_for(self.pipe.publisher.active_edition()),
        )
        self.assertEqual(decision.mode, "REJECTED")
        self.assertIn("CAL_BASE_EDITION_MISMATCH", decision.reasons)

    def test_governance_switch_off_defers_calibration_to_bundled_release(self) -> None:
        cfg = json.loads((Path(__file__).resolve().parents[1] / "configs" / "reed_policy.json").read_text(encoding="utf-8"))
        cfg["calibration_governance"]["allow_independent_online"] = False
        cfg_path = self.state_dir / "policy_governance_off.json"
        cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        pipe = ReedQueryPipeline(state_dir=self.state_dir / "gov-off", config_path=cfg_path)
        verdict = pipe.submit_online_calibration(temperature=1.6, sample_count=12)
        adj = verdict["adjudication"]
        self.assertEqual(adj["mode"], "BUNDLED_RELEASE")
        self.assertFalse(adj["activated"])
        self.assertIn("CAL_GOVERNANCE_INDEPENDENT_DISABLED", adj["reasons"])
        self.assertEqual(pipe.current_basis().calibration_source, "BUNDLED")
        staged = pipe.governance.list_versions()[0]
        self.assertEqual(staged.status, CalibrationStatus.STAGED)
        self.assertEqual(staged.decision_mode, "BUNDLED_RELEASE")


class TestAuditInterruptionRecovery(VersionedReceiptBase):
    """Requirement 5: switch effective but audit write interrupted -> recoverable after restart."""

    def test_interrupted_transition_redelivered_on_recovery_with_valid_chain(self) -> None:
        cur_ver = self.pipe.publisher.active_edition().version_num
        state_db = self.state_dir

        def broken_record(event, *, idempotency_key=None):  # noqa: ANN001
            raise RuntimeError("simulated audit write interruption")

        self.pipe.ledger.record_edition_transition = broken_record  # type: ignore[method-assign]
        with self.assertRaises(RuntimeError):
            self.pipe.deploy_edition(
                edition_id="ed-crash-recovery",
                expected_version=cur_ver,
                notes="switch committed, audit write lost",
            )
        # The dictionary switch itself is already effective.
        self.assertEqual(self.pipe.publisher.active_edition().edition_id, "ed-crash-recovery")
        pending = self.pipe.publisher.store.list_pending_intents()
        self.assertTrue(any(i["intent_key"].endswith("ed-crash-recovery") for i in pending))

        # A fresh process/pipeline on the same state directory recovers at startup.
        reopened = ReedQueryPipeline(state_dir=state_db)
        transitions = reopened.ledger.recent_entries(kind=LedgerEntryKind.EDITION_TRANSITION, limit=50)
        self.assertTrue(
            any(e["payload"]["edition_id"] == "ed-crash-recovery" for e in transitions),
            "recovered edition transition must be queryable in the ledger",
        )
        report = reopened.ledger.verify_integrity()
        self.assertTrue(report.valid, report.reason)

        # Recovery is idempotent: no duplicate chain links on a second pass.
        before = reopened.ledger.verify_integrity().total_entries
        again = reopened.recover_audit_writes()
        self.assertEqual(again["recovered_count"], 0)
        self.assertEqual(reopened.ledger.verify_integrity().total_entries, before)

    def test_reconciler_repairs_edition_row_without_any_audit_intent(self) -> None:
        cur_ver = self.pipe.publisher.active_edition().version_num
        # Simulate the older/crashed path: edition commit with no outbox intent at all.
        self.pipe.publisher.store.commit_new_edition(
            edition_id="ed-orphan-audit",
            payload={"policy": {"temperature": 1.5}},
            expected_version=cur_ver,
            audit_intent_action=None,
        )
        report = self.pipe.recover_audit_writes()
        self.assertEqual(len(report["recovered_transitions"]), 1)
        self.assertEqual(report["recovered_transitions"][0]["edition_id"], "ed-orphan-audit")
        entries = self.pipe.ledger.recent_entries(kind=LedgerEntryKind.EDITION_TRANSITION, limit=50)
        orphan = [e for e in entries if e["payload"]["edition_id"] == "ed-orphan-audit"]
        self.assertEqual(len(orphan), 1)
        self.assertTrue(orphan[0]["payload"]["recovered"])
        self.assertIn("AUDIT_WRITE_INTERRUPTED", orphan[0]["payload"]["recovery_reason"].upper())
        self.assertTrue(self.pipe.ledger.verify_integrity().valid)
        # Running recovery again does not append duplicates.
        second = self.pipe.recover_audit_writes()
        self.assertEqual(second["recovered_count"], 0)


class TestBatchEditionPinning(VersionedReceiptBase):
    """Requirement 6: concurrent release during a batch must not mix dictionary versions."""

    BATCH_ITEMS = [
        {
            "query_id": "B-Q1",
            "raw_text": "Vandoren Traditional 3.5 Bb Clarinet LOT-VR-2021Q4",
            "requested_lot": "LOT-VR-2021Q4",
            "evaluated_at": FIXED_NOW,
        },
        {"query_id": "B-Q2", "raw_text": "Rico Royal 2.5 alto sax bright", "evaluated_at": FIXED_NOW},
        {"query_id": "B-Q3", "raw_text": "D'Addario Reserve Classic 3.5 Bb Clarinet"},
        {"query_id": "B-Q4", "raw_text": "Gonzalez FOF 3.25 Bb clarinet LOT-GZ-2020Q3",
         "requested_lot": "LOT-GZ-2020Q3", "evaluated_at": FIXED_NOW},
    ]

    def test_batch_keeps_single_pinned_edition_when_release_hits_mid_run(self) -> None:
        deploy_after_first = threading.Event()

        def hook(index: int, item: dict, result: dict) -> None:
            if index == 0:
                deploy_after_first.set()
                cur = self.pipe.publisher.active_edition().version_num
                self.pipe.deploy_edition(
                    edition_id="reed-lexicon-2026.02-concurrent",
                    expected_version=cur,
                    payload_override={"policy": {**self.pipe.policy_cfg, "temperature": 2.1}},
                    notes="concurrent release during batch",
                )

        receipt = self.pipe.run_batch_inspection(
            self.BATCH_ITEMS,
            batch_id="BATCH-PIN-TEST",
            progress_hook=hook,
        )
        # The concurrent release really happened on the live system...
        self.assertEqual(self.pipe.publisher.active_edition().edition_id, "reed-lexicon-2026.02-concurrent")
        self.assertEqual(self.pipe.publisher.active_edition().version_num, 2)
        # ...but the whole batch remains on the pinned v1 basis.
        self.assertEqual(receipt["basis"]["dictionary_edition_id"], INITIAL_EDITION)
        self.assertEqual(receipt["basis"]["dictionary_version_num"], 1)
        self.assertTrue(receipt["consistency"]["all_results_same_dictionary_edition"])
        self.assertTrue(receipt["consistency"]["all_results_same_dictionary_version"])
        self.assertTrue(receipt["consistency"]["all_results_same_calibration_version"])
        self.assertTrue(receipt["consistency"]["pinned_basis_matches_every_result"])
        self.assertFalse(receipt["consistency"]["mixed_versions_detected"])
        self.assertEqual(receipt["consistency"]["distinct_basis_count"], 1)
        for result in receipt["results"]:
            self.assertEqual(result["version_basis"]["dictionary_version_num"], 1)
            self.assertEqual(result["edition_id"], INITIAL_EDITION)
            self.assertEqual(result["receipt"]["dictionary"]["version_num"], 1)
        # Every batch item row carries the pinned version and a receipt id.
        self.assertEqual(len(receipt["items"]), 4)
        self.assertTrue(all(i["dictionary_version_num"] == 1 for i in receipt["items"]))
        self.assertTrue(all(i["receipt_id"].startswith("RCP-TEST-") for i in receipt["items"]))
        # The batch receipt itself is hash-chained in the ledger and verification is intact.
        batch_entries = self.pipe.ledger.recent_entries(limit=50, kind=LedgerEntryKind.BATCH_RECEIPT)
        self.assertTrue(any(e["payload"]["batch_id"] == "BATCH-PIN-TEST" for e in batch_entries))
        self.assertTrue(receipt["ledger_verification"]["valid"])
        # The first query's blocking conclusion was produced under the pinned v1 lot rules.
        q1 = receipt["results"][0]
        self.assertTrue(q1["lot_gate_decision"]["blocked"])
        self.assertEqual(q1["lot_gate_decision"]["disposition"], "BLOCKED_RECALL")

    def test_batch_receipt_exported_atomically(self) -> None:
        out_path = self.state_dir / "receipts" / "batch.json"
        receipt = self.pipe.run_batch_inspection(
            [{"query_id": "E1", "raw_text": "Vandoren V12 3.5 Bb clarinet"}],
            batch_id="BATCH-EXPORT",
            export_path=out_path,
        )
        self.assertTrue(out_path.is_file())
        loaded = json.loads(out_path.read_text(encoding="utf-8"))
        self.assertEqual(loaded["batch_id"], "BATCH-EXPORT")
        self.assertEqual(loaded["basis"]["dictionary_edition_id"], INITIAL_EDITION)
        self.assertEqual(receipt["exported_receipt_path"], str(out_path))


class TestHistoricalReplay(VersionedReceiptBase):
    """Requirement 7: replay by historical edition reproduces the then-current block verdict."""

    def test_replay_old_inquiry_after_rules_change_reproduces_block(self) -> None:
        old = self.pipe.run_query(
            "Vandoren Traditional 3.5 Bb Clarinet LOT-VR-2021Q4",
            query_id="Q-HIST-BLOCK",
            requested_lot="LOT-VR-2021Q4",
            evaluated_at=FIXED_NOW,
        )
        self.assertTrue(old["lot_gate_decision"]["blocked"])
        self.assertEqual(old["lot_gate_decision"]["disposition"], "BLOCKED_RECALL")
        self.assertEqual(old["version_basis"]["dictionary_edition_id"], INITIAL_EDITION)

        # Publish a new edition whose payload drops the recall rules (lot now allowed live).
        self.pipe.deploy_edition(
            edition_id="reed-lexicon-2026.02-rules-changed",
            expected_version=1,
            payload_override={"lots": []},
            notes="recall rules removed in new edition",
        )
        live_new = self.pipe.run_query(
            "Vandoren Traditional 3.5 Bb Clarinet LOT-VR-2021Q4",
            query_id="Q-NEW-ALLOWED",
            requested_lot="LOT-VR-2021Q4",
            evaluated_at=FIXED_NOW,
        )
        self.assertFalse(live_new["lot_gate_decision"]["blocked"])
        self.assertEqual(live_new["edition_id"], "reed-lexicon-2026.02-rules-changed")

        # Re-check the old inquiry by its recorded query id -> historical v1 rules.
        replay = self.pipe.replay_historical_query(query_id="Q-HIST-BLOCK")
        self.assertEqual(replay["historical_edition"]["edition_id"], INITIAL_EDITION)
        self.assertEqual(replay["replayed_lot_decision"]["blocked"], True)
        self.assertEqual(replay["replayed_lot_decision"]["disposition"], "BLOCKED_RECALL")
        self.assertTrue(replay["block_conclusion_reproduced"])
        self.assertEqual(replay["conclusion"], "HISTORICAL_BLOCK_CONCLUSION_REPRODUCED")

        # Explicit historical edition + lot + time gives the same conclusion.
        replay_by_ed = self.pipe.replay_historical_query(
            edition_id=INITIAL_EDITION,
            lot_code="LOT-VR-2021Q4",
            sku_id="VAN-TRAD-BBC-3.5",
            evaluated_at=FIXED_NOW,
        )
        self.assertTrue(replay_by_ed["replayed_lot_decision"]["blocked"])
        self.assertEqual(replay_by_ed["conclusion"], "HISTORICAL_BLOCK_CONCLUSION_REPRODUCED")

    def test_historical_half_open_boundary_conclusion_preserved(self) -> None:
        # Exactly at the old window's exclusive end / new window's inclusive start.
        replay = self.pipe.replay_historical_query(
            edition_id=INITIAL_EDITION,
            lot_code="LOT-VT-LEGACY",
            sku_id="VAN-TRAD-BBC-3.0",
            evaluated_at="2025-12-31T23:59:59Z",
        )
        self.assertEqual(replay["replayed_lot_decision"]["disposition"], "DISCONTINUED_NO_REWRITE")
        self.assertTrue(replay["replayed_lot_decision"]["blocked"])
        self.assertEqual(replay["conclusion"], "HISTORICAL_BLOCK_CONCLUSION_REPRODUCED")

    def test_replay_unknown_query_and_edition_raise_domain_errors(self) -> None:
        with self.assertRaises(ReedDomainError) as ctx:
            self.pipe.replay_historical_query(query_id="Q-DOES-NOT-EXIST")
        self.assertEqual(ctx.exception.error_code, "ERR_QUERY_RECORD_NOT_FOUND")
        with self.assertRaises(ReedDomainError) as ctx2:
            self.pipe.replay_historical_query(edition_id="no-such-edition")
        self.assertEqual(ctx2.exception.error_code, "ERR_HISTORICAL_EDITION_NOT_FOUND")
        with self.assertRaises(ReedDomainError) as ctx3:
            self.pipe.replay_historical_query()
        self.assertEqual(ctx3.exception.error_code, "ERR_MISSING_FIELDS")


class TestReceiptHttpAndCli(VersionedReceiptBase):
    """HTTP API and CLI expose the new receipt/governance/recovery/replay surface."""

    def test_http_batch_calibration_replay_recover(self) -> None:
        server = create_http_server(host="127.0.0.1", port=0, state_dir=self.state_dir)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            def post(path: str, body: dict) -> dict:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}{path}",
                    data=json.dumps(body).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5) as resp:
                    return json.loads(resp.read().decode("utf-8"))

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=5) as resp:
                health = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(health["active_edition"], INITIAL_EDITION)
            self.assertTrue(health["calibration_id"])

            batch = post(
                "/api/v1/reeds/batch-inspect",
                {"queries": [
                    {"query_id": "HTTP-B1", "raw_text": "Vandoren Traditional 3.5 LOT-VR-2021Q4",
                     "requested_lot": "LOT-VR-2021Q4", "evaluated_at": FIXED_NOW},
                    {"query_id": "HTTP-B2", "raw_text": "Rico Royal 2.5 alto sax"},
                ]},
            )
            self.assertEqual(batch["query_count"], 2)
            self.assertTrue(batch["consistency"]["all_results_same_dictionary_version"])
            self.assertTrue(batch["results"][0]["lot_gate_decision"]["blocked"])

            replay = post("/api/v1/reeds/replay", {"query_id": "HTTP-B1"})
            self.assertEqual(replay["conclusion"], "HISTORICAL_BLOCK_CONCLUSION_REPRODUCED")

            recover = post("/api/v1/reeds/audit/recover", {})
            self.assertEqual(recover["recovered_count"], 0)
            self.assertTrue(recover["ledger_verification"]["valid"])

            ft = post("/api/v1/reeds/calibration/finetune", {"temperature": 1.7, "sample_count": 10})
            self.assertEqual(ft["adjudication"]["mode"], "INDEPENDENT_ACTIVATION")

            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/api/v1/reeds/calibration/active", timeout=5
            ) as resp:
                active_cal = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(active_cal["active_basis"]["calibration_source"], "ONLINE_FINETUNE")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_cli_batch_and_replay_and_recover(self) -> None:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc_batch = cli_main(["--state-dir", str(self.state_dir), "batch", "--batch-id", "CLI-BATCH"])
            rc_replay = cli_main([
                "--state-dir", str(self.state_dir), "replay",
                "--edition-id", INITIAL_EDITION, "--lot", "LOT-VR-2021Q4",
                "--sku", "VAN-TRAD-BBC-3.5", "--at", FIXED_NOW,
            ])
            rc_recover = cli_main(["--state-dir", str(self.state_dir), "recover-audit"])
        self.assertEqual(rc_batch, 0)
        self.assertEqual(rc_replay, 0)
        self.assertEqual(rc_recover, 0)
        output = buf.getvalue()
        self.assertIn("CLI-BATCH", output)
        self.assertIn("HISTORICAL_BLOCK_CONCLUSION_REPRODUCED", output)
        self.assertIn("ledger_verification", output)


if __name__ == "__main__":
    unittest.main()
