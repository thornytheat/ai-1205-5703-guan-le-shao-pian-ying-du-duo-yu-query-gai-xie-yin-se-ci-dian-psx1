"""Public service facade for M2 cane cut and stiffness normalization."""

from __future__ import annotations

from .contracts import NormalizedCaneProfile
from .profile_mapper import (
    CUT_SPECS,
    invert_stiffness_to_label,
    normalize_cane_profile,
)


class CaneCutNormalizerService:
    """Stateless normalization service translating brand/cut labels into continuous stiffness profiles."""

    def normalize(
        self,
        *,
        brand: str | None,
        cut: str | None,
        instrument: str | None,
        strength_value: float | None,
        mouthpiece_tip_mm: float | None = None,
        mouthpiece_facing: str | None = None,
    ) -> NormalizedCaneProfile:
        """Compute calibrated stiffness, compatible tip opening window, and fit diagnostics."""
        return normalize_cane_profile(
            brand=brand,
            cut=cut,
            instrument=instrument,
            strength_value=strength_value,
            mouthpiece_tip_mm=mouthpiece_tip_mm,
            mouthpiece_facing=mouthpiece_facing,
        )

    def equivalent_strength_for(
        self,
        *,
        stiffness_index: float,
        target_brand: str,
        target_cut: str,
        instrument: str,
    ) -> float | None:
        """Invert the calibration curve to recommend the closest label strength on another brand."""
        return invert_stiffness_to_label(
            target_brand=target_brand,
            target_cut=target_cut,
            instrument=instrument,
            target_stiffness=stiffness_index,
        )

    def supported_cuts(self) -> list[dict[str, str]]:
        """Return registered brand/cut/instrument geometry specifications."""
        return [
            {
                "brand": s.brand,
                "cut": s.cut,
                "instrument": s.instrument,
                "cut_style": s.cut_style.value,
            }
            for s in CUT_SPECS
        ]
