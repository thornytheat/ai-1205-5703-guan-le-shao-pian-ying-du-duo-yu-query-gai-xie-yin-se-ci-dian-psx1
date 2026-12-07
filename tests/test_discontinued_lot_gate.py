"""Unit tests for M4 discontinued_lot_gate including  half-open UTC windows."""

from __future__ import annotations

import unittest

from musical_reed_query.discontinued_lot_gate import (
    DiscontinuedLotGateService,
    LotDisposition,
)


def _sample_records() -> list[dict]:
    return [
        {
            "lot_code": "LOT-VR-2021Q4",
            "brand": "vandoren",
            "cut": "traditional",
            "instrument": "bb_clarinet",
            "sku_id": "VAN-TRAD-BBC-3.5",
            "disposition": "BLOCKED_RECALL",
            "reason": "Moisture-warp recall",
            "replacement_sku": "VAN-TRAD-BBC-3.5",
            "replacement_lot": "LOT-VT-2026Q2",
            "valid_from": "2024-01-01T08:00:00+08:00",
            "valid_until": "2028-01-01T00:00:00Z",
            "priority": 100,
        },
        {
            "lot_code": "LOT-VT-LEGACY",
            "brand": "vandoren",
            "cut": "traditional",
            "instrument": "bb_clarinet",
            "sku_id": "VAN-TRAD-BBC-3.0",
            "disposition": "SUBSTITUTE_REQUIRED",
            "reason": "Phase 1 substitute",
            "replacement_sku": "VAN-TRAD-BBC-3.0",
            "replacement_lot": "LOT-VT-2026Q1",
            "valid_from": "2020-01-01T00:00:00Z",
            "valid_until": "2025-12-31T23:59:59Z",
            "priority": 70,
        },
        {
            "lot_code": "LOT-VT-LEGACY",
            "brand": "vandoren",
            "cut": "traditional",
            "instrument": "bb_clarinet",
            "sku_id": "VAN-TRAD-BBC-3.0",
            "disposition": "DISCONTINUED_NO_REWRITE",
            "reason": "Phase 2 hard stop",
            "replacement_sku": "VAN-V12-BBC-3.0",
            "replacement_lot": "LOT-V12-2026Q1",
            "valid_from": "2025-12-31T23:59:59Z",
            "valid_until": "2029-12-31T00:00:00Z",
            "priority": 95,
        },
    ]


