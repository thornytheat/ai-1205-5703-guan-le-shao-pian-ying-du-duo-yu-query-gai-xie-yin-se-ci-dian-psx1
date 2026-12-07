"""Unit tests for M2 cane_cut_normalizer stiffness calibration and mouthpiece physics."""

from __future__ import annotations

import unittest

from musical_reed_query.cane_cut_normalizer import (
    CaneCutNormalizerService,
    CaneCutStyle,
    CutDiagnosticCode,
    FacingLength,
    StrengthBand,
)


class TestCaneCutNormalizer(unittest.TestCase):
    """Contract and physics-boundary tests for cane cut and stiffness normalization."""

    def setUp(self) -> None:
        self.svc = CaneCutNormalizerService()

    def test_v12_softer_than_traditional_at_same_label(self) -> None:
        trad = self.svc.normalize(brand="vandoren", cut="traditional", instrument="bb_clarinet", strength_value=3.5)
        v12 = self.svc.normalize(brand="vandoren", cut="v12", instrument="bb_clarinet", strength_value=3.5)
        self.assertGreater(trad.stiffness_index, v12.stiffness_index)
        self.assertEqual(trad.cut_style, CaneCutStyle.FILED)
        self.assertEqual(v12.cut_style, CaneCutStyle.FILED)
        self.assertEqual(v12.stiffness_band, StrengthBand.MEDIUM_HARD)

    def test_quarter_strength_piecewise_interpolation_and_inversion(self) -> None:
        prof = self.svc.normalize(brand="gonzalez", cut="fof", instrument="bb_clarinet", strength_value=3.25)
        self.assertAlmostEqual(prof.stiffness_index, 3.12, places=3)
        inv = self.svc.equivalent_strength_for(
            stiffness_index=prof.stiffness_index,
            target_brand="vandoren",
            target_cut="v12",
            instrument="bb_clarinet",
        )
        self.assertIsNotNone(inv)
        self.assertGreater(inv or 0.0, 3.2)
        self.assertLess(inv or 0.0, 3.5)

    def test_mouthpiece_tip_opening_too_open_and_too_closed(self) -> None:
        too_open = self.svc.normalize(
            brand="vandoren",
            cut="traditional",
            instrument="bb_clarinet",
            strength_value=3.5,
            mouthpiece_tip_mm=1.30,
            mouthpiece_facing="medium",
        )
        self.assertIn(CutDiagnosticCode.TIP_OPENING_TOO_OPEN, too_open.diagnostics)
        self.assertLess(too_open.mouthpiece_fit_score, 0.5)

        too_closed = self.svc.normalize(
            brand="vandoren",
            cut="traditional",
            instrument="bb_clarinet",
            strength_value=2.0,
            mouthpiece_tip_mm=0.98,
            mouthpiece_facing="short",
        )
        self.assertIn(CutDiagnosticCode.TIP_OPENING_TOO_CLOSED, too_closed.diagnostics)
        self.assertLess(too_closed.mouthpiece_fit_score, 0.5)

    def test_alto_sax_unfiled_java_green_profile(self) -> None:
        prof = self.svc.normalize(
            brand="vandoren",
            cut="java_green",
            instrument="alto_sax",
            strength_value=2.5,
            mouthpiece_tip_mm=1.95,
        )
        self.assertEqual(prof.cut_style, CaneCutStyle.UNFILED)
        self.assertEqual(prof.recommended_facing, FacingLength.LONG)
        self.assertGreater(prof.mouthpiece_fit_score, 0.7)

    def test_missing_fields_and_clamped_strength_diagnostics(self) -> None:
        prof = self.svc.normalize(
            brand=None,
            cut=None,
            instrument=None,
            strength_value=8.5,
        )
        self.assertIn(CutDiagnosticCode.DEFAULT_BRAND_ASSUMED, prof.diagnostics)
        self.assertIn(CutDiagnosticCode.DEFAULT_CUT_ASSUMED, prof.diagnostics)
        self.assertIn(CutDiagnosticCode.STRENGTH_CLAMPED, prof.diagnostics)
        self.assertAlmostEqual(prof.label_strength, 5.5, places=3)

    def test_unknown_brand_cut_falls_back_with_explicit_diagnostic(self) -> None:
        prof = self.svc.normalize(
            brand="mystery_cane",
            cut="custom_cut",
            instrument="bb_clarinet",
            strength_value=3.0,
        )
        self.assertIn(CutDiagnosticCode.UNKNOWN_BRAND_CUT, prof.diagnostics)
        self.assertAlmostEqual(prof.stiffness_index, 3.0, places=3)
        self.assertGreaterEqual(len(self.svc.supported_cuts()), 10)


if __name__ == "__main__":
    unittest.main()
