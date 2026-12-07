"""Unit tests for M5 timbre_logit_scorer including  and ."""

from __future__ import annotations

import math
import unittest

from musical_reed_query.timbre_logit_scorer import (
    TimbreLogitScorerService,
    TimbreScoreStatus,
)
from musical_reed_query.timbre_logit_scorer.acoustic_calibrator import (
    compute_free_energy,
    decimal_logsumexp_oracle,
    stabilized_logsumexp,
    stabilized_softmax,
)


def _sample_candidates() -> list[dict]:
    return [
        {
            "sku_id": "VAN-V12-BBC-3.5",
            "stiffness_index": 3.26,
            "timbre_vector": [0.38, 0.88, 0.76, 0.77, 0.88, 0.86],
        },
        {
            "sku_id": "DAD-RESC-BBC-3.5",
            "stiffness_index": 3.38,
            "timbre_vector": [0.35, 0.87, 0.78, 0.78, 0.86, 0.88],
        },
        {
            "sku_id": "RIC-ORG-BBC-2.5",
            "stiffness_index": 2.18,
            "timbre_vector": [0.68, 0.48, 0.42, 0.88, 0.54, 0.62],
        },
    ]


class TestTimbreLogitScorer(unittest.TestCase):
    """Numerical stability, calibration ECE, and energy OOD gating tests."""

    def test_anti_naive_extreme_logits_parity_with_decimal_oracle(self) -> None:
        """Naive exp(800) overflows, while stabilized logsumexp/softmax matches Decimal <1e-6."""
        extreme = [800.0, 799.2, -500.0]
        with self.assertRaises(OverflowError):
            _ = [math.exp(x) for x in extreme]

        lse = stabilized_logsumexp(extreme)
        oracle = decimal_logsumexp_oracle(extreme, precision=60)
        self.assertLess(abs(lse - oracle), 1e-6)

        probs = stabilized_softmax(extreme, temperature=1.0)
        self.assertTrue(all(math.isfinite(p) for p in probs))
        self.assertAlmostEqual(sum(probs), 1.0, places=9)
        self.assertGreater(probs[0], probs[1])
        self.assertEqual(probs[2], 0.0)

    def test_negative_extreme_logits_no_underflow_nan(self) -> None:
        """Deeply negative logits (-500) avoid 0/0 NaN in softmax."""
        neg = [-500.0, -501.0, -502.5]
        probs = stabilized_softmax(neg, temperature=1.2)
        self.assertTrue(all(math.isfinite(p) for p in probs))
        self.assertAlmostEqual(sum(probs), 1.0, places=9)

    def test_temperature_scaling_reduces_ece(self) -> None:
        """Overconfident logits calibrated by fitted temperature reduce ECE."""
        val_logits = [
            [6.0, 0.2, -1.0],
            [5.5, 4.8, -1.0],
            [6.2, 5.4, -0.8],
            [5.8, 0.4, -0.5],
            [4.9, 4.3, -1.2],
            [5.2, 4.7, -0.9],
        ]
        labels = [0, 1, 1, 0, 1, 1]
        svc = TimbreLogitScorerService()
        summary = svc.calibrate_temperature(val_logits, labels)
        self.assertGreater(summary.fitted_temperature, 1.0)
        self.assertLess(summary.calibrated_ece, summary.raw_ece)
        self.assertLessEqual(summary.calibrated_nll, summary.raw_nll)

    def test_ood_energy_rejection_on_low_coverage_and_anomalous_vector(self) -> None:
        """OOD queries trigger explicit OOD_REJECTED status via energy and feature distance."""
        svc = TimbreLogitScorerService(temperature=1.35, ood_energy_threshold=-1.45, ood_distance_threshold=3.2)
        in_dist = svc.score_candidates(
            target_timbre="dark_warm",
            target_stiffness=3.28,
            candidates=_sample_candidates(),
            lexical_coverage=1.0,
        )
        self.assertEqual(in_dist.status, TimbreScoreStatus.SCORED)
        self.assertFalse(in_dist.is_ood)

        ood_res = svc.score_candidates(
            target_timbre="bright_projecting",
            target_stiffness=3.0,
            candidates=_sample_candidates(),
            lexical_coverage=0.0,
            feature_vector=[-3.0, -3.0, 4.0, -2.0, -3.0, -2.0],
        )
        self.assertEqual(ood_res.status, TimbreScoreStatus.OOD_REJECTED)
        self.assertTrue(ood_res.is_ood)
        self.assertIsNotNone(ood_res.ood_reason)

    def test_empty_candidates_and_non_finite_logits(self) -> None:
        svc = TimbreLogitScorerService()
        empty_res = svc.score_candidates(
            target_timbre="dark_warm",
            target_stiffness=3.0,
            candidates=[],
            lexical_coverage=1.0,
        )
        self.assertEqual(empty_res.status, TimbreScoreStatus.EMPTY_CANDIDATES)
        with self.assertRaises(ValueError):
            stabilized_logsumexp([1.0, float("nan")])
        self.assertLess(compute_free_energy([3.0, 1.0], temperature=1.0), 0.0)

    def test_cache_invalidation_on_edition_switch(self) -> None:
        svc = TimbreLogitScorerService(edition_id="ed-1", config_hash="h1")
        r1 = svc.score_candidates(target_timbre="dark_warm", target_stiffness=3.3, candidates=_sample_candidates())
        r2 = svc.score_candidates(target_timbre="dark_warm", target_stiffness=3.3, candidates=_sample_candidates())
        self.assertFalse(r1.cache_hit)
        self.assertTrue(r2.cache_hit)
        cleared = svc.invalidate_edition("ed-2", "h2", temperature=1.8)
        self.assertEqual(cleared, 1)
        r3 = svc.score_candidates(target_timbre="dark_warm", target_stiffness=3.3, candidates=_sample_candidates())
        self.assertFalse(r3.cache_hit)
        self.assertAlmostEqual(r3.temperature, 1.8, places=4)


if __name__ == "__main__":
    unittest.main()
