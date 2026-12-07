"""System adjudication of whether an online fine-tune may take effect independently."""

from __future__ import annotations

from datetime import datetime, timezone
import uuid
from typing import Any

from musical_reed_query.reed_dict_publisher.contracts import LexiconEditionRecord

from .calibration_store import SqliteCalibrationStore
from .contracts import (
    AdjudicationMode,
    CalibrationAdjudication,
    CalibrationSource,
    CalibrationStatus,
    CalibrationVersion,
    GovernanceConfig,
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_online_calibration_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")[:-3]
    return f"CAL-ONLINE-{stamp}-{uuid.uuid4().hex[:6]}"


class CalibrationGovernor:
    """Pure rule engine plus persistence orchestration for calibration versions."""

    def __init__(
        self,
        store: SqliteCalibrationStore,
        config: GovernanceConfig | dict[str, Any] | None = None,
        *,
        clock: Any = None,
    ) -> None:
        self.store = store
        self.config = config if isinstance(config, GovernanceConfig) else GovernanceConfig.from_dict(config or {})
        self._clock = clock or _utc_now_iso

    def bundled_calibration(self, edition: LexiconEditionRecord) -> CalibrationVersion:
        """Reconstruct the deterministic calibration version bundled with an edition."""
        policy = edition.payload.get("policy", {}) if isinstance(edition.payload, dict) else {}
        family = str(policy.get("calibration_id", "reed-cal"))
        calibration_id = f"{family}-bundled-v{edition.version_num:03d}"
        temperature = float(policy.get("temperature", 1.35))
        ood_energy_threshold = float(policy.get("ood_energy_threshold", -1.45))
        ood_distance_threshold = float(policy.get("ood_distance_threshold", 3.2))
        calibration_hash = CalibrationVersion.compute_hash(
            source=CalibrationSource.BUNDLED,
            based_edition_id=edition.edition_id,
            based_config_hash=edition.config_hash,
            temperature=temperature,
            ood_energy_threshold=ood_energy_threshold,
            ood_distance_threshold=ood_distance_threshold,
            evidence={"bundled": True, "edition_version_num": edition.version_num},
        )
        return CalibrationVersion(
            calibration_id=calibration_id,
            source=CalibrationSource.BUNDLED,
            based_edition_id=edition.edition_id,
            based_config_hash=edition.config_hash,
            temperature=temperature,
            ood_energy_threshold=ood_energy_threshold,
            ood_distance_threshold=ood_distance_threshold,
            calibration_hash=calibration_hash,
            status=CalibrationStatus.ACTIVE,
            decision_mode=AdjudicationMode.BUNDLED_RELEASE.value,
            decision_reasons=("CAL_BUNDLED_WITH_DICTIONARY_EDITION",),
            notes=f"Calibration bundled with dictionary edition {edition.edition_id}",
            evidence={"bundled": True, "edition_version_num": edition.version_num},
            created_at_utc=edition.created_at_utc,
            decided_at_utc=edition.created_at_utc,
            activated_at_utc=edition.created_at_utc,
        )

    def adjudicate(
        self,
        proposal: CalibrationVersion,
        *,
        active_edition: LexiconEditionRecord,
        bundled: CalibrationVersion,
    ) -> CalibrationAdjudication:
        """Evaluate every gate and return the system ruling without persisting anything."""
        cfg = self.config
        reasons: list[str] = []
        gates: dict[str, Any] = {}

        gates["governance_enabled"] = cfg.allow_independent_online
        gates["base_edition_match"] = (
            proposal.based_edition_id == active_edition.edition_id
            and proposal.based_config_hash == active_edition.config_hash
        )
        gates["temperature_in_bounds"] = (
            proposal.temperature == proposal.temperature  # NaN guard
            and cfg.temperature_min <= proposal.temperature <= cfg.temperature_max
        )
        temp_drift = abs(proposal.temperature - bundled.temperature)
        gates["temperature_drift"] = round(temp_drift, 6)
        gates["temperature_drift_within_limit"] = temp_drift <= cfg.max_temperature_delta_from_bundled + 1e-9
        gates["sample_count"] = proposal.sample_count
        gates["min_samples"] = cfg.min_validation_samples
        gates["samples_sufficient"] = proposal.sample_count >= cfg.min_validation_samples

        ece_ok = True
        if proposal.raw_ece is not None and proposal.calibrated_ece is not None:
            ece_regression = proposal.calibrated_ece - proposal.raw_ece
            ece_improvement = proposal.raw_ece - proposal.calibrated_ece
            gates["ece_raw"] = round(proposal.raw_ece, 6)
            gates["ece_calibrated"] = round(proposal.calibrated_ece, 6)
            gates["ece_improvement"] = round(ece_improvement, 6)
            gates["max_ece_regression"] = cfg.max_ece_regression
            gates["min_ece_improvement"] = cfg.min_ece_improvement
            ece_ok = (
                ece_regression <= cfg.max_ece_regression + 1e-12
                and ece_improvement + 1e-12 >= cfg.min_ece_improvement
            )
            gates["ece_gate_passed"] = ece_ok

        nll_ok = True
        if (
            cfg.require_nll_improvement
            and proposal.raw_nll is not None
            and proposal.calibrated_nll is not None
        ):
            nll_ok = proposal.calibrated_nll <= proposal.raw_nll + 1e-12
            gates["nll_gate_passed"] = nll_ok

        # Hard safety / compatibility failures -> rejected outright.
        hard_failures: list[str] = []
        if not gates["base_edition_match"]:
            hard_failures.append("CAL_BASE_EDITION_MISMATCH")
        if not gates["temperature_in_bounds"]:
            hard_failures.append("CAL_TEMPERATURE_OUT_OF_BOUNDS")
        if not gates["temperature_drift_within_limit"]:
            hard_failures.append("CAL_TEMPERATURE_DRIFT_EXCEEDED")
        if not ece_ok:
            hard_failures.append("CAL_ECE_GATE_FAILED")
        if not nll_ok:
            hard_failures.append("CAL_NLL_GATE_FAILED")

        if hard_failures:
            reasons.extend(hard_failures)
            return CalibrationAdjudication(
                mode=AdjudicationMode.REJECTED,
                accepted=False,
                activated=False,
                calibration=proposal,
                reasons=tuple(reasons),
                gate_results=gates,
                decided_at_utc=self._clock(),
            )

        # Policy switch or weak evidence -> the calibration may only ride the next dictionary release.
        deferred: list[str] = []
        if not cfg.allow_independent_online:
            deferred.append("CAL_GOVERNANCE_INDEPENDENT_DISABLED")
        if not gates["samples_sufficient"]:
            deferred.append("CAL_INSUFFICIENT_VALIDATION_SAMPLES")

        if deferred:
            reasons.extend(deferred)
            reasons.append("CAL_WILL_BUNDLE_WITH_NEXT_EDITION")
            return CalibrationAdjudication(
                mode=AdjudicationMode.BUNDLED_RELEASE,
                accepted=True,
                activated=False,
                calibration=proposal,
                reasons=tuple(reasons),
                gate_results=gates,
                decided_at_utc=self._clock(),
            )

        reasons.append("CAL_INDEPENDENT_ACTIVATION_APPROVED")
        return CalibrationAdjudication(
            mode=AdjudicationMode.INDEPENDENT_ACTIVATION,
            accepted=True,
            activated=True,
            calibration=proposal,
            reasons=tuple(reasons),
            gate_results=gates,
            decided_at_utc=self._clock(),
        )

    def submit_finetune(
        self,
        *,
        active_edition: LexiconEditionRecord,
        temperature: float,
        sample_count: int = 0,
        raw_ece: float | None = None,
        calibrated_ece: float | None = None,
        raw_nll: float | None = None,
        calibrated_nll: float | None = None,
        evidence: dict[str, Any] | None = None,
        notes: str = "",
        calibration_id: str | None = None,
        ood_energy_threshold: float | None = None,
        ood_distance_threshold: float | None = None,
        actor: str = "online_tuner",
    ) -> CalibrationAdjudication:
        """Register a fine-tune proposal, run the system adjudication, and activate if approved."""
        bundled = self.bundled_calibration(active_edition)
        temp = float(temperature)
        energy_th = float(
            ood_energy_threshold if ood_energy_threshold is not None else bundled.ood_energy_threshold
        )
        dist_th = float(
            ood_distance_threshold if ood_distance_threshold is not None else bundled.ood_distance_threshold
        )
        now_iso = self._clock()
        cal_id = calibration_id or new_online_calibration_id()
        cal_hash = CalibrationVersion.compute_hash(
            source=CalibrationSource.ONLINE_FINETUNE,
            based_edition_id=active_edition.edition_id,
            based_config_hash=active_edition.config_hash,
            temperature=temp,
            ood_energy_threshold=energy_th,
            ood_distance_threshold=dist_th,
            evidence={**(evidence or {}), "actor": actor},
        )
        proposal = CalibrationVersion(
            calibration_id=cal_id,
            source=CalibrationSource.ONLINE_FINETUNE,
            based_edition_id=active_edition.edition_id,
            based_config_hash=active_edition.config_hash,
            temperature=temp,
            ood_energy_threshold=energy_th,
            ood_distance_threshold=dist_th,
            calibration_hash=cal_hash,
            status=CalibrationStatus.STAGED,
            sample_count=int(sample_count),
            raw_ece=raw_ece,
            calibrated_ece=calibrated_ece,
            raw_nll=raw_nll,
            calibrated_nll=calibrated_nll,
            notes=notes,
            evidence={**(evidence or {}), "actor": actor},
            created_at_utc=now_iso,
        )
        self.store.insert(proposal)

        decision = self.adjudicate(proposal, active_edition=active_edition, bundled=bundled)
        decided_at = decision.decided_at_utc

        if decision.mode == AdjudicationMode.INDEPENDENT_ACTIVATION:
            activated_record = CalibrationVersion(
                **{**proposal.__dict__, "status": CalibrationStatus.ACTIVE,
                   "decision_mode": decision.mode.value,
                   "decision_reasons": decision.reasons,
                   "gate_results": dict(decision.gate_results),
                   "decided_at_utc": decided_at,
                   "activated_at_utc": decided_at}
            )
            self.store.update_decision(
                cal_id,
                status=CalibrationStatus.ACTIVE,
                decision_mode=decision.mode.value,
                reasons=decision.reasons,
                gate_results=decision.gate_results,
                decided_at_utc=decided_at,
                activated_at_utc=decided_at,
            )
            self.store.set_active(cal_id, activated_at_utc=decided_at)
            return CalibrationAdjudication(
                mode=decision.mode,
                accepted=True,
                activated=True,
                calibration=activated_record,
                reasons=decision.reasons,
                gate_results=decision.gate_results,
                decided_at_utc=decided_at,
            )

        if decision.mode == AdjudicationMode.BUNDLED_RELEASE:
            staged = CalibrationVersion(
                **{**proposal.__dict__, "status": CalibrationStatus.STAGED,
                   "decision_mode": decision.mode.value,
                   "decision_reasons": decision.reasons,
                   "gate_results": dict(decision.gate_results),
                   "decided_at_utc": decided_at}
            )
            self.store.update_decision(
                cal_id,
                status=CalibrationStatus.STAGED,
                decision_mode=decision.mode.value,
                reasons=decision.reasons,
                gate_results=decision.gate_results,
                decided_at_utc=decided_at,
            )
            return CalibrationAdjudication(
                mode=decision.mode,
                accepted=True,
                activated=False,
                calibration=staged,
                reasons=decision.reasons,
                gate_results=decision.gate_results,
                decided_at_utc=decided_at,
            )

        rejected = CalibrationVersion(
            **{**proposal.__dict__, "status": CalibrationStatus.REJECTED,
               "decision_mode": decision.mode.value,
               "decision_reasons": decision.reasons,
               "gate_results": dict(decision.gate_results),
               "decided_at_utc": decided_at}
        )
        self.store.update_decision(
            cal_id,
            status=CalibrationStatus.REJECTED,
            decision_mode=decision.mode.value,
            reasons=decision.reasons,
            gate_results=decision.gate_results,
            decided_at_utc=decided_at,
        )
        return CalibrationAdjudication(
            mode=decision.mode,
            accepted=False,
            activated=False,
            calibration=rejected,
            reasons=decision.reasons,
            gate_results=decision.gate_results,
            decided_at_utc=decided_at,
        )


class CalibrationGovernanceService:
    """Facade combining the calibration registry store and the adjudication governor."""

    def __init__(
        self,
        db_path: str | Any,
        config: GovernanceConfig | dict[str, Any] | None = None,
    ) -> None:
        self.store = SqliteCalibrationStore(db_path)
        self.config = config if isinstance(config, GovernanceConfig) else GovernanceConfig.from_dict(config or {})
        self.governor = CalibrationGovernor(self.store, self.config)

    def bundled_for(self, edition: LexiconEditionRecord) -> CalibrationVersion:
        return self.governor.bundled_calibration(edition)

    def active_online(self) -> CalibrationVersion | None:
        return self.store.get_active()

    def effective_for(self, edition: LexiconEditionRecord) -> CalibrationVersion:
        """Return the calibration basis currently in force for the given dictionary edition."""
        online = self.store.get_active()
        if (
            online is not None
            and online.source == CalibrationSource.ONLINE_FINETUNE
            and online.status == CalibrationStatus.ACTIVE
            and online.based_edition_id == edition.edition_id
            and online.based_config_hash == edition.config_hash
        ):
            return online
        return self.bundled_for(edition)

    def restore_on_startup(self, edition: LexiconEditionRecord) -> CalibrationVersion:
        """Reload persisted online calibration after restart when still compatible; else bundled."""
        online = self.store.get_active()
        if online is not None and (
            online.based_edition_id != edition.edition_id
            or online.based_config_hash != edition.config_hash
            or online.status != CalibrationStatus.ACTIVE
        ):
            self.store.retire_active()
            return self.bundled_for(edition)
        if online is not None:
            return online
        return self.bundled_for(edition)

    def reset_to_bundled(self, edition: LexiconEditionRecord) -> CalibrationVersion:
        """Dictionary switch: retire any standalone online calibration and use the bundled one."""
        self.store.retire_active()
        return self.bundled_for(edition)

    def submit_finetune(self, **kwargs: Any) -> CalibrationAdjudication:
        return self.governor.submit_finetune(**kwargs)

    def get(self, calibration_id: str) -> CalibrationVersion | None:
        return self.store.get(calibration_id)

    def list_versions(self) -> list[CalibrationVersion]:
        return self.store.list_versions()
