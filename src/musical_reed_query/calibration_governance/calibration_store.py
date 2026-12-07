"""SQLite WAL persistence for calibration versions and the active-calibration pointer."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from musical_reed_query.core import open_wal_connection

from .contracts import CalibrationStatus, CalibrationVersion


class SqliteCalibrationStore:
    """Append-only calibration version registry with a singleton active pointer."""

    def __init__(self, db_path: str | Path) -> None:
        self._db_path = Path(db_path)
        self._init_schema()

    def _init_schema(self) -> None:
        conn = open_wal_connection(self._db_path)
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS calibration_versions (
                    calibration_id TEXT PRIMARY KEY,
                    source TEXT NOT NULL,
                    status TEXT NOT NULL,
                    based_edition_id TEXT NOT NULL,
                    based_config_hash TEXT NOT NULL,
                    temperature REAL NOT NULL,
                    ood_energy_threshold REAL NOT NULL,
                    ood_distance_threshold REAL NOT NULL,
                    calibration_hash TEXT NOT NULL,
                    sample_count INTEGER NOT NULL DEFAULT 0,
                    raw_ece REAL,
                    calibrated_ece REAL,
                    raw_nll REAL,
                    calibrated_nll REAL,
                    decision_mode TEXT NOT NULL DEFAULT '',
                    decision_reasons_json TEXT NOT NULL DEFAULT '[]',
                    gate_results_json TEXT NOT NULL DEFAULT '{}',
                    evidence_json TEXT NOT NULL DEFAULT '{}',
                    notes TEXT NOT NULL DEFAULT '',
                    created_at_utc TEXT NOT NULL,
                    decided_at_utc TEXT,
                    activated_at_utc TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS active_calibration_pointer (
                    singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
                    active_calibration_id TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_calib_based_edition "
                "ON calibration_versions(based_edition_id, created_at_utc)"
            )
        finally:
            conn.close()

    @staticmethod
    def _row_to_record(row: Any) -> CalibrationVersion:
        import json

        return CalibrationVersion(
            calibration_id=str(row["calibration_id"]),
            source=str(row["source"]),
            status=CalibrationStatus(str(row["status"])),
            based_edition_id=str(row["based_edition_id"]),
            based_config_hash=str(row["based_config_hash"]),
            temperature=float(row["temperature"]),
            ood_energy_threshold=float(row["ood_energy_threshold"]),
            ood_distance_threshold=float(row["ood_distance_threshold"]),
            calibration_hash=str(row["calibration_hash"]),
            sample_count=int(row["sample_count"]),
            raw_ece=row["raw_ece"],
            calibrated_ece=row["calibrated_ece"],
            raw_nll=row["raw_nll"],
            calibrated_nll=row["calibrated_nll"],
            decision_mode=str(row["decision_mode"]),
            decision_reasons=tuple(json.loads(str(row["decision_reasons_json"]))),
            gate_results=json.loads(str(row["gate_results_json"])),
            evidence=json.loads(str(row["evidence_json"])),
            notes=str(row["notes"]),
            created_at_utc=str(row["created_at_utc"]),
            decided_at_utc=row["decided_at_utc"],
            activated_at_utc=row["activated_at_utc"],
        )

    def insert(self, record: CalibrationVersion) -> None:
        """Insert a newly proposed calibration version (typically STAGED)."""
        import json

        conn = open_wal_connection(self._db_path)
        try:
            conn.execute(
                """
                INSERT INTO calibration_versions(
                    calibration_id, source, status, based_edition_id, based_config_hash,
                    temperature, ood_energy_threshold, ood_distance_threshold, calibration_hash,
                    sample_count, raw_ece, calibrated_ece, raw_nll, calibrated_nll,
                    decision_mode, decision_reasons_json, gate_results_json, evidence_json,
                    notes, created_at_utc, decided_at_utc, activated_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.calibration_id,
                    record.source.value if hasattr(record.source, "value") else str(record.source),
                    record.status.value if hasattr(record.status, "value") else str(record.status),
                    record.based_edition_id,
                    record.based_config_hash,
                    record.temperature,
                    record.ood_energy_threshold,
                    record.ood_distance_threshold,
                    record.calibration_hash,
                    record.sample_count,
                    record.raw_ece,
                    record.calibrated_ece,
                    record.raw_nll,
                    record.calibrated_nll,
                    record.decision_mode,
                    json.dumps(list(record.decision_reasons), ensure_ascii=False),
                    "{}",
                    json.dumps(record.evidence or {}, sort_keys=True, ensure_ascii=False),
                    record.notes,
                    record.created_at_utc,
                    record.decided_at_utc,
                    record.activated_at_utc,
                ),
            )
        finally:
            conn.close()

    def update_decision(
        self,
        calibration_id: str,
        *,
        status: CalibrationStatus,
        decision_mode: str,
        reasons: tuple[str, ...] | list[str],
        gate_results: dict[str, Any],
        decided_at_utc: str,
        activated_at_utc: str | None = None,
    ) -> None:
        """Persist the adjudication outcome for a proposal."""
        import json

        conn = open_wal_connection(self._db_path)
        try:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                """
                UPDATE calibration_versions
                SET status = ?, decision_mode = ?, decision_reasons_json = ?,
                    gate_results_json = ?, decided_at_utc = ?, activated_at_utc = ?
                WHERE calibration_id = ?
                """,
                (
                    status.value,
                    decision_mode,
                    json.dumps(list(reasons), ensure_ascii=False),
                    json.dumps(gate_results or {}, sort_keys=True, ensure_ascii=False),
                    decided_at_utc,
                    activated_at_utc,
                    calibration_id,
                ),
            )
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def set_active(self, calibration_id: str, *, activated_at_utc: str) -> None:
        """Atomically promote a calibration version to ACTIVE and move the pointer."""
        conn = open_wal_connection(self._db_path)
        try:
            conn.execute("BEGIN IMMEDIATE;")
            target = conn.execute(
                "SELECT calibration_id FROM calibration_versions WHERE calibration_id = ?",
                (calibration_id,),
            ).fetchone()
            if target is None:
                conn.execute("ROLLBACK;")
                raise KeyError(f"Unknown calibration version: {calibration_id}")
            conn.execute(
                "UPDATE calibration_versions SET status = ? WHERE status = ?",
                (CalibrationStatus.SUPERSEDED.value, CalibrationStatus.ACTIVE.value),
            )
            conn.execute(
                "UPDATE calibration_versions SET status = ?, activated_at_utc = ? WHERE calibration_id = ?",
                (CalibrationStatus.ACTIVE.value, activated_at_utc, calibration_id),
            )
            conn.execute(
                """
                INSERT INTO active_calibration_pointer(singleton_id, active_calibration_id, updated_at_utc)
                VALUES (1, ?, ?)
                ON CONFLICT(singleton_id) DO UPDATE SET
                    active_calibration_id = excluded.active_calibration_id,
                    updated_at_utc = excluded.updated_at_utc
                """,
                (calibration_id, activated_at_utc),
            )
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def retire_active(self) -> str | None:
        """Mark the current online calibration SUPERSEDED and clear the pointer (edition switch)."""
        conn = open_wal_connection(self._db_path)
        try:
            conn.execute("BEGIN IMMEDIATE;")
            ptr = conn.execute(
                "SELECT active_calibration_id FROM active_calibration_pointer WHERE singleton_id = 1"
            ).fetchone()
            active_id = str(ptr["active_calibration_id"]) if ptr is not None else None
            if active_id is not None:
                conn.execute(
                    "UPDATE calibration_versions SET status = ? WHERE calibration_id = ?",
                    (CalibrationStatus.SUPERSEDED.value, active_id),
                )
            conn.execute("DELETE FROM active_calibration_pointer WHERE singleton_id = 1")
            conn.execute("COMMIT;")
            return active_id
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def get(self, calibration_id: str) -> CalibrationVersion | None:
        conn = open_wal_connection(self._db_path)
        try:
            row = conn.execute(
                "SELECT * FROM calibration_versions WHERE calibration_id = ?",
                (calibration_id,),
            ).fetchone()
            return self._row_to_record(row) if row is not None else None
        finally:
            conn.close()

    def get_active(self) -> CalibrationVersion | None:
        """Return the currently pointed-to ACTIVE online calibration, or None for bundled basis."""
        conn = open_wal_connection(self._db_path)
        try:
            ptr = conn.execute(
                "SELECT active_calibration_id FROM active_calibration_pointer WHERE singleton_id = 1"
            ).fetchone()
            if ptr is None:
                return None
            row = conn.execute(
                "SELECT * FROM calibration_versions WHERE calibration_id = ?",
                (str(ptr["active_calibration_id"]),),
            ).fetchone()
            return self._row_to_record(row) if row is not None else None
        finally:
            conn.close()

    def list_versions(self) -> list[CalibrationVersion]:
        conn = open_wal_connection(self._db_path)
        try:
            rows = conn.execute(
                "SELECT * FROM calibration_versions ORDER BY created_at_utc DESC, calibration_id DESC"
            ).fetchall()
            return [self._row_to_record(r) for r in rows]
        finally:
            conn.close()
