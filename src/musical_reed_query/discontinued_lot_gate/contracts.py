"""Data contracts for discontinued reed batch policies, overlap conflicts, and block tickets."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any


class LotDisposition(str, Enum):
    """Gate action applied to a queried reed lot or candidate SKU."""

    ALLOWED = "ALLOWED"
    BLOCKED_RECALL = "BLOCKED_RECALL"
    DISCONTINUED_NO_REWRITE = "DISCONTINUED_NO_REWRITE"
    SUBSTITUTE_REQUIRED = "SUBSTITUTE_REQUIRED"


@dataclass(frozen=True)
class DiscontinuedLotRule:
    """UTC half-open [valid_from, valid_until) rule governing a recalled or phased-out lot."""

    lot_code: str
    brand: str
    cut: str
    instrument: str
    sku_id: str
    disposition: LotDisposition
    reason: str
    replacement_sku: str
    replacement_lot: str
    valid_from: datetime
    valid_until: datetime
    priority: int = 50

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_code": self.lot_code,
            "brand": self.brand,
            "cut": self.cut,
            "instrument": self.instrument,
            "sku_id": self.sku_id,
            "disposition": self.disposition.value,
            "reason": self.reason,
            "replacement_sku": self.replacement_sku,
            "replacement_lot": self.replacement_lot,
            "valid_from": self.valid_from.isoformat(),
            "valid_until": self.valid_until.isoformat(),
            "priority": self.priority,
        }


@dataclass(frozen=True)
class LotOverlapConflict:
    """Recorded when two policy intervals for the same lot and SKU overlap."""

    lot_code: str
    sku_id: str
    overlap_start: datetime
    overlap_end: datetime
    rule_a_priority: int
    rule_b_priority: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_code": self.lot_code,
            "sku_id": self.sku_id,
            "overlap_start": self.overlap_start.isoformat(),
            "overlap_end": self.overlap_end.isoformat(),
            "rule_a_priority": self.rule_a_priority,
            "rule_b_priority": self.rule_b_priority,
        }


@dataclass(frozen=True)
class LotBlockDecision:
    """Structured discontinued-lot block ticket emitted for an audited query/SKU."""

    blocked: bool
    disposition: LotDisposition
    lot_code: str
    sku_id: str
    evaluated_at_utc: str
    edition_id: str
    config_hash: str
    reason: str
    replacement_sku: str | None = None
    replacement_lot: str | None = None
    overlap_detected: bool = False
    matched_window: tuple[str, str] | None = None
    cache_hit: bool = False
    diagnostics: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "blocked": self.blocked,
            "disposition": self.disposition.value,
            "lot_code": self.lot_code,
            "sku_id": self.sku_id,
            "evaluated_at_utc": self.evaluated_at_utc,
            "edition_id": self.edition_id,
            "config_hash": self.config_hash,
            "reason": self.reason,
            "replacement_sku": self.replacement_sku,
            "replacement_lot": self.replacement_lot,
            "overlap_detected": self.overlap_detected,
            "matched_window": list(self.matched_window) if self.matched_window else None,
            "cache_hit": self.cache_hit,
            "diagnostics": list(self.diagnostics),
        }
