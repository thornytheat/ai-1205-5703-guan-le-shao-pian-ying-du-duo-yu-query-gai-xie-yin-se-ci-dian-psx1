"""Data contracts for timbre logit scoring, calibration metrics, and OOD decisions."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class TimbreScoreStatus(str, Enum):
    """Decision state of acoustic timbre scoring and OOD gating."""

    SCORED = "SCORED"
    OOD_REJECTED = "OOD_REJECTED"
    EMPTY_CANDIDATES = "EMPTY_CANDIDATES"


@dataclass(frozen=True)
class CalibrationSummary:
    """Before/after Expected Calibration Error and negative log-likelihood metrics."""

    fitted_temperature: float
    raw_ece: float
    calibrated_ece: float
    raw_nll: float
    calibrated_nll: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "fitted_temperature": round(self.fitted_temperature, 6),
            "raw_ece": round(self.raw_ece, 6),
            "calibrated_ece": round(self.calibrated_ece, 6),
            "raw_nll": round(self.raw_nll, 6),
            "calibrated_nll": round(self.calibrated_nll, 6),
        }


@dataclass(frozen=True)
class TimbreCandidateScore:
    """Calibrated acoustic score for one candidate reed SKU."""

    sku_id: str
    raw_logit: float
    calibrated_prob: float
    timbre_alignment: float
    stiffness_penalty: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "sku_id": self.sku_id,
            "raw_logit": round(self.raw_logit, 6),
            "calibrated_prob": round(self.calibrated_prob, 6),
            "timbre_alignment": round(self.timbre_alignment, 4),
            "stiffness_penalty": round(self.stiffness_penalty, 4),
        }


@dataclass(frozen=True)
class TimbreScoreResult:
    """Complete acoustic scoring, energy OOD verdict, and ranked candidates."""

    status: TimbreScoreStatus
    edition_id: str
    config_hash: str
    temperature: float
    free_energy: float
    ood_energy_threshold: float
    feature_distance: float
    is_ood: bool
    ood_reason: str | None
    ranked_candidates: tuple[TimbreCandidateScore, ...]
    cache_hit: bool = False
    diagnostics: tuple[str, ...] = field(default_factory=tuple)
    calibration_id: str = ""
    calibration_hash: str = ""
    calibration_source: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "edition_id": self.edition_id,
            "config_hash": self.config_hash,
            "calibration_id": self.calibration_id,
            "calibration_version": self.calibration_id,
            "calibration_hash": self.calibration_hash,
            "calibration_source": self.calibration_source,
            "temperature": round(self.temperature, 4),
            "free_energy": round(self.free_energy, 6),
            "ood_energy_threshold": round(self.ood_energy_threshold, 4),
            "feature_distance": round(self.feature_distance, 4),
            "is_ood": self.is_ood,
            "ood_reason": self.ood_reason,
            "ranked_candidates": [c.to_dict() for c in self.ranked_candidates],
            "cache_hit": self.cache_hit,
            "diagnostics": list(self.diagnostics),
        }
