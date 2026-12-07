"""Public service facade for M4 discontinued lot gating and cache invalidation."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from .contracts import (
    DiscontinuedLotRule,
    LotBlockDecision,
    LotDisposition,
    LotOverlapConflict,
)
from .lot_recall_guard import (
    build_lot_rules_from_records,
    detect_window_overlaps,
    parse_utc_timestamp,
    select_active_lot_rules,
)


class DiscontinuedLotGateService:
    """Evaluates reed lots against UTC half-open recall rules with edition-scoped caching."""

    def __init__(
        self,
        rules: tuple[DiscontinuedLotRule, ...] | list[DiscontinuedLotRule] = (),
        *,
        edition_id: str = "reed-lexicon-2026.01",
        config_hash: str = "default",
    ) -> None:
        self._rules: tuple[DiscontinuedLotRule, ...] = tuple(rules)
        self._edition_id = edition_id
        self._config_hash = config_hash
        self._cache: dict[tuple[str, str, str, str, str], LotBlockDecision] = {}
        self._invalidation_count = 0

    @classmethod
    def from_raw_records(
        cls,
        records: list[dict[str, Any]],
        *,
        edition_id: str = "reed-lexicon-2026.01",
        config_hash: str = "default",
    ) -> DiscontinuedLotGateService:
        return cls(
            build_lot_rules_from_records(records),
            edition_id=edition_id,
            config_hash=config_hash,
        )

    def detect_overlaps(self) -> tuple[LotOverlapConflict, ...]:
        """Audit loaded rules for overlapping effective windows."""
        return detect_window_overlaps(self._rules)

    def invalidate_edition(
        self,
        edition_id: str,
        config_hash: str,
        *,
        rules: tuple[DiscontinuedLotRule, ...] | list[DiscontinuedLotRule] | None = None,
    ) -> int:
        """Clear cached lot gate verdicts and apply updated edition rules."""
        cleared = len(self._cache)
        self._cache.clear()
        self._edition_id = edition_id
        self._config_hash = config_hash
        if rules is not None:
            self._rules = tuple(rules)
        self._invalidation_count += 1
        return cleared

    def evaluate_lot(
        self,
        *,
        lot_code: str,
        sku_id: str = "",
        evaluated_at: str | datetime | None = None,
    ) -> LotBlockDecision:
        """Check whether a lot/SKU pair is blocked or requires substitution at evaluated_at UTC."""
        eval_utc = parse_utc_timestamp(evaluated_at) if evaluated_at is not None else datetime.now(timezone.utc)
        eval_iso = eval_utc.isoformat()
        norm_lot = lot_code.strip().upper()
        cache_key = (self._edition_id, self._config_hash, norm_lot, sku_id, eval_iso)

        if cache_key in self._cache:
            cached = self._cache[cache_key]
            return LotBlockDecision(
                blocked=cached.blocked,
                disposition=cached.disposition,
                lot_code=cached.lot_code,
                sku_id=cached.sku_id,
                evaluated_at_utc=cached.evaluated_at_utc,
                edition_id=cached.edition_id,
                config_hash=cached.config_hash,
                reason=cached.reason,
                replacement_sku=cached.replacement_sku,
                replacement_lot=cached.replacement_lot,
                overlap_detected=cached.overlap_detected,
                matched_window=cached.matched_window,
                cache_hit=True,
                diagnostics=cached.diagnostics,
            )

        if not norm_lot:
            decision = LotBlockDecision(
                blocked=False,
                disposition=LotDisposition.ALLOWED,
                lot_code="",
                sku_id=sku_id,
                evaluated_at_utc=eval_iso,
                edition_id=self._edition_id,
                config_hash=self._config_hash,
                reason="No lot code specified in query",
            )
            self._cache[cache_key] = decision
            return decision

        hits, multi_overlap = select_active_lot_rules(
            self._rules,
            lot_code=norm_lot,
            sku_id=sku_id or None,
            eval_utc=eval_utc,
        )
        if not hits:
            decision = LotBlockDecision(
                blocked=False,
                disposition=LotDisposition.ALLOWED,
                lot_code=norm_lot,
                sku_id=sku_id,
                evaluated_at_utc=eval_iso,
                edition_id=self._edition_id,
                config_hash=self._config_hash,
                reason="Lot active and clear of recall/discontinuation windows",
            )
            self._cache[cache_key] = decision
            return decision

        winner = hits[0]
        diags: list[str] = []
        if multi_overlap:
            diags.append(f"OVERLAP_CONFLICT:{len(hits)}_ACTIVE_RULES_RESOLVED_BY_PRIORITY_{winner.priority}")

        decision = LotBlockDecision(
            blocked=winner.disposition in {LotDisposition.BLOCKED_RECALL, LotDisposition.DISCONTINUED_NO_REWRITE},
            disposition=winner.disposition,
            lot_code=winner.lot_code,
            sku_id=winner.sku_id,
            evaluated_at_utc=eval_iso,
            edition_id=self._edition_id,
            config_hash=self._config_hash,
            reason=winner.reason,
            replacement_sku=winner.replacement_sku or None,
            replacement_lot=winner.replacement_lot or None,
            overlap_detected=multi_overlap,
            matched_window=(winner.valid_from.isoformat(), winner.valid_until.isoformat()),
            cache_hit=False,
            diagnostics=tuple(diags),
        )
        self._cache[cache_key] = decision
        return decision

    def cache_stats(self) -> dict[str, Any]:
        return {
            "edition_id": self._edition_id,
            "config_hash": self._config_hash,
            "rule_count": len(self._rules),
            "cache_entries": len(self._cache),
            "invalidation_count": self._invalidation_count,
        }
