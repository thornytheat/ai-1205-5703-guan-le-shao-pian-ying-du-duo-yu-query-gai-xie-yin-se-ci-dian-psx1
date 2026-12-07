"""Data contracts for reed compatibility graphs, cycle diagnostics, and beam rewrites."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class RewriteStatus(str, Enum):
    """Execution status of a graph rewrite request."""

    OK = "OK"
    CYCLE_REJECTED = "CYCLE_REJECTED"
    NO_COMPATIBLE_REWRITE = "NO_COMPATIBLE_REWRITE"
    CACHE_HIT = "CACHE_HIT"


@dataclass(frozen=True)
class CatalogSkuNode:
    """Vertex representing a catalog reed SKU and its mechanical geometry."""

    sku_id: str
    brand: str
    cut: str
    cut_style: str
    instrument: str
    label_strength: float
    stiffness_index: float
    tip_opening_min_mm: float
    tip_opening_max_mm: float
    facing_length: str
    timbre_vector: tuple[float, ...]
    active_lot: str


@dataclass(frozen=True)
class RewriteEdge:
    """Directed weighted rewrite transition between two catalog SKUs."""

    src: str
    dst: str
    weight: float
    reason: str = "cross_brand_step"


@dataclass(frozen=True)
class CycleDiagnostic:
    """Tarjan SCC cycle detection result."""

    has_cycle: bool
    scc_groups: tuple[tuple[str, ...], ...]
    cycle_paths: tuple[tuple[str, ...], ...]
    error_code: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "has_cycle": self.has_cycle,
            "scc_groups": [list(g) for g in self.scc_groups],
            "cycle_paths": [list(p) for p in self.cycle_paths],
            "error_code": self.error_code,
        }


@dataclass(frozen=True)
class RewriteCandidate:
    """One decoded rewrite path produced by constrained beam search."""

    target_sku: str
    path: tuple[str, ...]
    raw_score: float
    normalized_score: float
    stiffness_delta: float
    reasons: tuple[str, ...]
    blocked_transitions: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "target_sku": self.target_sku,
            "path": list(self.path),
            "raw_score": round(self.raw_score, 6),
            "normalized_score": round(self.normalized_score, 6),
            "stiffness_delta": round(self.stiffness_delta, 4),
            "reasons": list(self.reasons),
            "blocked_transitions": self.blocked_transitions,
        }


@dataclass(frozen=True)
class RewriteGraphResult:
    """Output bundle from compatibility graph rewriting."""

    status: RewriteStatus
    source_sku: str | None
    edition_id: str
    config_hash: str
    candidates: tuple[RewriteCandidate, ...]
    pruned_mismatch_count: int
    cache_hit: bool = False
    cycle_diagnostic: CycleDiagnostic | None = None
    diagnostics: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "source_sku": self.source_sku,
            "edition_id": self.edition_id,
            "config_hash": self.config_hash,
            "candidates": [c.to_dict() for c in self.candidates],
            "pruned_mismatch_count": self.pruned_mismatch_count,
            "cache_hit": self.cache_hit,
            "cycle_diagnostic": self.cycle_diagnostic.to_dict() if self.cycle_diagnostic else None,
            "diagnostics": list(self.diagnostics),
        }
