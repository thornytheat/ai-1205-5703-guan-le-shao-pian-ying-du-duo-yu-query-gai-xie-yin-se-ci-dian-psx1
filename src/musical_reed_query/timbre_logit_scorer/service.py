"""Public service facade for M5 timbre logit scoring, calibration, and OOD gating."""

from __future__ import annotations

import math
from typing import Any, Sequence

from .acoustic_calibrator import (
    TIMBRE_ARCHETYPES,
    compute_free_energy,
    cosine_similarity,
    fit_temperature_scaling,
    stabilized_softmax,
)
from .contracts import (
    CalibrationSummary,
    TimbreCandidateScore,
    TimbreScoreResult,
    TimbreScoreStatus,
)


class TimbreLogitScorerService:
    """Computes calibrated acoustic ranking probabilities and rejects OOD inputs via energy gating."""

    def __init__(
        self,
        *,
        edition_id: str = "reed-lexicon-2026.01",
        config_hash: str = "default",
        temperature: float = 1.35,
        ood_energy_threshold: float = -1.45,
        ood_distance_threshold: float = 3.2,
        calibration_id: str = "bundled-default",
        calibration_hash: str = "default",
        calibration_source: str = "BUNDLED",
    ) -> None:
        self._edition_id = edition_id
        self._config_hash = config_hash
        self._temperature = temperature
        self._ood_energy_threshold = ood_energy_threshold
        self._ood_distance_threshold = ood_distance_threshold
        self._calibration_id = calibration_id
        self._calibration_hash = calibration_hash
        self._calibration_source = calibration_source
        self._cache: dict[tuple[str, str, str, str, str], TimbreScoreResult] = {}
        self._invalidation_count = 0

    def apply_calibration(
        self,
        *,
        calibration_id: str,
        calibration_hash: str,
        calibration_source: str = "ONLINE_FINETUNE",
        temperature: float | None = None,
        ood_energy_threshold: float | None = None,
        ood_distance_threshold: float | None = None,
    ) -> int:
        """Bind an explicit calibration version (bundled or adjudicated online fine-tune).

        Clears the score cache because probabilities depend on the calibration parameters;
        the dictionary axis ``(edition_id, config_hash)`` is intentionally left untouched so
        a standalone calibration activation never mutates the pinned dictionary edition.
        """
        cleared = len(self._cache)
        self._cache.clear()
        self._calibration_id = str(calibration_id)
        self._calibration_hash = str(calibration_hash)
        self._calibration_source = str(calibration_source)
        if temperature is not None:
            self._temperature = float(temperature)
        if ood_energy_threshold is not None:
            self._ood_energy_threshold = float(ood_energy_threshold)
        if ood_distance_threshold is not None:
            self._ood_distance_threshold = float(ood_distance_threshold)
        return cleared

    def calibration_identity(self) -> dict[str, str]:
        """Return the calibration version currently bound to this scorer."""
        return {
            "calibration_id": self._calibration_id,
            "calibration_hash": self._calibration_hash,
            "calibration_source": self._calibration_source,
        }

    def invalidate_edition(
        self,
        edition_id: str,
        config_hash: str,
        *,
        temperature: float | None = None,
        ood_energy_threshold: float | None = None,
        ood_distance_threshold: float | None = None,
    ) -> int:
        """Invalidate cached timbre distributions when dictionary/calibration parameters change."""
        cleared = len(self._cache)
        self._cache.clear()
        self._edition_id = edition_id
        self._config_hash = config_hash
        # A dictionary switch always falls back to the calibration bundled with the new edition;
        # the governance layer re-applies the concrete bundled CalibrationVersion immediately after.
        self._calibration_id = f"BUNDLED:{edition_id}"
        self._calibration_hash = config_hash
        self._calibration_source = "BUNDLED"
        if temperature is not None:
            self._temperature = temperature
        if ood_energy_threshold is not None:
            self._ood_energy_threshold = ood_energy_threshold
        if ood_distance_threshold is not None:
            self._ood_distance_threshold = ood_distance_threshold
        self._invalidation_count += 1
        return cleared

    def calibrate_temperature(
        self,
        logits_batch: Sequence[Sequence[float]],
        labels: Sequence[int],
    ) -> CalibrationSummary:
        """Fit temperature scaling on validation logits and update active service temperature."""
        summary = fit_temperature_scaling(logits_batch, labels)
        self._temperature = summary.fitted_temperature
        self._cache.clear()
        return summary

    def score_candidates(
        self,
        *,
        target_timbre: str,
        target_stiffness: float,
        candidates: Sequence[dict[str, Any]],
        lexical_coverage: float = 1.0,
        feature_vector: Sequence[float] | None = None,
    ) -> TimbreScoreResult:
        """Score candidate SKUs, calibrate probabilities, and gate OOD queries by free energy."""
        if not candidates:
            return TimbreScoreResult(
                status=TimbreScoreStatus.EMPTY_CANDIDATES,
                edition_id=self._edition_id,
                config_hash=self._config_hash,
                temperature=self._temperature,
                free_energy=0.0,
                ood_energy_threshold=self._ood_energy_threshold,
                feature_distance=999.0,
                is_ood=True,
                ood_reason="No reed candidates available",
                ranked_candidates=(),
                calibration_id=self._calibration_id,
                calibration_hash=self._calibration_hash,
                calibration_source=self._calibration_source,
            )

        cand_sig = "|".join(str(c["sku_id"]) for c in candidates)
        cache_sig = f"{target_timbre}:{target_stiffness:.3f}:{lexical_coverage:.2f}:{cand_sig}"
        cache_key = (
            self._edition_id,
            self._config_hash,
            self._calibration_id,
            self._calibration_hash,
            cache_sig,
        )
        if cache_key in self._cache:
            cached = self._cache[cache_key]
            return TimbreScoreResult(
                status=cached.status,
                edition_id=cached.edition_id,
                config_hash=cached.config_hash,
                temperature=cached.temperature,
                free_energy=cached.free_energy,
                ood_energy_threshold=cached.ood_energy_threshold,
                feature_distance=cached.feature_distance,
                is_ood=cached.is_ood,
                ood_reason=cached.ood_reason,
                ranked_candidates=cached.ranked_candidates,
                cache_hit=True,
                diagnostics=cached.diagnostics,
                calibration_id=cached.calibration_id,
                calibration_hash=cached.calibration_hash,
                calibration_source=cached.calibration_source,
            )

        query_vec = tuple(feature_vector) if feature_vector is not None else TIMBRE_ARCHETYPES.get(
            target_timbre,
            TIMBRE_ARCHETYPES["balanced_orchestral"],
        )

        raw_logits: list[float] = []
        alignments: list[float] = []
        penalties: list[float] = []
        min_l2 = float("inf")

        for cand in candidates:
            sku_vec = tuple(float(x) for x in cand["timbre_vector"])
            align = cosine_similarity(query_vec, sku_vec)
            stiff_pen = ((float(cand["stiffness_index"]) - target_stiffness) ** 2) * 2.4
            dist = math.sqrt(sum((a - b) ** 2 for a, b in zip(query_vec, sku_vec)))
            min_l2 = min(min_l2, dist)
            # Low lexical coverage shifts logits sharply down into the OOD energy band
            lex_term = 3.2 * (lexical_coverage - 0.5)
            logit = 2.6 * align + lex_term - stiff_pen
            raw_logits.append(logit)
            alignments.append(align)
            penalties.append(stiff_pen)

        probs = stabilized_softmax(raw_logits, temperature=self._temperature)
        energy = compute_free_energy(raw_logits, temperature=self._temperature)

        ood_reasons: list[str] = []
        if energy > self._ood_energy_threshold:
            ood_reasons.append(f"FREE_ENERGY_EXCEEDED({energy:.3f}>{self._ood_energy_threshold:.3f})")
        if min_l2 > self._ood_distance_threshold:
            ood_reasons.append(f"FEATURE_DISTANCE_EXCEEDED({min_l2:.3f}>{self._ood_distance_threshold:.3f})")
        if lexical_coverage < 0.25:
            ood_reasons.append(f"LOW_WOODWIND_LEXICAL_COVERAGE({lexical_coverage:.2f})")

        is_ood = bool(ood_reasons)
        scored_items = [
            TimbreCandidateScore(
                sku_id=str(cand["sku_id"]),
                raw_logit=logit,
                calibrated_prob=prob,
                timbre_alignment=align,
                stiffness_penalty=pen,
            )
            for cand, logit, prob, align, pen in zip(candidates, raw_logits, probs, alignments, penalties)
        ]
        scored_items.sort(key=lambda item: (-item.calibrated_prob, item.sku_id))

        result = TimbreScoreResult(
            status=TimbreScoreStatus.OOD_REJECTED if is_ood else TimbreScoreStatus.SCORED,
            edition_id=self._edition_id,
            config_hash=self._config_hash,
            temperature=self._temperature,
            free_energy=energy,
            ood_energy_threshold=self._ood_energy_threshold,
            feature_distance=min_l2,
            is_ood=is_ood,
            ood_reason="; ".join(ood_reasons) if ood_reasons else None,
            ranked_candidates=tuple(scored_items),
            cache_hit=False,
            diagnostics=tuple(ood_reasons),
            calibration_id=self._calibration_id,
            calibration_hash=self._calibration_hash,
            calibration_source=self._calibration_source,
        )
        self._cache[cache_key] = result
        return result

    def cache_stats(self) -> dict[str, Any]:
        return {
            "edition_id": self._edition_id,
            "config_hash": self._config_hash,
            "calibration_id": self._calibration_id,
            "calibration_hash": self._calibration_hash,
            "calibration_source": self._calibration_source,
            "temperature": self._temperature,
            "cache_entries": len(self._cache),
            "invalidation_count": self._invalidation_count,
        }
