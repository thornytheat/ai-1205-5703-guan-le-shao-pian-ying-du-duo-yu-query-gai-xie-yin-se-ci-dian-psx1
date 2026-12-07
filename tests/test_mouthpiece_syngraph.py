"""Unit tests for M3 mouthpiece_syngraph including  and ."""

from __future__ import annotations

import unittest

from musical_reed_query.mouthpiece_syngraph import (
    CatalogSkuNode,
    MouthpieceSyngraphService,
    RewriteEdge,
    RewriteStatus,
)


def _sample_nodes() -> list[CatalogSkuNode]:
    return [
        CatalogSkuNode("RIC-ORG-BBC-2.5", "rico", "orange", "unfiled", "bb_clarinet", 2.5, 2.18, 1.18, 1.32, "medium_long", (0.68, 0.48, 0.42, 0.88, 0.54, 0.62), "LOT-1"),
        CatalogSkuNode("VAN-TRAD-BBC-2.5", "vandoren", "traditional", "filed", "bb_clarinet", 2.5, 2.50, 1.15, 1.28, "medium_long", (0.42, 0.70, 0.58, 0.78, 0.68, 0.72), "LOT-2"),
        CatalogSkuNode("VAN-V12-BBC-3.0", "vandoren", "v12", "filed", "bb_clarinet", 3.0, 2.82, 1.10, 1.22, "medium_long", (0.36, 0.84, 0.66, 0.80, 0.85, 0.84), "LOT-3"),
        CatalogSkuNode("DAD-RES-BBC-3.0", "daddario", "reserve", "filed", "bb_clarinet", 3.0, 2.95, 1.09, 1.21, "medium", (0.40, 0.80, 0.67, 0.82, 0.80, 0.86), "LOT-4"),
        CatalogSkuNode("GON-FOF-BBC-3.25", "gonzalez", "fof", "filed", "bb_clarinet", 3.25, 3.12, 1.06, 1.18, "medium_long", (0.44, 0.81, 0.70, 0.84, 0.82, 0.79), "LOT-5"),
        CatalogSkuNode("VAN-TRAD-BBC-4.5", "vandoren", "traditional", "filed", "bb_clarinet", 4.5, 4.45, 0.96, 1.06, "medium", (0.50, 0.82, 0.92, 0.60, 0.80, 0.82), "LOT-6"),
        CatalogSkuNode("VAN-TRAD-ASX-3.0", "vandoren", "traditional", "filed", "alto_sax", 3.0, 3.02, 1.52, 1.78, "medium", (0.50, 0.76, 0.69, 0.78, 0.77, 0.80), "LOT-7"),
    ]


