"""Version basis and inspection receipt builders.

A 哨片批查回执 (reed batch inspection receipt) must name the exact two version axes
that produced every result so later review can replay the historical conclusion:

* the dictionary edition (`edition_id` / `version_num` / `config_hash`);
* the calibration version (`calibration_id` / `calibration_hash` / source).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import uuid
from typing import Any

from musical_reed_query.calibration_governance.contracts import CalibrationVersion
from musical_reed_query.reed_dict_publisher.contracts import LexiconEditionRecord


RECEIPT_SCHEMA = "reed-inspection-receipt/v1"
BATCH_RECEIPT_SCHEMA = "reed-batch-receipt/v1"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_receipt_id(prefix: str = "RCP") -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    return f"{prefix}-{stamp}-{uuid.uuid4().hex[:8]}"


def new_batch_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    return f"BATCH-{stamp}-{uuid.uuid4().hex[:6]}"


@dataclass(frozen=True)
class VersionBasis:
    """Immutable snapshot of the dictionary + calibration versions behind a result."""

    dictionary_edition_id: str
    dictionary_version_num: int
    dictionary_config_hash: str
    calibration_id: str
    calibration_hash: str
    calibration_source: str
    calibration_temperature: float
    calibration_ood_energy_threshold: float
    calibration_ood_distance_threshold: float
    batch_id: str | None = None
    pin_scope: str = "SINGLE_QUERY"

    @classmethod
    def from_records(
        cls,
        edition: LexiconEditionRecord,
        calibration: CalibrationVersion,
        *,
        batch_id: str | None = None,
        pin_scope: str = "SINGLE_QUERY",
    ) -> "VersionBasis":
        source = (
            calibration.source.value
            if hasattr(calibration.source, "value")
            else str(calibration.source)
        )
        return cls(
            dictionary_edition_id=edition.edition_id,
            dictionary_version_num=int(edition.version_num),
            dictionary_config_hash=edition.config_hash,
            calibration_id=calibration.calibration_id,
            calibration_hash=calibration.calibration_hash,
            calibration_source=source,
            calibration_temperature=float(calibration.temperature),
            calibration_ood_energy_threshold=float(calibration.ood_energy_threshold),
            calibration_ood_distance_threshold=float(calibration.ood_distance_threshold),
            batch_id=batch_id,
            pin_scope=pin_scope,
        )

    def dictionary_block(self) -> dict[str, Any]:
        return {
            "edition_id": self.dictionary_edition_id,
            "dictionary_edition_id": self.dictionary_edition_id,
            "version_num": self.dictionary_version_num,
            "dictionary_version_num": self.dictionary_version_num,
            "config_hash": self.dictionary_config_hash,
            "dictionary_config_hash": self.dictionary_config_hash,
        }

    def calibration_block(self) -> dict[str, Any]:
        return {
            "calibration_id": self.calibration_id,
            "calibration_version": self.calibration_id,
            "calibration_hash": self.calibration_hash,
            "calibration_source": self.calibration_source,
            "temperature": round(self.calibration_temperature, 6),
            "ood_energy_threshold": round(self.calibration_ood_energy_threshold, 4),
            "ood_distance_threshold": round(self.calibration_ood_distance_threshold, 4),
        }

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "schema": RECEIPT_SCHEMA,
            "batch_id": self.batch_id,
            "pin_scope": self.pin_scope,
            **self.dictionary_block(),
            **self.calibration_block(),
        }
        return data


def build_query_receipt(
    *,
    receipt_id: str,
    query_id: str,
    basis: VersionBasis,
    issued_at_utc: str,
    lot_blocked: bool,
    block_disposition: str | None,
    top_target_sku: str | None,
    ledger_seq_id: int | None,
) -> dict[str, Any]:
    """Build the per-query receipt block embedded in a pipeline result."""
    return {
        "schema": RECEIPT_SCHEMA,
        "receipt_id": receipt_id,
        "query_id": query_id,
        "batch_id": basis.batch_id,
        "issued_at_utc": issued_at_utc,
        "pin_scope": basis.pin_scope,
        # Flattened version axes for convenient复查 / alternate consumers.
        "edition_id": basis.dictionary_edition_id,
        "dictionary_edition_id": basis.dictionary_edition_id,
        "version_num": basis.dictionary_version_num,
        "dictionary_version_num": basis.dictionary_version_num,
        "config_hash": basis.dictionary_config_hash,
        "dictionary_config_hash": basis.dictionary_config_hash,
        "calibration_id": basis.calibration_id,
        "calibration_version": basis.calibration_id,
        "calibration_hash": basis.calibration_hash,
        "calibration_source": basis.calibration_source,
        "dictionary": basis.dictionary_block(),
        "calibration": basis.calibration_block(),
        "lot_blocked": bool(lot_blocked),
        "block_disposition": block_disposition,
        "top_target_sku": top_target_sku,
        "ledger_seq_id": ledger_seq_id,
    }
