"""Build isolated query runtimes from a frozen dictionary edition snapshot.

Used by batch inspection to pin one ``(edition_id, config_hash, calibration_id)`` basis for
the whole batch and by historical replay to reconstruct the exact rules/graph/parameters of
an old dictionary version without touching the live mutable services.
"""

from __future__ import annotations

from typing import Any

from musical_reed_query.cane_cut_normalizer import CaneCutNormalizerService
from musical_reed_query.discontinued_lot_gate import DiscontinuedLotGateService
from musical_reed_query.mouthpiece_syngraph import MouthpieceSyngraphService
from musical_reed_query.reed_dict_publisher.service import (
    _extract_catalog_nodes,
    _extract_lot_rules,
    _extract_rewrite_edges,
)
from musical_reed_query.reed_strength_lexer import ReedStrengthLexerService
from musical_reed_query.timbre_logit_scorer import TimbreLogitScorerService

from .query_chain import QueryRuntime
from .receipts import VersionBasis
from .reed_dict_publisher.contracts import LexiconEditionRecord


def build_sku_index(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(item["sku_id"]): item for item in payload.get("catalog_skus", ())}


def build_runtime_from_edition(
    edition: LexiconEditionRecord,
    basis: VersionBasis,
    *,
    default_policy: dict[str, Any] | None = None,
) -> QueryRuntime:
    """Construct a fully isolated runtime bound to ``edition`` and ``basis``."""
    payload = edition.payload if isinstance(edition.payload, dict) else {}
    policy = payload.get("policy", {}) if isinstance(payload.get("policy", {}), dict) else {}
    defaults = default_policy or {}

    def cfg(key: str, fallback: Any) -> Any:
        if key in policy:
            return policy[key]
        return defaults.get(key, fallback)

    nodes = _extract_catalog_nodes(payload) if "catalog_skus" in payload else ()
    edges = _extract_rewrite_edges(payload) if "rewrite_edges" in payload else ()
    lots = _extract_lot_rules(payload) if "lots" in payload else ()

    allowed_cuts = {
        k: tuple(v) for k, v in cfg("default_cut_compatibility", {}).items()
    } or None

    syngraph = MouthpieceSyngraphService(
        nodes,
        edges,
        edition_id=edition.edition_id,
        config_hash=edition.config_hash,
        beam_width=int(cfg("beam_width", 4)),
        max_hops=int(cfg("max_rewrite_hops", 3)),
        length_alpha=float(cfg("length_penalty_alpha", 0.65)),
        ngram_size=int(cfg("no_repeat_ngram_size", 2)),
        max_step_delta=float(cfg("max_stiffness_step", 0.45)),
        max_total_drift=float(cfg("max_total_stiffness_drift", 0.38)),
        allowed_cuts=allowed_cuts,
    )
    lot_gate = DiscontinuedLotGateService(
        lots,
        edition_id=edition.edition_id,
        config_hash=edition.config_hash,
    )
    timbre_scorer = TimbreLogitScorerService(
        edition_id=edition.edition_id,
        config_hash=edition.config_hash,
        temperature=basis.calibration_temperature,
        ood_energy_threshold=basis.calibration_ood_energy_threshold,
        ood_distance_threshold=basis.calibration_ood_distance_threshold,
        calibration_id=basis.calibration_id,
        calibration_hash=basis.calibration_hash,
        calibration_source=basis.calibration_source,
    )

    return QueryRuntime(
        lexer=ReedStrengthLexerService(),
        normalizer=CaneCutNormalizerService(),
        syngraph=syngraph,
        lot_gate=lot_gate,
        timbre_scorer=timbre_scorer,
        sku_index=build_sku_index(payload),
    )
