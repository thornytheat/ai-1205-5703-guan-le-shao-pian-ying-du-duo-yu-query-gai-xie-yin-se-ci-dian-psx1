"""Unit tests for M6 reed_dict_publisher including  and ."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from musical_reed_query.core import ReedDomainError
from musical_reed_query.discontinued_lot_gate import DiscontinuedLotGateService
from musical_reed_query.mouthpiece_syngraph import (
    CatalogSkuNode,
    MouthpieceSyngraphService,
    RewriteEdge,
)
from musical_reed_query.reed_dict_publisher import ReedDictPublisherService
from musical_reed_query.reed_rewrite_ledger import LedgerEntryKind, ReedRewriteLedgerService
from musical_reed_query.timbre_logit_scorer import TimbreLogitScorerService


def _base_payload(temperature: float = 1.35) -> dict:
    return {
        "policy": {
            "temperature": temperature,
            "ood_energy_threshold": -1.45,
            "max_total_stiffness_drift": 0.38,
        },
        "catalog_skus": [
            {
                "sku_id": "VAN-V12-BBC-3.0",
                "brand": "vandoren",
                "cut": "v12",
                "cut_style": "filed",
                "instrument": "bb_clarinet",
                "label_strength": 3.0,
                "stiffness_index": 2.82,
                "tip_opening_min_mm": 1.10,
                "tip_opening_max_mm": 1.22,
                "facing_length": "medium_long",
                "timbre_vector": [0.36, 0.84, 0.66, 0.80, 0.85, 0.84],
                "active_lot": "LOT-V12-2026Q1",
            },
            {
                "sku_id": "DAD-RES-BBC-3.0",
                "brand": "daddario",
                "cut": "reserve",
                "cut_style": "filed",
                "instrument": "bb_clarinet",
                "label_strength": 3.0,
                "stiffness_index": 2.95,
                "tip_opening_min_mm": 1.09,
                "tip_opening_max_mm": 1.21,
                "facing_length": "medium",
                "timbre_vector": [0.40, 0.80, 0.67, 0.82, 0.80, 0.86],
                "active_lot": "LOT-DR-2026Q1",
            },
        ],
        "rewrite_edges": [
            {"src": "VAN-V12-BBC-3.0", "dst": "DAD-RES-BBC-3.0", "weight": -0.15, "reason": "direct"}
        ],
        "lots": [
            {
                "lot_code": "LOT-OLD-1",
                "brand": "vandoren",
                "cut": "v12",
                "instrument": "bb_clarinet",
                "sku_id": "VAN-V12-BBC-3.0",
                "disposition": "BLOCKED_RECALL",
                "reason": "Old batch",
                "replacement_sku": "DAD-RES-BBC-3.0",
                "replacement_lot": "LOT-DR-2026Q1",
                "valid_from": "2024-01-01T00:00:00Z",
                "valid_until": "2028-01-01T00:00:00Z",
                "priority": 100,
            }
        ],
    }


class TestReedDictPublisher(unittest.TestCase):
    """Optimistic WAL versioning, rollback, and cross-module cache invalidation tests."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.syngraph = MouthpieceSyngraphService(
            [CatalogSkuNode("VAN-V12-BBC-3.0", "vandoren", "v12", "filed", "bb_clarinet", 3.0, 2.82, 1.1, 1.22, "medium_long", (0.36, 0.84, 0.66, 0.8, 0.85, 0.84), "LOT-1")],
            [RewriteEdge("VAN-V12-BBC-3.0", "DAD-RES-BBC-3.0", -0.15)],
        )
        self.lot_gate = DiscontinuedLotGateService()
        self.timbre = TimbreLogitScorerService()
        self.ledger = ReedRewriteLedgerService(self.tmp_dir / "ledger.sqlite")
        self.publisher = ReedDictPublisherService(
            self.tmp_dir / "editions.sqlite",
            syngraph=self.syngraph,
            lot_gate=self.lot_gate,
            timbre_scorer=self.timbre,
            ledger=self.ledger,
        )
        self.publisher.seed_initial(edition_id="ed-v1", payload=_base_payload(1.35))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_stale_expected_version_rejected_with_409(self) -> None:
        """Concurrent/stale deploy carrying outdated expected_version is rejected."""
        self.publisher.deploy_edition(
            edition_id="ed-v2",
            payload=_base_payload(1.55),
            expected_version=1,
        )
        with self.assertRaises(ReedDomainError) as ctx:
            self.publisher.deploy_edition(
                edition_id="ed-v2-stale",
                payload=_base_payload(2.10),
                expected_version=1,
            )
        self.assertEqual(ctx.exception.error_code, "ERR_STALE_VERSION_CONFLICT")
        self.assertEqual(ctx.exception.http_status, 409)
        self.assertEqual(self.publisher.active_edition().edition_id, "ed-v2")

    def test_deploy_and_rollback_propagate_cache_invalidation(self) -> None:
        """Deploy and rollback invalidate downstream caches and append ledger events."""
        # Populate downstream caches first
        _ = self.syngraph.rewrite(brand="vandoren", cut="v12", instrument="bb_clarinet", stiffness_index=2.82)
        _ = self.lot_gate.evaluate_lot(lot_code="LOT-OLD-1", sku_id="VAN-V12-BBC-3.0", evaluated_at="2026-06-01T00:00:00Z")
        _ = self.timbre.score_candidates(
            target_timbre="dark_warm",
            target_stiffness=2.82,
            candidates=_base_payload()["catalog_skus"],
        )
        self.assertEqual(self.syngraph.cache_stats()["entries"], 1)
        self.assertEqual(self.lot_gate.cache_stats()["cache_entries"], 1)
        self.assertEqual(self.timbre.cache_stats()["cache_entries"], 1)

        deploy_out = self.publisher.deploy_edition(
            edition_id="ed-v2",
            payload=_base_payload(1.75),
            expected_version=1,
        )
        self.assertEqual(deploy_out.invalidated_caches["mouthpiece_syngraph"], 1)
        self.assertEqual(deploy_out.invalidated_caches["discontinued_lot_gate"], 1)
        self.assertEqual(deploy_out.invalidated_caches["timbre_logit_scorer"], 1)
        self.assertEqual(self.syngraph.cache_stats()["entries"], 0)
        self.assertAlmostEqual(self.timbre.cache_stats()["temperature"], 1.75, places=4)

        rb_out = self.publisher.rollback_edition(expected_version=2)
        self.assertEqual(rb_out.edition.edition_id, "ed-v1")
        self.assertAlmostEqual(self.timbre.cache_stats()["temperature"], 1.35, places=4)

        events = self.ledger.recent_entries(kind=LedgerEntryKind.EDITION_TRANSITION)
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0]["payload"]["action"], "ROLLBACK")

    def test_duplicate_edition_id_rejected(self) -> None:
        with self.assertRaises(ReedDomainError) as ctx:
            self.publisher.deploy_edition(
                edition_id="ed-v1",
                payload=_base_payload(1.40),
                expected_version=1,
            )
        self.assertEqual(ctx.exception.error_code, "ERR_DUPLICATE_EDITION_ID")

    def test_cyclic_graph_payload_rejected_before_commit(self) -> None:
        bad_payload = _base_payload(1.50)
        bad_payload["rewrite_edges"] = [
            {"src": "VAN-V12-BBC-3.0", "dst": "DAD-RES-BBC-3.0", "weight": -0.1},
            {"src": "DAD-RES-BBC-3.0", "dst": "VAN-V12-BBC-3.0", "weight": -0.1},
        ]
        with self.assertRaises(ReedDomainError) as ctx:
            self.publisher.deploy_edition(
                edition_id="ed-cyclic",
                payload=bad_payload,
                expected_version=1,
            )
        self.assertEqual(ctx.exception.error_code, "ERR_SYNONYM_CYCLE")
        self.assertEqual(self.publisher.active_edition().version_num, 1)

    def test_rollback_without_prior_version_fails(self) -> None:
        with self.assertRaises(ReedDomainError) as ctx:
            self.publisher.rollback_edition(expected_version=1)
        self.assertEqual(ctx.exception.error_code, "ERR_ROLLBACK_TARGET_UNAVAILABLE")

    def test_idempotent_seed_keeps_existing_active_edition(self) -> None:
        self.publisher.deploy_edition(edition_id="ed-v2", payload=_base_payload(1.65), expected_version=1)
        seeded = self.publisher.seed_initial(edition_id="ed-v1-reseed", payload=_base_payload(1.2))
        self.assertEqual(seeded.edition_id, "ed-v2")
        self.assertEqual(len(self.publisher.list_editions()), 2)


if __name__ == "__main__":
    unittest.main()