class TestDiscontinuedLotGate(unittest.TestCase):
    """Half-open UTC interval, timezone normalization, and overlap conflict tests."""

    def test_half_open_utc_boundary_transitions_without_overlap(self) -> None:
        """Adjacent [t0, t1) and [t1, t2) windows hand off cleanly at exact boundary t1."""
        svc = DiscontinuedLotGateService.from_raw_records(_sample_records())
        self.assertEqual(svc.detect_overlaps(), ())

        before = svc.evaluate_lot(
            lot_code="LOT-VT-LEGACY",
            sku_id="VAN-TRAD-BBC-3.0",
            evaluated_at="2025-12-31T23:59:58Z",
        )
        self.assertEqual(before.disposition, LotDisposition.SUBSTITUTE_REQUIRED)
        self.assertFalse(before.blocked)

        at_boundary = svc.evaluate_lot(
            lot_code="LOT-VT-LEGACY",
            sku_id="VAN-TRAD-BBC-3.0",
            evaluated_at="2025-12-31T23:59:59Z",
        )
        self.assertEqual(at_boundary.disposition, LotDisposition.DISCONTINUED_NO_REWRITE)
        self.assertTrue(at_boundary.blocked)
        self.assertFalse(at_boundary.overlap_detected)

    def test_overlapping_windows_detected_and_marked(self) -> None:
        """Overlapping intervals for same lot+SKU are detected and flagged."""
        records = _sample_records() + [
            {
                "lot_code": "LOT-VR-2021Q4",
                "brand": "vandoren",
                "cut": "traditional",
                "instrument": "bb_clarinet",
                "sku_id": "VAN-TRAD-BBC-3.5",
                "disposition": "SUBSTITUTE_REQUIRED",
                "reason": "Overlapping lower-priority rule",
                "replacement_sku": "VAN-V12-BBC-3.5",
                "replacement_lot": "LOT-V12-2026Q2",
                "valid_from": "2025-01-01T00:00:00Z",
                "valid_until": "2027-01-01T00:00:00Z",
                "priority": 40,
            }
        ]
        svc = DiscontinuedLotGateService.from_raw_records(records)
        overlaps = svc.detect_overlaps()
        self.assertEqual(len(overlaps), 1)
        self.assertEqual(overlaps[0].lot_code, "LOT-VR-2021Q4")

        decision = svc.evaluate_lot(
            lot_code="LOT-VR-2021Q4",
            sku_id="VAN-TRAD-BBC-3.5",
            evaluated_at="2026-06-01T00:00:00Z",
        )
        self.assertTrue(decision.overlap_detected)
        self.assertEqual(decision.disposition, LotDisposition.BLOCKED_RECALL)
        self.assertTrue(any("OVERLAP_CONFLICT" in d for d in decision.diagnostics))

    def test_timezone_offset_equivalence(self) -> None:
        """Timezone +08:00 and equivalent UTC Z timestamp resolve identically."""
        svc = DiscontinuedLotGateService.from_raw_records(_sample_records())
        at_start_utc = svc.evaluate_lot(
            lot_code="LOT-VR-2021Q4",
            sku_id="VAN-TRAD-BBC-3.5",
            evaluated_at="2024-01-01T00:00:00Z",
        )
        before_start_utc = svc.evaluate_lot(
            lot_code="LOT-VR-2021Q4",
            sku_id="VAN-TRAD-BBC-3.5",
            evaluated_at="2023-12-31T23:59:59Z",
        )
        self.assertTrue(at_start_utc.blocked)
        self.assertFalse(before_start_utc.blocked)

    def test_invalid_reversed_interval_raises(self) -> None:
        bad = [
            {
                "lot_code": "LOT-BAD",
                "brand": "vandoren",
                "cut": "v12",
                "instrument": "bb_clarinet",
                "sku_id": "VAN-V12-BBC-3.0",
                "disposition": "BLOCKED_RECALL",
                "reason": "Invalid bounds",
                "valid_from": "2026-05-01T00:00:00Z",
                "valid_until": "2026-05-01T00:00:00Z",
            }
        ]
        with self.assertRaises(ValueError):
            DiscontinuedLotGateService.from_raw_records(bad)

    def test_empty_or_clean_lot_allowed(self) -> None:
        svc = DiscontinuedLotGateService.from_raw_records(_sample_records())
        clean = svc.evaluate_lot(lot_code="LOT-FRESH-2026Q2", sku_id="VAN-TRAD-BBC-3.5", evaluated_at="2026-06-01T00:00:00Z")
        self.assertFalse(clean.blocked)
        self.assertEqual(clean.disposition, LotDisposition.ALLOWED)

        empty = svc.evaluate_lot(lot_code="", sku_id="VAN-TRAD-BBC-3.5", evaluated_at="2026-06-01T00:00:00Z")
        self.assertFalse(empty.blocked)
        self.assertEqual(empty.disposition, LotDisposition.ALLOWED)

    def test_edition_invalidation_clears_lot_cache(self) -> None:
        svc = DiscontinuedLotGateService.from_raw_records(_sample_records(), edition_id="ed-1", config_hash="h1")
        d1 = svc.evaluate_lot(lot_code="LOT-VR-2021Q4", sku_id="VAN-TRAD-BBC-3.5", evaluated_at="2026-06-01T00:00:00Z")
        d2 = svc.evaluate_lot(lot_code="LOT-VR-2021Q4", sku_id="VAN-TRAD-BBC-3.5", evaluated_at="2026-06-01T00:00:00Z")
        self.assertFalse(d1.cache_hit)
        self.assertTrue(d2.cache_hit)
        cleared = svc.invalidate_edition("ed-2", "h2", rules=())
        self.assertEqual(cleared, 1)
        d3 = svc.evaluate_lot(lot_code="LOT-VR-2021Q4", sku_id="VAN-TRAD-BBC-3.5", evaluated_at="2026-06-01T00:00:00Z")
        self.assertFalse(d3.cache_hit)
        self.assertFalse(d3.blocked)


if __name__ == "__main__":
    unittest.main()
