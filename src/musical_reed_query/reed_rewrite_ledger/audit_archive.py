"""SQLite WAL hash-chained audit persistence and manifest verification."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any

from musical_reed_query.core import (
    atomic_write_json,
    open_wal_connection,
)
from .contracts import (
    LedgerEntryKind,
    LedgerVerificationReport,
)

GENESIS_HASH = "0" * 64


def compute_entry_hash(prev_hash: str, kind: str, created_at: str, payload: dict[str, Any]) -> str:
    """Compute SHA-256 link hash binding previous entry hash, kind, timestamp, and canonical payload."""
    canonical = json.dumps(
        {
            "prev_hash": prev_hash,
            "kind": kind,
            "created_at": created_at,
            "payload": payload,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


class SqliteAuditArchive:
    """Append-only SQLite WAL archive maintaining cryptographic hash chain over audit entries."""

    def __init__(self, db_path: str | Path) -> None:
        self._db_path = Path(db_path)
        self._init_schema()

    def _init_schema(self) -> None:
        conn = open_wal_connection(self._db_path)
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ledger_entries (
                    seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    kind TEXT NOT NULL,
                    edition_id TEXT NOT NULL,
                    config_hash TEXT NOT NULL,
                    created_at_utc TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    prev_hash TEXT NOT NULL,
                    entry_hash TEXT NOT NULL,
                    idempotency_key TEXT
                )
                """
            )
            # Migrate databases created by earlier snapshots that lack the idempotency column.
            existing_cols = {row["name"] for row in conn.execute("PRAGMA table_info(ledger_entries)")}
            if "idempotency_key" not in existing_cols:
                conn.execute("ALTER TABLE ledger_entries ADD COLUMN idempotency_key TEXT")
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_ledger_idempotency "
                "ON ledger_entries(idempotency_key) WHERE idempotency_key IS NOT NULL"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ledger_edition ON ledger_entries(edition_id, seq_id)"
            )
        finally:
            conn.close()

    @staticmethod
    def _row_to_entry(row: Any) -> dict[str, Any]:
        return {
            "seq_id": int(row["seq_id"]),
            "kind": str(row["kind"]),
            "edition_id": str(row["edition_id"]),
            "config_hash": str(row["config_hash"]),
            "created_at_utc": str(row["created_at_utc"]),
            "prev_hash": str(row["prev_hash"]),
            "entry_hash": str(row["entry_hash"]),
            "idempotency_key": str(row["idempotency_key"]) if row["idempotency_key"] is not None else None,
            "payload": json.loads(str(row["payload_json"])),
        }

    def append_entry(
        self,
        *,
        kind: LedgerEntryKind,
        edition_id: str,
        config_hash: str,
        payload: dict[str, Any],
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Atomically append one hash-chained record in a serialized IMMEDIATE transaction.

        When ``idempotency_key`` is supplied, a redelivery after an interrupted write returns
        the originally stored entry instead of appending a duplicate chain link.
        """
        kind_value = kind.value if isinstance(kind, LedgerEntryKind) else str(kind)
        conn = open_wal_connection(self._db_path)
        try:
            if idempotency_key is not None:
                existing = conn.execute(
                    "SELECT * FROM ledger_entries WHERE idempotency_key = ?",
                    (idempotency_key,),
                ).fetchone()
                if existing is not None:
                    return self._row_to_entry(existing)

            now_iso = datetime.now(timezone.utc).isoformat()
            conn.execute("BEGIN IMMEDIATE;")
            if idempotency_key is not None:
                existing = conn.execute(
                    "SELECT * FROM ledger_entries WHERE idempotency_key = ?",
                    (idempotency_key,),
                ).fetchone()
                if existing is not None:
                    conn.execute("ROLLBACK;")
                    return self._row_to_entry(existing)
            row = conn.execute(
                "SELECT entry_hash FROM ledger_entries ORDER BY seq_id DESC LIMIT 1"
            ).fetchone()
            prev_hash = str(row["entry_hash"]) if row is not None else GENESIS_HASH
            entry_hash = compute_entry_hash(prev_hash, kind_value, now_iso, payload)
            payload_json = json.dumps(payload, sort_keys=True, ensure_ascii=False)
            cur = conn.execute(
                """
                INSERT INTO ledger_entries(
                    kind, edition_id, config_hash, created_at_utc, payload_json, prev_hash, entry_hash,
                    idempotency_key
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    kind_value,
                    edition_id,
                    config_hash,
                    now_iso,
                    payload_json,
                    prev_hash,
                    entry_hash,
                    idempotency_key,
                ),
            )
            seq_id = int(cur.lastrowid)
            conn.execute("COMMIT;")
            return {
                "seq_id": seq_id,
                "kind": kind_value,
                "edition_id": edition_id,
                "config_hash": config_hash,
                "created_at_utc": now_iso,
                "prev_hash": prev_hash,
                "entry_hash": entry_hash,
                "idempotency_key": idempotency_key,
                "payload": payload,
            }
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def find_query_rewrite(self, query_id: str) -> dict[str, Any] | None:
        """Find the most recent QUERY_REWRITE entry whose payload carries ``query_id``."""
        conn = open_wal_connection(self._db_path)
        try:
            rows = conn.execute(
                """
                SELECT * FROM ledger_entries
                WHERE kind = ? ORDER BY seq_id DESC LIMIT 500
                """,
                (LedgerEntryKind.QUERY_REWRITE.value,),
            ).fetchall()
        finally:
            conn.close()
        for row in rows:
            payload = json.loads(str(row["payload_json"]))
            if payload.get("query_id") == query_id:
                return self._row_to_entry(row)
        return None

    def list_entries(self, limit: int = 50, kind: LedgerEntryKind | None = None) -> list[dict[str, Any]]:
        """Fetch recent ledger entries in reverse chronological sequence."""
        conn = open_wal_connection(self._db_path)
        try:
            if kind is not None:
                rows = conn.execute(
                    """
                    SELECT seq_id, kind, edition_id, config_hash, created_at_utc, payload_json, prev_hash, entry_hash,
                           idempotency_key
                    FROM ledger_entries WHERE kind = ? ORDER BY seq_id DESC LIMIT ?
                    """,
                    (kind.value, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT seq_id, kind, edition_id, config_hash, created_at_utc, payload_json, prev_hash, entry_hash,
                           idempotency_key
                    FROM ledger_entries ORDER BY seq_id DESC LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            return [
                {
                    "seq_id": int(r["seq_id"]),
                    "kind": str(r["kind"]),
                    "edition_id": str(r["edition_id"]),
                    "config_hash": str(r["config_hash"]),
                    "created_at_utc": str(r["created_at_utc"]),
                    "prev_hash": str(r["prev_hash"]),
                    "entry_hash": str(r["entry_hash"]),
                    "idempotency_key": str(r["idempotency_key"]) if r["idempotency_key"] is not None else None,
                    "payload": json.loads(str(r["payload_json"])),
                }
                for r in rows
            ]
        finally:
            conn.close()

    def verify_chain(self) -> LedgerVerificationReport:
        """Recompute and verify every hash link in the WAL ledger."""
        conn = open_wal_connection(self._db_path)
        try:
            rows = conn.execute(
                """
                SELECT seq_id, kind, created_at_utc, payload_json, prev_hash, entry_hash
                FROM ledger_entries ORDER BY seq_id ASC
                """
            ).fetchall()
        finally:
            conn.close()

        expected_prev = GENESIS_HASH
        for row in rows:
            seq_id = int(row["seq_id"])
            if str(row["prev_hash"]) != expected_prev:
                return LedgerVerificationReport(
                    valid=False,
                    total_entries=len(rows),
                    broken_seq_id=seq_id,
                    head_hash=expected_prev,
                    reason=f"prev_hash mismatch at seq_id={seq_id}",
                )
            payload = json.loads(str(row["payload_json"]))
            recomputed = compute_entry_hash(
                expected_prev,
                str(row["kind"]),
                str(row["created_at_utc"]),
                payload,
            )
            if recomputed != str(row["entry_hash"]):
                return LedgerVerificationReport(
                    valid=False,
                    total_entries=len(rows),
                    broken_seq_id=seq_id,
                    head_hash=expected_prev,
                    reason=f"entry_hash tamper detected at seq_id={seq_id}",
                )
            expected_prev = recomputed

        return LedgerVerificationReport(
            valid=True,
            total_entries=len(rows),
            broken_seq_id=None,
            head_hash=expected_prev,
            reason="Hash chain verified intact",
        )

    def export_snapshot(self, output_path: str | Path) -> Path:
        """Atomically export the verified ledger state and entries to JSON."""
        verification = self.verify_chain()
        entries = list(reversed(self.list_entries(limit=1000)))
        return atomic_write_json(
            output_path,
            {
                "verification": verification.to_dict(),
                "entries": entries,
            },
        )
