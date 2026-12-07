"""Contracts for the independent calibration version axis and system adjudication."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from musical_reed_query.core import canonical_json_hash


class CalibrationSource(str, Enum):
    """Provenance of a calibration version.

    ``BUNDLED`` calibration is released together with a dictionary edition;
    ``ONLINE_FINETUNE`` is produced by online fine-tuning and may, after the
    system adjudication gates pass, take effect independently of a dictionary
    release.
    """

    BUNDLED = "BUNDLED"
    ONLINE_FINETUNE = "ONLINE_FINETUNE"


class CalibrationStatus(str, Enum):
    """Lifecycle status of a persisted calibration version."""

    STAGED = "STAGED"
    ACTIVE = "ACTIVE"
    SUPERSEDED = "SUPERSEDED"
    REJECTED = "REJECTED"


class AdjudicationMode(str, Enum):
    """The system's verdict on how a proposed calibration may take effect."""

    INDEPENDENT_ACTIVATION = "INDEPENDENT_ACTIVATION"
    BUNDLED_RELEASE = "BUNDLED_RELEASE"
    REJECTED = "REJECTED"


@dataclass(frozen=True)
class GovernanceConfig:
    """Deterministic gates under which an online fine-tune may activate alone."""

    allow_independent_online: bool = True
    min_validation_samples: int = 1
    min_ece_improvement: float = 0.0
    max_ece_regression: float = 0.02
    require_nll_improvement: bool = False
    temperature_min: float = 0.2
    temperature_max: float = 6.0
    max_temperature_delta_from_bundled: float = 0.9

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> "GovernanceConfig":
        raw = raw or {}
        return cls(
            allow_independent_online=bool(raw.get("allow_independent_online", True)),
            min_validation_samples=int(raw.get("min_validation_samples", 1)),
            min_ece_improvement=float(raw.get("min_ece_improvement", 0.0)),
            max_ece_regression=float(raw.get("max_ece_regression", 0.02)),
            require_nll_improvement=bool(raw.get("require_nll_improvement", False)),
            temperature_min=float(raw.get("temperature_min", 0.2)),
            temperature_max=float(raw.get("temperature_max", 6.0)),
            max_temperature_delta_from_bundled=float(
                raw.get("max_temperature_delta_from_bundled", 0.9)
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "allow_independent_online": self.allow_independent_online,
            "min_validation_samples": self.min_validation_samples,
            "min_ece_improvement": self.min_ece_improvement,
            "max_ece_regression": self.max_ece_regression,
            "require_nll_improvement": self.require_nll_improvement,
            "temperature_min": self.temperature_min,
            "temperature_max": self.temperature_max,
            "max_temperature_delta_from_bundled": self.max_temperature_delta_from_bundled,
        }


@dataclass(frozen=True)
class CalibrationVersion:
    """An immutable calibration edition (校准版次) bound to a dictionary edition axis."""

    calibration_id: str
    source: CalibrationSource
    based_edition_id: str
    based_config_hash: str
    temperature: float
    ood_energy_threshold: float
    ood_distance_threshold: float
    calibration_hash: str
    status: CalibrationStatus = CalibrationStatus.STAGED
    sample_count: int = 0
    raw_ece: float | None = None
    calibrated_ece: float | None = None
    raw_nll: float | None = None
    calibrated_nll: float | None = None
    decision_mode: str = ""
    decision_reasons: tuple[str, ...] = ()
    notes: str = ""
    evidence: dict[str, Any] = field(default_factory=dict)
    gate_results: dict[str, Any] = field(default_factory=dict)
    created_at_utc: str = ""
    decided_at_utc: str | None = None
    activated_at_utc: str | None = None

    @staticmethod
    def compute_hash(
        *,
        source: CalibrationSource | str,
        based_edition_id: str,
        based_config_hash: str,
        temperature: float,
        ood_energy_threshold: float,
        ood_distance_threshold: float,
        evidence: dict[str, Any] | None = None,
    ) -> str:
        """Stable identity hash over the effective calibration parameters and basis."""
        return canonical_json_hash(
            {
                "source": source.value if isinstance(source, CalibrationSource) else str(source),
                "based_edition_id": based_edition_id,
                "based_config_hash": based_config_hash,
                "temperature": round(float(temperature), 9),
                "ood_energy_threshold": round(float(ood_energy_threshold), 9),
                "ood_distance_threshold": round(float(ood_distance_threshold), 9),
                "evidence": evidence or {},
            }
        )

    def params(self) -> dict[str, float]:
        return {
            "temperature": self.temperature,
            "ood_energy_threshold": self.ood_energy_threshold,
            "ood_distance_threshold": self.ood_distance_threshold,
        }

    def basis_dict(self) -> dict[str, Any]:
        """The compact version basis written onto every inspection receipt."""
        return {
            "calibration_id": self.calibration_id,
            "calibration_version": self.calibration_id,
            "calibration_hash": self.calibration_hash,
            "calibration_source": self.source.value if isinstance(self.source, CalibrationSource) else str(self.source),
            "based_edition_id": self.based_edition_id,
            "based_config_hash": self.based_config_hash,
            "temperature": round(self.temperature, 6),
            "ood_energy_threshold": round(self.ood_energy_threshold, 4),
            "ood_distance_threshold": round(self.ood_distance_threshold, 4),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "calibration_id": self.calibration_id,
            "calibration_version": self.calibration_id,
            "source": self.source.value if isinstance(self.source, CalibrationSource) else str(self.source),
            "status": self.status.value if isinstance(self.status, CalibrationStatus) else str(self.status),
            "based_edition_id": self.based_edition_id,
            "based_config_hash": self.based_config_hash,
            "calibration_hash": self.calibration_hash,
            "temperature": round(self.temperature, 6),
            "ood_energy_threshold": round(self.ood_energy_threshold, 4),
            "ood_distance_threshold": round(self.ood_distance_threshold, 4),
            "sample_count": self.sample_count,
            "raw_ece": self.raw_ece,
            "calibrated_ece": self.calibrated_ece,
            "raw_nll": self.raw_nll,
            "calibrated_nll": self.calibrated_nll,
            "decision_mode": self.decision_mode,
            "decision_reasons": list(self.decision_reasons),
            "notes": self.notes,
            "evidence": self.evidence,
            "gate_results": self.gate_results,
            "created_at_utc": self.created_at_utc,
            "decided_at_utc": self.decided_at_utc,
            "activated_at_utc": self.activated_at_utc,
        }


@dataclass(frozen=True)
class CalibrationAdjudication:
    """The system's ruling on an online fine-tune proposal."""

    mode: AdjudicationMode
    accepted: bool
    activated: bool
    calibration: CalibrationVersion | None
    reasons: tuple[str, ...]
    gate_results: dict[str, Any]
    decided_at_utc: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode.value,
            "accepted": self.accepted,
            "activated": self.activated,
            "calibration": self.calibration.to_dict() if self.calibration is not None else None,
            "reasons": list(self.reasons),
            "gate_results": dict(self.gate_results),
            "decided_at_utc": self.decided_at_utc,
        }
