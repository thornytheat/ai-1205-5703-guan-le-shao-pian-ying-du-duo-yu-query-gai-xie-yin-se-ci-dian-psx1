"""Infrastructure layer: SQLite WAL connection, atomic JSON I/O, state path resolution, and domain errors."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
from pathlib import Path
from typing import Any


class ReedDomainError(Exception):
    """Structured domain exception carrying an explicit error code and HTTP status."""

    def __init__(
        self,
        error_code: str,
        message: str,
        *,
        http_status: int = 400,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message
        self.http_status = http_status
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {
            "error_code": self.error_code,
            "message": self.message,
            "http_status": self.http_status,
            "details": self.details,
        }


def project_root_dir() -> Path:
    """Resolve the repository root relative to this source file."""
    return Path(__file__).resolve().parents[3]


def _is_dir_writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def resolve_state_dir(explicit_dir: str | Path | None = None) -> Path:
    """Resolve a writable state directory, safely falling back when workspace is read-only."""
    candidates: list[Path] = []
    if explicit_dir is not None:
        candidates.append(Path(explicit_dir))
    env_dir = os.environ.get("REED_STATE_DIR")
    if env_dir:
        candidates.append(Path(env_dir))
    candidates.append(Path(tempfile.gettempdir()) / "musical_reed_query_state")

    for candidate in candidates:
        if _is_dir_writable(candidate):
            return candidate
    raise ReedDomainError(
        "ERR_STATE_DIR_UNWRITABLE",
        "No writable state directory could be initialized",
        http_status=500,
        details={"candidates": [str(c) for c in candidates]},
    )


def load_json_asset(path: str | Path) -> dict[str, Any]:
    """Load a UTF-8 JSON configuration or fixture file with explicit error reporting."""
    target = Path(path)
    if not target.is_file():
        raise ReedDomainError(
            "ERR_ASSET_NOT_FOUND",
            f"Required JSON asset not found: {target}",
            http_status=404,
            details={"path": str(target)},
        )
    try:
        raw = target.read_text(encoding="utf-8-sig")
        data = json.loads(raw)
    except (OSError, json.JSONDecodeError) as exc:
        raise ReedDomainError(
            "ERR_ASSET_INVALID_JSON",
            f"Failed to parse JSON asset {target}: {exc}",
            http_status=422,
            details={"path": str(target)},
        ) from exc
    if not isinstance(data, dict):
        raise ReedDomainError(
            "ERR_ASSET_SCHEMA",
            f"JSON asset root must be an object: {target}",
            http_status=422,
            details={"path": str(target)},
        )
    return data


def atomic_write_json(path: str | Path, payload: Any) -> Path:
    """Atomically persist JSON data using a same-directory temporary file and os.replace."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise
    return target


def open_wal_connection(db_path: str | Path) -> sqlite3.Connection:
    """Open a SQLite connection configured for WAL mode and row dict-like access."""
    target = Path(db_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), timeout=10.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def canonical_json_hash(payload: Any) -> str:
    """Compute a stable SHA-256 hex digest over canonicalized JSON content."""
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()
