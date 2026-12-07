"""Public service facade for M7 query rewrite and edition transition audit ledger."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .audit_archive import SqliteAuditArchive
from .contracts import (
    EditionTransitionEvent,
    LedgerEntryKind,
    LedgerVerificationReport,
    RewriteLedgerRecord,
)


class ReedRewriteLedgerService:
    """Audit trail service recording query rewrites, lot blocks, and edition state changes."""

    def __init__(self, db_path: str | Path) -> None:
        self._archive = SqliteAuditArchive(db_path)

    def record_query_rewrite(self, record: RewriteLedgerRecord) -> dict[str, Any]:
        """Persist a query rewrite execution record into the hash-chained ledger."""
        return self._archive.append_entry(
            kind=LedgerEntryKind.QUERY_REWRITE,
            edition_id=record.edition_id,
            config_hash=record.config_hash,
            payload=record.to_dict(),
        )

    def record_edition_transition(
        self,
        event: EditionTransitionEvent,
        *,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Persist a dictionary deploy or rollback event with invalidation counts."""
        return self._archive.append_entry(
            kind=LedgerEntryKind.EDITION_TRANSITION,
            edition_id=event.edition_id,
            config_hash=event.config_hash,
            payload=event.to_dict(),
            idempotency_key=idempotency_key or (event.intent_key or None),
        )

    def append_audit(
        self,
        *,
        kind: LedgerEntryKind | str,
        edition_id: str,
        config_hash: str,
        payload: dict[str, Any],
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Append a typed governance/batch/recovery audit entry to the hash chain."""
        return self._archive.append_entry(
            kind=kind,
            edition_id=edition_id,
            config_hash=config_hash,
            payload=payload,
            idempotency_key=idempotency_key,
        )

    def find_query_record(self, query_id: str) -> dict[str, Any] | None:
        """Locate the stored rewrite receipt of a historical inquiry by query id."""
        return self._archive.find_query_rewrite(query_id)

    def recent_entries(
        self,
        limit: int = 50,
        kind: LedgerEntryKind | None = None,
    ) -> list[dict[str, Any]]:
        """List recent audit entries."""
        return self._archive.list_entries(limit=limit, kind=kind)

    def verify_integrity(self) -> LedgerVerificationReport:
        """Verify cryptographic hash chain integrity across all stored records."""
        return self._archive.verify_chain()

    def export_manifest(self, output_path: str | Path) -> Path:
        """Write an atomic JSON audit manifest snapshot."""
        return self._archive.export_snapshot(output_path)