class TestMouthpieceSyngraph(unittest.TestCase):
    """Contract, cycle-detection, and beam-search constraint tests."""

    def test_tarjan_detects_multi_node_cycle(self) -> None:
        """Multi-hop cycle in synonym edges is detected with exact cycle path."""
        edges = [
            RewriteEdge("VAN-V12-BBC-3.0", "DAD-RES-BBC-3.0", -0.15),
            RewriteEdge("DAD-RES-BBC-3.0", "GON-FOF-BBC-3.25", -0.20),
            RewriteEdge("GON-FOF-BBC-3.25", "VAN-V12-BBC-3.0", -0.22),
        ]
        svc = MouthpieceSyngraphService(_sample_nodes(), edges)
        diag = svc.validate_graph()
        self.assertTrue(diag.has_cycle)
        self.assertEqual(diag.error_code, "ERR_SYNONYM_CYCLE")
        self.assertEqual(diag.cycle_paths[0][0], diag.cycle_paths[0][-1])

        res = svc.rewrite(brand="vandoren", cut="v12", instrument="bb_clarinet", stiffness_index=2.82)
        self.assertEqual(res.status, RewriteStatus.CYCLE_REJECTED)

    def test_tarjan_detects_self_loop(self) -> None:
        """Self-referential edge A -> A is flagged as cyclic."""
        edges = [RewriteEdge("DAD-RES-BBC-3.0", "DAD-RES-BBC-3.0", -0.05)]
        svc = MouthpieceSyngraphService(_sample_nodes(), edges)
        diag = svc.validate_graph()
        self.assertTrue(diag.has_cycle)
        self.assertIn(("DAD-RES-BBC-3.0", "DAD-RES-BBC-3.0"), diag.cycle_paths)

    def test_beam_blocks_soft_to_hard_and_cut_mismatch(self) -> None:
        """Transition mask prunes unfiled->filed incompatibility, instrument jump, and soft->hard jump."""
        edges = [
            RewriteEdge("RIC-ORG-BBC-2.5", "VAN-TRAD-BBC-2.5", -0.10),  # unfiled -> filed blocked
            RewriteEdge("VAN-V12-BBC-3.0", "VAN-TRAD-BBC-4.5", -0.10),  # soft/medium -> hard blocked
            RewriteEdge("VAN-V12-BBC-3.0", "VAN-TRAD-ASX-3.0", -0.10),  # clarinet -> alto sax blocked
            RewriteEdge("VAN-V12-BBC-3.0", "DAD-RES-BBC-3.0", -0.15),   # valid
            RewriteEdge("DAD-RES-BBC-3.0", "GON-FOF-BBC-3.25", -0.20),  # valid 2-hop
        ]
        svc = MouthpieceSyngraphService(_sample_nodes(), edges)
        res = svc.rewrite(brand="vandoren", cut="v12", instrument="bb_clarinet", stiffness_index=2.82)
        self.assertEqual(res.status, RewriteStatus.OK)
        targets = {c.target_sku for c in res.candidates}
        self.assertIn("DAD-RES-BBC-3.0", targets)
        self.assertIn("GON-FOF-BBC-3.25", targets)
        self.assertNotIn("VAN-TRAD-BBC-4.5", targets)
        self.assertNotIn("VAN-TRAD-ASX-3.0", targets)
        self.assertGreaterEqual(res.pruned_mismatch_count, 2)

    def test_beam_length_normalization_and_no_repeat(self) -> None:
        """Length-normalized multi-hop score avoids raw-sum collapse and blocks repeats."""
        edges = [
            RewriteEdge("VAN-V12-BBC-3.0", "DAD-RES-BBC-3.0", -0.15),
            RewriteEdge("DAD-RES-BBC-3.0", "GON-FOF-BBC-3.25", -0.20),
        ]
        svc = MouthpieceSyngraphService(_sample_nodes(), edges, length_alpha=0.65)
        res = svc.rewrite(brand="vandoren", cut="v12", instrument="bb_clarinet", stiffness_index=2.82)
        two_hop = next(c for c in res.candidates if c.target_sku == "GON-FOF-BBC-3.25")
        self.assertGreater(two_hop.normalized_score, two_hop.raw_score)
        self.assertEqual(len(two_hop.path), len(set(two_hop.path)))

    def test_cache_hit_and_edition_invalidation(self) -> None:
        edges = [RewriteEdge("VAN-V12-BBC-3.0", "DAD-RES-BBC-3.0", -0.15)]
        svc = MouthpieceSyngraphService(_sample_nodes(), edges, edition_id="ed-1", config_hash="h1")
        first = svc.rewrite(brand="vandoren", cut="v12", instrument="bb_clarinet", stiffness_index=2.82)
        second = svc.rewrite(brand="vandoren", cut="v12", instrument="bb_clarinet", stiffness_index=2.82)
        self.assertFalse(first.cache_hit)
        self.assertTrue(second.cache_hit)

        cleared = svc.invalidate_edition("ed-2", "h2")
        self.assertEqual(cleared, 1)
        third = svc.rewrite(brand="vandoren", cut="v12", instrument="bb_clarinet", stiffness_index=2.82)
        self.assertFalse(third.cache_hit)
        self.assertEqual(third.edition_id, "ed-2")

    def test_unknown_instrument_returns_no_compatible_rewrite(self) -> None:
        svc = MouthpieceSyngraphService(_sample_nodes(), ())
        res = svc.rewrite(brand="vandoren", cut="v12", instrument="bassoon", stiffness_index=3.0)
        self.assertEqual(res.status, RewriteStatus.NO_COMPATIBLE_REWRITE)
        self.assertEqual(res.candidates, ())


if __name__ == "__main__":
    unittest.main()
