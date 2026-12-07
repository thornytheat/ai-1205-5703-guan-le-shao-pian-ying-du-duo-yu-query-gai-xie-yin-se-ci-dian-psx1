"""End-to-end integration tests covering pipeline, cross-module propagation, CLI, and HTTP API."""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from musical_reed_query.cli import main as cli_main
from musical_reed_query.pipeline import ReedQueryPipeline
from musical_reed_query.server import create_http_server


class TestPipelineEndToEnd(unittest.TestCase):
    """E2E pipeline, HTTP server, CLI, and invariant verification tests."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_sample_data_batch_demo_e2e(self) -> None:
        pipe = ReedQueryPipeline(state_dir=self.state_dir)
        summary = pipe.run_batch_demo()
        self.assertEqual(summary["total_queries"], 6)
        self.assertGreaterEqual(summary["blocked_count"], 2)
        self.assertEqual(summary["ood_rejected_count"], 1)
        self.assertTrue(summary["ledger_verification"]["valid"])

    def test_degraded_demo_covers_all_traps(self) -> None:
        pipe = ReedQueryPipeline(state_dir=self.state_dir)
        diag = pipe.run_degraded_demo()
        self.assertTrue(diag["guard_45_span_alignment_exact"])
        self.assertTrue(diag["guard_20_cycle_detected"])
        self.assertGreater(diag["guard_49_pruned_mismatches"], 0)
        self.assertEqual(diag["guard_25_boundary_disposition"], "DISCONTINUED_NO_REWRITE")
        self.assertLess(diag["guard_31_extreme_lse_abs_error"], 1e-6)
        self.assertLess(diag["guard_44_calibrated_ece"], diag["guard_44_raw_ece"])
        self.assertTrue(diag["guard_44_ood_rejected"])
        self.assertTrue(diag["guard_26_stale_lock_rejected"])
        self.assertEqual(diag["guard_54_rolled_back_to_edition"], "reed-lexicon-2026.01")

    def test_cross_module_config_propagation_invariant(self) -> None:
        """Deploying new policy changes downstream scoring and refuses stale cached probs."""
        pipe = ReedQueryPipeline(state_dir=self.state_dir)
        before = pipe.run_query("Vandoren V12 3.5 Bb clarinet", query_id="Q-INV-1")
        p_before = before["timbre_scoring"]["ranked_candidates"][0]["calibrated_prob"]

        # Cache hit check before deploy
        cached = pipe.run_query("Vandoren V12 3.5 Bb clarinet", query_id="Q-INV-2")
        self.assertTrue(cached["timbre_scoring"]["cache_hit"])

        pipe.deploy_edition(
            edition_id="reed-lexicon-2026.02",
            expected_version=1,
            payload_override={"policy": {**pipe.policy_cfg, "temperature": 2.4}},
            notes="flatten_softmax_distribution",
        )
        after = pipe.run_query("Vandoren V12 3.5 Bb clarinet", query_id="Q-INV-3")
        self.assertFalse(after["timbre_scoring"]["cache_hit"])
        self.assertEqual(after["edition_id"], "reed-lexicon-2026.02")
        p_after = after["timbre_scoring"]["ranked_candidates"][0]["calibrated_prob"]
        self.assertNotAlmostEqual(p_before, p_after, places=4)

    def test_idempotent_query_determinism_invariant(self) -> None:
        pipe = ReedQueryPipeline(state_dir=self.state_dir)
        r1 = pipe.run_query("降B调单簧管哨片 弯德林银盒3号半 🎷", query_id="Q-DET-1", record_ledger=False)
        r2 = pipe.run_query("降B调单簧管哨片 弯德林银盒3号半 🎷", query_id="Q-DET-2", record_ledger=False)
        self.assertEqual(r1["final_recommendations"], r2["final_recommendations"])
        self.assertEqual(r1["normalized_profile"], r2["normalized_profile"])

    def test_cli_demo_and_degraded_commands(self) -> None:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc_demo = cli_main(["--state-dir", str(self.state_dir), "demo"])
            rc_deg = cli_main(["--state-dir", str(self.state_dir), "degraded"])
        self.assertEqual(rc_demo, 0)
        self.assertEqual(rc_deg, 0)
        self.assertIn("reed-lexicon-2026.01", buf.getvalue())

    def test_http_server_routes_and_optimistic_lock_409(self) -> None:
        server = create_http_server(host="127.0.0.1", port=0, state_dir=self.state_dir)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                health = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(health["status"], "ok")

            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/v1/reeds/query",
                data=json.dumps({"query": "Vandoren Traditional 3.5 Bb Clarinet LOT-VR-2021Q4"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                body = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(body["lot_gate_decision"]["blocked"])

            stale_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/v1/reeds/dict/deploy",
                data=json.dumps({"edition_id": "ed-stale", "expected_version": 99}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as http_err:
                urllib.request.urlopen(stale_req, timeout=3)
            self.assertEqual(http_err.exception.code, 409)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
