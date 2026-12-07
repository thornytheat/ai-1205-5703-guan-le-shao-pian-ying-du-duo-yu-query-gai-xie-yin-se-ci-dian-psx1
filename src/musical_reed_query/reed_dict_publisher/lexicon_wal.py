"""SQLite WAL edition store with optimistic concurrency locking."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from musical_reed_query.core import (
    ReedDomainError,
    canonical_json_hash,
    open_wal_connection,
)
from .contracts import (
    EditionStatus,
    LexiconEditionRecord,
)


class SqliteLexiconWalStore:
    """Manages versioned reed lexicon editions with strict expected_version CAS in SQLite WAL."""

    def __init__(self, db_path: str | Path) -> None:
        self._db_path = Path(db_path)
        self._init_schema()

    def _init_schema(self) -> None:
        conn = open_wal_connection(self._db_path)
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS lexicon_editions (
                    version_num INTEGER PRIMARY KEY,
                    edition_id TEXT UNIQUE NOT NULL,
                    config_hash TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at_utc TEXT NOT NULL,
                    notes TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS active_pointer (
                    singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
                    active_version INTEGER NOT NULL,
                    active_edition_id TEXT NOT NULL,
                    config_hash TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL
                )
                """
            )
        finally:
            conn.close()

    def get_active_edition(self) -> LexiconEditionRecord | None:
        """Fetch the currently active lexicon edition or None if uninitialized."""
        conn = open_wal_connection(self._db_path)
        try:
            ptr = conn.execute(
                "SELECT active_version FROM active_pointer WHERE singleton_id = 1"
            ).fetchone()
            if ptr is None:
                return None
            row = conn.execute(
                "SELECT * FROM lexicon_editions WHERE version_num = ?",
                (int(ptr["active_version"]),),
            ).fetchone()
            if row is None:
                return None
            return self._row_to_record(row)
        finally:
            conn.close()

    def list_editions(self) -> list[LexiconEditionRecord]:
        """List all persisted editions ordered newest first."""
        conn = open_wal_connection(self._db_path)
        try:
            rows = conn.execute(
                "SELECT * FROM lexicon_editions ORDER BY version_num DESC"
            ).fetchall()
            return [self._row_to_record(r) for r in rows]
        finally:
            conn.close()

    def ensure_seeded(
        self,
        *,
        edition_id: str,
        payload: dict[str, Any],
        notes: str = "initial_seed",
    ) -> LexiconEditionRecord:
        """Idempotently seed version 1 if no editions exist yet."""
        existing = self.get_active_edition()
        if existing is not None:
            return existing
        return self.commit_new_edition(
            edition_id=edition_id,
            payload=payload,
            expected_version=0,
            notes=notes,
        )

    def commit_new_edition(
        self,
        *,
        edition_id: str,
        payload: dict[str, Any],
        expected_version: int,
        notes: str = "",
    ) -> LexiconEditionRecord:
        """Atomically publish a new lexicon edition if expected_version matches active_version."""
        now_iso = datetime.now(timezone.utc).isoformat()
        config_hash = canonical_json_hash(payload)
        payload_json = json.dumps(payload, sort_keys=True, ensure_ascii=False)

        conn = open_wal_connection(self._db_path)
        try:
            conn.execute("BEGIN IMMEDIATE;")
            ptr = conn.execute(
                "SELECT active_version FROM active_pointer WHERE singleton_id = 1"
            ).fetchone()
            current_version = int(ptr["active_version"]) if ptr is not None else 0

            if expected_version != current_version:
                conn.execute("ROLLBACK;")
                raise ReedDomainError(
                    "ERR_STALE_VERSION_CONFLICT",
                    f"Optimistic lock failed: expected_version={expected_version}, current_version={current_version}",
                    http_status=409,
                    details={
                        "expected_version": expected_version,
                        "current_version": current_version,
                        "edition_id": edition_id,
                    },
                )

            dup = conn.execute(
                "SELECT version_num FROM lexicon_editions WHERE edition_id = ?",
                (edition_id,),
            ).fetchone()
            if dup is not None:
                conn.execute("ROLLBACK;")
                raise ReedDomainError(
                    "ERR_DUPLICATE_EDITION_ID",
                    f"Edition ID already exists: {edition_id}",
                    http_status=409,
                    details={"edition_id": edition_id, "existing_version": int(dup["version_num"])},
                )

            max_row = conn.execute("SELECT COALESCE(MAX(version_num), 0) AS mx FROM lexicon_editions").fetchone()
            new_version = int(max_row["mx"]) + 1

            if current_version > 0:
                conn.execute(
                    "UPDATE lexicon_editions SET status = ? WHERE version_num = ?",
                    (EditionStatus.SUPERSEDED.value, current_version),
                )

            conn.execute(
                """
                INSERT INTO lexicon_editions(
                    version_num, edition_id, config_hash, status, created_at_utc, notes, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_version,
                    edition_id,
                    config_hash,
                    EditionStatus.ACTIVE.value,
                    now_iso,
                    notes,
                    payload_json,
                ),
            )
            conn.execute(
                """
                INSERT INTO active_pointer(singleton_id, active_version, active_edition_id, config_hash, updated_at_utc)
                VALUES (1, ?, ?, ?, ?)
                ON CONFLICT(singleton_id) DO UPDATE SET
                    active_version = excluded.active_version,
                    active_edition_id = excluded.active_edition_id,
                    config_hash = excluded.config_hash,
                    updated_at_utc = excluded.updated_at_utc
                """,
                (new_version, edition_id, config_hash, now_iso),
            )
            conn.execute("COMMIT;")
            return LexiconEditionRecord(
                version_num=new_version,
                edition_id=edition_id,
                config_hash=config_hash,
                status=EditionStatus.ACTIVE,
                created_at_utc=now_iso,
                notes=notes,
                payload=payload,
            )
        except ReedDomainError:
            raise
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def rollback_to_version(
        self,
        *,
        expected_version: int,
        target_version: int | None = None,
    ) -> tuple[LexiconEditionRecord, int]:
        """Atomically roll back active pointer to target_version (or previous superseded version)."""
        now_iso = datetime.now(timezone.utc).isoformat()
        conn = open_wal_connection(self._db_path)
        try:
            conn.execute("BEGIN IMMEDIATE;")
            ptr = conn.execute(
                "SELECT active_version FROM active_pointer WHERE singleton_id = 1"
            ).fetchone()
            if ptr is None:
                conn.execute("ROLLBACK;")
                raise ReedDomainError(
                    "ERR_NO_ACTIVE_EDITION",
                    "Cannot rollback when no edition is active",
                    http_status=404,
                )
            current_version = int(ptr["active_version"])
            if expected_version != current_version:
                conn.execute("ROLLBACK;")
                raise ReedDomainError(
                    "ERR_STALE_VERSION_CONFLICT",
                    f"Rollback lock failed: expected_version={expected_version}, current_version={current_version}",
                    http_status=409,
                    details={"expected_version": expected_version, "current_version": current_version},
                )

            if target_version is not None:
                target_row = conn.execute(
                    "SELECT * FROM lexicon_editions WHERE version_num = ?",
                    (target_version,),
                ).fetchone()
            else:
                target_row = conn.execute(
                    "SELECT * FROM lexicon_editions WHERE version_num < ? ORDER BY version_num DESC LIMIT 1",
                    (current_version,),
                ).fetchone()

            if target_row is None or int(target_row["version_num"]) == current_version:
                conn.execute("ROLLBACK;")
                raise ReedDomainError(
                    "ERR_ROLLBACK_TARGET_UNAVAILABLE",
                    "No valid prior edition exists for rollback",
                    http_status=400,
                    details={"current_version": current_version, "target_version": target_version},
                )

            chosen_ver = int(target_row["version_num"])
            conn.execute(
                "UPDATE lexicon_editions SET status = ? WHERE version_num = ?",
                (EditionStatus.ROLLED_BACK.value, current_version),
            )
            conn.execute(
                "UPDATE lexicon_editions SET status = ? WHERE version_num = ?",
                (EditionStatus.ACTIVE.value, chosen_ver),
            )
            conn.execute(
                """
                UPDATE active_pointer
                SET active_version = ?, active_edition_id = ?, config_hash = ?, updated_at_utc = ?
                WHERE singleton_id = 1
                """,
                (
                    chosen_ver,
                    str(target_row["edition_id"]),
                    str(target_row["config_hash"]),
                    now_iso,
                ),
            )
            conn.execute("COMMIT;")
            record = LexiconEditionRecord(
                version_num=chosen_ver,
                edition_id=str(target_row["edition_id"]),
                config_hash=str(target_row["config_hash"]),
                status=EditionStatus.ACTIVE,
                created_at_utc=str(target_row["created_at_utc"]),
                notes=str(target_row["notes"]),
                payload=json.loads(str(target_row["payload_json"])),
            )
            return (record, current_version)
        except ReedDomainError:
            raise
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    @staticmethod
    def _row_to_record(row: Any) -> LexiconEditionRecord:
        return LexiconEditionRecord(
            version_num=int(row["version_num"]),
            edition_id=str(row["edition_id"]),
            config_hash=str(row["config_hash"]),
            status=EditionStatus(str(row["status"])),
            created_at_utc=str(row["created_at_utc"]),
            notes=str(row["notes"]),
            payload=json.loads(str(row["payload_json"])),
        )
