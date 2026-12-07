"""Data contracts for reed lexicon editions, optimistic locks, and deployment outcomes."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class EditionStatus(str, Enum):
    """Lifecycle status of a published reed dictionary edition."""

    ACTIVE = "ACTIVE"
    SUPERSEDED = "SUPERSEDED"
    ROLLED_BACK = "ROLLED_BACK"


@dataclass(frozen=True)
class LexiconEditionRecord:
    """Versioned reed dictionary snapshot stored in SQLite WAL."""

    version_num: int
    edition_id: str
    config_hash: str
    status: EditionStatus
    created_at_utc: str
    notes: str
    payload: dict[str, Any] = field(default_factory=dict)

    def to_dict(self, *, include_payload: bool = False) -> dict[str, Any]:
        data: dict[str, Any] = {
            "version_num": self.version_num,
            "edition_id": self.edition_id,
            "config_hash": self.config_hash,
            "status": self.status.value,
            "created_at_utc": self.created_at_utc,
            "notes": self.notes,
        }
        if include_payload:
            data["payload"] = self.payload
        return data


@dataclass(frozen=True)
class EditionDeployOutcome:
    """Result of an atomic deploy or rollback including downstream cache invalidation counts."""

    action: str
    edition: LexiconEditionRecord
    previous_version: int | None
    invalidated_caches: dict[str, int]

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "edition": self.edition.to_dict(include_payload=False),
            "previous_version": self.previous_version,
            "invalidated_caches": dict(self.invalidated_caches),
        }
