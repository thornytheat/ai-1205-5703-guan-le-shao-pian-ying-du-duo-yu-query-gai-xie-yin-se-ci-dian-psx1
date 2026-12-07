"""Public service facade for M3 compatibility graph validation, beam rewrite, and cache invalidation."""

from __future__ import annotations

from typing import Any

from .compat_graph import (
    DEFAULT_CUT_TRANSITIONS,
    beam_rewrite_search,
    detect_rewrite_cycles,
)
from .contracts import (
    CatalogSkuNode,
    CycleDiagnostic,
    RewriteEdge,
    RewriteGraphResult,
    RewriteStatus,
)


class MouthpieceSyngraphService:
    """Manages cross-brand reed compatibility DAGs and edition-scoped rewrite caches."""

    def __init__(
        self,
        nodes: list[CatalogSkuNode] | tuple[CatalogSkuNode, ...],
        edges: list[RewriteEdge] | tuple[RewriteEdge, ...],
        *,
        edition_id: str = "reed-lexicon-2026.01",
        config_hash: str = "default",
        beam_width: int = 4,
        max_hops: int = 3,
        length_alpha: float = 0.65,
        ngram_size: int = 2,
        max_step_delta: float = 0.45,
        max_total_drift: float = 0.38,
        allowed_cuts: dict[str, tuple[str, ...]] | None = None,
    ) -> None:
        self._nodes: dict[str, CatalogSkuNode] = {n.sku_id: n for n in nodes}
        self._edges: tuple[RewriteEdge, ...] = tuple(edges)
        self._edition_id = edition_id
        self._config_hash = config_hash
        self._beam_width = beam_width
        self._max_hops = max_hops
        self._length_alpha = length_alpha
        self._ngram_size = ngram_size
        self._max_step_delta = max_step_delta
        self._max_total_drift = max_total_drift
        self._allowed_cuts = allowed_cuts or DEFAULT_CUT_TRANSITIONS
        self._cache: dict[tuple[str, str, str], RewriteGraphResult] = {}
        self._invalidation_count = 0

    @property
    def active_edition_key(self) -> tuple[str, str]:
        return (self._edition_id, self._config_hash)

    def validate_graph(self, edges: tuple[RewriteEdge, ...] | list[RewriteEdge] | None = None) -> CycleDiagnostic:
        """Detect cycles or self-references in the rewrite graph using Tarjan SCC."""
        target = self._edges if edges is None else edges
        return detect_rewrite_cycles(target)

    def invalidate_edition(
        self,
        edition_id: str,
        config_hash: str,
        *,
        nodes: tuple[CatalogSkuNode, ...] | list[CatalogSkuNode] | None = None,
        edges: tuple[RewriteEdge, ...] | list[RewriteEdge] | None = None,
        max_total_drift: float | None = None,
    ) -> int:
        """Invalidate stale cached rewrites and optionally reload active graph topology."""
        removed = len(self._cache)
        self._cache.clear()
        self._edition_id = edition_id
        self._config_hash = config_hash
        if nodes is not None:
            self._nodes = {n.sku_id: n for n in nodes}
        if edges is not None:
            self._edges = tuple(edges)
        if max_total_drift is not None:
            self._max_total_drift = max_total_drift
        self._invalidation_count += 1
        return removed

    def resolve_seed_sku(
        self,
        *,
        brand: str,
        cut: str,
        instrument: str,
        stiffness_index: float,
    ) -> str | None:
        """Select the closest matching catalog SKU node for the normalized query profile."""
        same_inst = [n for n in self._nodes.values() if n.instrument == instrument]
        if not same_inst:
            return None
        exact_bc = [n for n in same_inst if n.brand == brand and n.cut == cut]
        pool = exact_bc or [n for n in same_inst if n.brand == brand] or same_inst
        best = min(
            pool,
            key=lambda n: (abs(n.stiffness_index - stiffness_index), n.sku_id),
        )
        return best.sku_id

    def rewrite(
        self,
        *,
        brand: str,
        cut: str,
        instrument: str,
        stiffness_index: float,
        mouthpiece_tip_mm: float | None = None,
    ) -> RewriteGraphResult:
        """Execute cycle check and constrained beam search with edition-scoped caching."""
        tip_token = f"{mouthpiece_tip_mm:.3f}" if mouthpiece_tip_mm is not None else "none"
        sig = f"{brand}:{cut}:{instrument}:{stiffness_index:.3f}:{tip_token}"
        cache_key = (self._edition_id, self._config_hash, sig)
        if cache_key in self._cache:
            cached = self._cache[cache_key]
            return RewriteGraphResult(
                status=cached.status,
                source_sku=cached.source_sku,
                edition_id=cached.edition_id,
                config_hash=cached.config_hash,
                candidates=cached.candidates,
                pruned_mismatch_count=cached.pruned_mismatch_count,
                cache_hit=True,
                cycle_diagnostic=cached.cycle_diagnostic,
                diagnostics=cached.diagnostics,
            )

        cycle_diag = self.validate_graph()
        if cycle_diag.has_cycle:
            result = RewriteGraphResult(
                status=RewriteStatus.CYCLE_REJECTED,
                source_sku=None,
                edition_id=self._edition_id,
                config_hash=self._config_hash,
                candidates=(),
                pruned_mismatch_count=0,
                cache_hit=False,
                cycle_diagnostic=cycle_diag,
                diagnostics=(f"Cycle detected: {cycle_diag.cycle_paths[0]}",),
            )
            return result

        seed_sku = self.resolve_seed_sku(
            brand=brand,
            cut=cut,
            instrument=instrument,
            stiffness_index=stiffness_index,
        )
        if seed_sku is None:
            result = RewriteGraphResult(
                status=RewriteStatus.NO_COMPATIBLE_REWRITE,
                source_sku=None,
                edition_id=self._edition_id,
                config_hash=self._config_hash,
                candidates=(),
                pruned_mismatch_count=0,
                cache_hit=False,
                cycle_diagnostic=cycle_diag,
                diagnostics=("No catalog nodes for instrument",),
            )
            self._cache[cache_key] = result
            return result

        candidates, pruned = beam_rewrite_search(
            seed_sku,
            stiffness_index,
            self._nodes,
            self._edges,
            beam_width=self._beam_width,
            max_hops=self._max_hops,
            length_alpha=self._length_alpha,
            ngram_size=self._ngram_size,
            max_step_delta=self._max_step_delta,
            max_total_drift=self._max_total_drift,
            allowed_cuts=self._allowed_cuts,
        )
        if mouthpiece_tip_mm is not None:
            tip_filtered = tuple(
                c
                for c in candidates
                if self._nodes[c.target_sku].tip_opening_min_mm - 0.12
                <= mouthpiece_tip_mm
                <= self._nodes[c.target_sku].tip_opening_max_mm + 0.12
            )
            if tip_filtered:
                candidates = tip_filtered

        status = RewriteStatus.OK if candidates else RewriteStatus.NO_COMPATIBLE_REWRITE
        result = RewriteGraphResult(
            status=status,
            source_sku=seed_sku,
            edition_id=self._edition_id,
            config_hash=self._config_hash,
            candidates=candidates,
            pruned_mismatch_count=pruned,
            cache_hit=False,
            cycle_diagnostic=cycle_diag,
            diagnostics=(),
        )
        self._cache[cache_key] = result
        return result

    def cache_stats(self) -> dict[str, Any]:
        return {
            "edition_id": self._edition_id,
            "config_hash": self._config_hash,
            "entries": len(self._cache),
            "invalidation_count": self._invalidation_count,
            "node_count": len(self._nodes),
            "edge_count": len(self._edges),
        }
