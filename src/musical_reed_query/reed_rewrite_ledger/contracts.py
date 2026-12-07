"""Data contracts for immutable reed rewrite ledger entries and hash-chain verification."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any


class LedgerEntryKind(str, Enum):
    """Discriminator for audit records stored in the WAL ledger."""

    QUERY_REWRITE = "QUERY_REWRITE"
    EDITION_TRANSITION = "EDITION_TRANSITION"
    CALIBRATION_ADJUDICATION = "CALIBRATION_ADJUDICATION"
    CALIBRATION_ACTIVATION = "CALIBRATION_ACTIVATION"
    BATCH_RECEIPT = "BATCH_RECEIPT"
    AUDIT_RECONCILIATION = "AUDIT_RECONCILIATION"


@dataclass(frozen=True)
class RewriteLedgerRecord:
    """Audit snapshot of a single reed query rewrite and lot/timbre verdict."""

    query_id: str
    raw_query: str
    edition_id: str
    config_hash: str
    top_target_sku: str | None
    blocked_lot_code: str | None
    lot_blocked: bool
    is_ood: bool
    free_energy: float
    payload: dict[str, Any]
    calibration_id: str = ""
    calibration_hash: str = ""
    calibration_source: str = ""
    batch_id: str = ""
    receipt_id: str = ""
    evaluated_at_utc: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_id": self.query_id,
            "raw_query": self.raw_query,
            "edition_id": self.edition_id,
            "config_hash": self.config_hash,
            "top_target_sku": self.top_target_sku,
            "blocked_lot_code": self.blocked_lot_code,
            "lot_blocked": self.lot_blocked,
            "is_ood": self.is_ood,
            "free_energy": round(self.free_energy, 6),
            "calibration_id": self.calibration_id,
            "calibration_hash": self.calibration_hash,
            "calibration_source": self.calibration_source,
            "batch_id": self.batch_id,
            "receipt_id": self.receipt_id,
            "evaluated_at_utc": self.evaluated_at_utc,
            "payload": self.payload,
        }


@dataclass(frozen=True)
class EditionTransitionEvent:
    """Audit event capturing dictionary deploy or rollback and downstream cache invalidation."""

    action: str
    edition_id: str
    version_num: int
    config_hash: str
    invalidated_caches: dict[str, int]
    actor: str = "system"
    intent_key: str = ""
    recovered: bool = False
    recovery_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "edition_id": self.edition_id,
            "version_num": self.version_num,
            "config_hash": self.config_hash,
            "invalidated_caches": dict(self.invalidated_caches),
            "actor": self.actor,
            "intent_key": self.intent_key,
            "recovered": self.recovered,
            "recovery_reason": self.recovery_reason,
        }


@dataclass(frozen=True)
class LedgerVerificationReport:
    """Integrity audit report across all hash-chained ledger rows."""

    valid: bool
    total_entries: int
    broken_seq_id: int | None
    head_hash: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "total_entries": self.total_entries,
            "broken_seq_id": self.broken_seq_id,
            "head_hash": self.head_hash,
            "reason": self.reason,
        }
