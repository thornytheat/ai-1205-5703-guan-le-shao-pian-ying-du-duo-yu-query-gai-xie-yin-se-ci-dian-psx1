"""Data contracts for cane cut profiles, stiffness bands, and mouthpiece compatibility."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class CaneCutStyle(str, Enum):
    """Vamp filing geometry of the cane reed."""

    FILED = "filed"
    UNFILED = "unfiled"
    HYBRID = "hybrid"


class FacingLength(str, Enum):
    """Mouthpiece facing curve length classification."""

    SHORT = "short"
    MEDIUM = "medium"
    MEDIUM_LONG = "medium_long"
    LONG = "long"


class StrengthBand(str, Enum):
    """Coarse stiffness band preventing soft-to-hard mismatch."""

    SOFT = "SOFT"
    MEDIUM_SOFT = "MEDIUM_SOFT"
    MEDIUM = "MEDIUM"
    MEDIUM_HARD = "MEDIUM_HARD"
    HARD = "HARD"


class CutDiagnosticCode(str, Enum):
    """Explicit diagnostic codes emitted during cane normalization."""

    OK = "OK"
    DEFAULT_BRAND_ASSUMED = "DEFAULT_BRAND_ASSUMED"
    DEFAULT_CUT_ASSUMED = "DEFAULT_CUT_ASSUMED"
    DEFAULT_STRENGTH_ASSUMED = "DEFAULT_STRENGTH_ASSUMED"
    UNKNOWN_BRAND_CUT = "UNKNOWN_BRAND_CUT"
    STRENGTH_CLAMPED = "STRENGTH_CLAMPED"
    TIP_OPENING_TOO_OPEN = "TIP_OPENING_TOO_OPEN"
    TIP_OPENING_TOO_CLOSED = "TIP_OPENING_TOO_CLOSED"


@dataclass(frozen=True)
class CutGeometrySpec:
    """Calibration anchor points for a specific brand, cut, and instrument."""

    brand: str
    cut: str
    instrument: str
    cut_style: CaneCutStyle
    facing_default: FacingLength
    tip_thickness_mm: float
    heart_thickness_mm: float
    strength_anchors: tuple[tuple[float, float], ...]


@dataclass(frozen=True)
class NormalizedCaneProfile:
    """Calibrated mechanical reed profile aligned to mouthpiece geometry."""

    brand: str
    cut: str
    instrument: str
    cut_style: CaneCutStyle
    label_strength: float
    stiffness_index: float
    stiffness_band: StrengthBand
    tip_thickness_mm: float
    heart_thickness_mm: float
    compatible_tip_min_mm: float
    compatible_tip_max_mm: float
    recommended_facing: FacingLength
    mouthpiece_fit_score: float
    diagnostics: tuple[CutDiagnosticCode, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "brand": self.brand,
            "cut": self.cut,
            "instrument": self.instrument,
            "cut_style": self.cut_style.value,
            "label_strength": round(self.label_strength, 3),
            "stiffness_index": round(self.stiffness_index, 4),
            "stiffness_band": self.stiffness_band.value,
            "tip_thickness_mm": round(self.tip_thickness_mm, 4),
            "heart_thickness_mm": round(self.heart_thickness_mm, 4),
            "compatible_tip_min_mm": round(self.compatible_tip_min_mm, 3),
            "compatible_tip_max_mm": round(self.compatible_tip_max_mm, 3),
            "recommended_facing": self.recommended_facing.value,
            "mouthpiece_fit_score": round(self.mouthpiece_fit_score, 4),
            "diagnostics": [d.value for d in self.diagnostics],
        }
