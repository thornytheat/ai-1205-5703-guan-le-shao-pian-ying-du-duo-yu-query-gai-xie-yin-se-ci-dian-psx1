"""Version-pinned end-to-end query chain shared by live queries and batch inspections.

The chain is deliberately given an explicit :class:`QueryRuntime` and :class:`VersionBasis`
instead of reaching into a mutable pipeline: a batch can therefore bind a fully isolated
runtime built from one pinned dictionary edition, so a concurrent deploy cannot mix two
dictionary versions inside the same batch.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from musical_reed_query.cane_cut_normalizer import CaneCutNormalizerService
from musical_reed_query.discontinued_lot_gate import DiscontinuedLotGateService
from musical_reed_query.mouthpiece_syngraph import MouthpieceSyngraphService
from musical_reed_query.reed_rewrite_ledger import (
    ReedRewriteLedgerService,
    RewriteLedgerRecord,
)
from musical_reed_query.reed_strength_lexer import ReedStrengthLexerService
from musical_reed_query.timbre_logit_scorer import TimbreLogitScorerService

from .receipts import VersionBasis, build_query_receipt, utc_now_iso


@dataclass(frozen=True)
class QueryRuntime:
    """The mutable-ish domain services and SKU index used by one execution context."""

    lexer: ReedStrengthLexerService
    normalizer: CaneCutNormalizerService
    syngraph: MouthpieceSyngraphService
    lot_gate: DiscontinuedLotGateService
    timbre_scorer: TimbreLogitScorerService
    sku_index: dict[str, dict[str, Any]]


def compute_lexical_coverage(lexed: Any) -> float:
    score = 0.0
    if lexed.brand is not None:
        score += 0.30
    if lexed.cut is not None:
        score += 0.25
    if lexed.instrument is not None:
        score += 0.30
    if lexed.strength_value is not None:
        score += 0.15
    if lexed.brand is None and lexed.cut is None and lexed.instrument is None:
        return 0.0
    return round(min(1.0, score), 4)


def execute_query_chain(
    raw_text: str,
    *,
    query_id: str,
    runtime: QueryRuntime,
    basis: VersionBasis,
    ledger: ReedRewriteLedgerService | None = None,
    record_ledger: bool = True,
    mouthpiece_tip_mm: float | None = None,
    mouthpiece_facing: str | None = None,
    target_timbre: str | None = None,
    requested_lot: str = "",
    evaluated_at: str | Any | None = None,
    batch_id: str | None = None,
    receipt_id: str | None = None,
) -> dict[str, Any]:
    """Execute lexer -> normalization -> graph rewrite -> lot gate -> timbre scoring -> audit."""
    issued_at = utc_now_iso()
    effective_batch_id = batch_id or basis.batch_id
    effective_receipt_id = receipt_id or f"RCP-{query_id}"

    lexed = runtime.lexer.analyze(raw_text)
    lex_cov = compute_lexical_coverage(lexed)

    normalized = runtime.normalizer.normalize(
        brand=lexed.brand,
        cut=lexed.cut,
        instrument=lexed.instrument,
        strength_value=lexed.strength_value,
        mouthpiece_tip_mm=mouthpiece_tip_mm,
        mouthpiece_facing=mouthpiece_facing or lexed.facing_hint,
    )

    rewrite_res = runtime.syngraph.rewrite(
        brand=normalized.brand,
        cut=normalized.cut,
        instrument=normalized.instrument,
        stiffness_index=normalized.stiffness_index,
        mouthpiece_tip_mm=mouthpiece_tip_mm,
    )

    query_lot = requested_lot.strip().upper() or (lexed.lot_codes[0] if lexed.lot_codes else "")
    query_lot_decision = runtime.lot_gate.evaluate_lot(
        lot_code=query_lot,
        sku_id=rewrite_res.source_sku or "",
        evaluated_at=evaluated_at,
    )

    blocked_tickets: list[dict[str, Any]] = []
    if query_lot_decision.blocked or query_lot_decision.disposition.value != "ALLOWED":
        blocked_tickets.append(query_lot_decision.to_dict())

    # Filter rewrite candidates through lot gate and collect SKU vectors for timbre scoring
    candidate_dicts: list[dict[str, Any]] = []
    for cand in rewrite_res.candidates:
        sku_meta = runtime.sku_index.get(cand.target_sku)
        if sku_meta is None:
            continue
        cand_lot = str(sku_meta.get("active_lot", ""))
        cand_lot_decision = runtime.lot_gate.evaluate_lot(
            lot_code=cand_lot,
            sku_id=cand.target_sku,
            evaluated_at=evaluated_at,
        )
        if cand_lot_decision.blocked:
            blocked_tickets.append(cand_lot_decision.to_dict())
            continue
        candidate_dicts.append(
            {
                "sku_id": cand.target_sku,
                "stiffness_index": float(sku_meta["stiffness_index"]),
                "timbre_vector": sku_meta["timbre_vector"],
                "rewrite_path": list(cand.path),
                "rewrite_score": cand.normalized_score,
                "active_lot": cand_lot,
            }
        )

    resolved_timbre = target_timbre or (lexed.timbre_hints[0] if lexed.timbre_hints else "balanced_orchestral")
    timbre_res = runtime.timbre_scorer.score_candidates(
        target_timbre=resolved_timbre,
        target_stiffness=normalized.stiffness_index,
        candidates=candidate_dicts,
        lexical_coverage=lex_cov,
    )

    final_recs: list[dict[str, Any]] = []
    if not timbre_res.is_ood:
        cand_by_sku = {c["sku_id"]: c for c in candidate_dicts}
        for item in timbre_res.ranked_candidates:
            meta = cand_by_sku.get(item.sku_id, {})
            final_recs.append(
                {
                    "sku_id": item.sku_id,
                    "calibrated_prob": round(item.calibrated_prob, 6),
                    "timbre_alignment": round(item.timbre_alignment, 4),
                    "rewrite_path": meta.get("rewrite_path", [item.sku_id]),
                    "active_lot": meta.get("active_lot", ""),
                }
            )

    top_sku = final_recs[0]["sku_id"] if final_recs else None
    ledger_entry = None
    if record_ledger and ledger is not None:
        ledger_entry = ledger.record_query_rewrite(
            RewriteLedgerRecord(
                query_id=query_id,
                raw_query=raw_text,
                edition_id=basis.dictionary_edition_id,
                config_hash=basis.dictionary_config_hash,
                top_target_sku=top_sku,
                blocked_lot_code=query_lot or None,
                lot_blocked=query_lot_decision.blocked,
                is_ood=timbre_res.is_ood,
                free_energy=timbre_res.free_energy,
                calibration_id=basis.calibration_id,
                calibration_hash=basis.calibration_hash,
                calibration_source=basis.calibration_source,
                batch_id=effective_batch_id or "",
                receipt_id=effective_receipt_id,
                evaluated_at_utc=query_lot_decision.evaluated_at_utc,
                payload={
                    "query_id": query_id,
                    "detected_language": lexed.detected_language,
                    "normalized_stiffness": round(normalized.stiffness_index, 4),
                    "top_target_sku": top_sku,
                    "lot_blocked": query_lot_decision.blocked,
                    "lot_disposition": query_lot_decision.disposition.value,
                    "lot_sku_id": query_lot_decision.sku_id,
                    "requested_lot": query_lot or "",
                    "evaluated_at_utc": query_lot_decision.evaluated_at_utc,
                    "is_ood": timbre_res.is_ood,
                    "dictionary_edition_id": basis.dictionary_edition_id,
                    "dictionary_version_num": basis.dictionary_version_num,
                    "dictionary_config_hash": basis.dictionary_config_hash,
                    "calibration_id": basis.calibration_id,
                    "calibration_hash": basis.calibration_hash,
                    "calibration_source": basis.calibration_source,
                    "batch_id": effective_batch_id or "",
                    "receipt_id": effective_receipt_id,
                },
            )
        )

    receipt = build_query_receipt(
        receipt_id=effective_receipt_id,
        query_id=query_id,
        basis=basis,
        issued_at_utc=issued_at,
        lot_blocked=query_lot_decision.blocked,
        block_disposition=query_lot_decision.disposition.value,
        top_target_sku=top_sku,
        ledger_seq_id=ledger_entry["seq_id"] if ledger_entry else None,
    )

    return {
        "query_id": query_id,
        "receipt_id": effective_receipt_id,
        "batch_id": effective_batch_id,
        "issued_at_utc": issued_at,
        "edition_id": basis.dictionary_edition_id,
        "config_hash": basis.dictionary_config_hash,
        "dictionary_version_num": basis.dictionary_version_num,
        "calibration_id": basis.calibration_id,
        "calibration_version": basis.calibration_id,
        "calibration_hash": basis.calibration_hash,
        "calibration_source": basis.calibration_source,
        "version_basis": basis.to_dict(),
        "receipt": receipt,
        "lexical_coverage": lex_cov,
        "lexed": lexed.to_dict(),
        "normalized_profile": normalized.to_dict(),
        "rewrite_graph": rewrite_res.to_dict(),
        "lot_gate_decision": query_lot_decision.to_dict(),
        "discontinued_block_tickets": blocked_tickets,
        "timbre_scoring": timbre_res.to_dict(),
        "final_recommendations": final_recs,
        "ledger_seq_id": ledger_entry["seq_id"] if ledger_entry else None,
    }
