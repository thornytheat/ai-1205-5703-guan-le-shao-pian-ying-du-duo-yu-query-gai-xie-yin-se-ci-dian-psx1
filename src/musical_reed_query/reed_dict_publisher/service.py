"""Public service facade for M6 edition publishing, rollback, and cross-module propagation."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from musical_reed_query.core import ReedDomainError
from musical_reed_query.discontinued_lot_gate.contracts import DiscontinuedLotRule, LotDisposition
from musical_reed_query.discontinued_lot_gate.service import DiscontinuedLotGateService
from musical_reed_query.mouthpiece_syngraph.contracts import CatalogSkuNode, RewriteEdge
from musical_reed_query.mouthpiece_syngraph.service import MouthpieceSyngraphService
from musical_reed_query.reed_rewrite_ledger.contracts import EditionTransitionEvent
from musical_reed_query.reed_rewrite_ledger.service import ReedRewriteLedgerService
from musical_reed_query.timbre_logit_scorer.service import TimbreLogitScorerService

from .contracts import EditionDeployOutcome, LexiconEditionRecord
from .lexicon_wal import SqliteLexiconWalStore


def _parse_iso_utc(raw: str) -> datetime:
    cleaned = raw.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    return datetime.fromisoformat(cleaned)


def _extract_catalog_nodes(payload: dict[str, Any]) -> tuple[CatalogSkuNode, ...]:
    nodes: list[CatalogSkuNode] = []
    for item in payload.get("catalog_skus", ()):
        nodes.append(
            CatalogSkuNode(
                sku_id=str(item["sku_id"]),
                brand=str(item["brand"]),
                cut=str(item["cut"]),
                cut_style=str(item["cut_style"]),
                instrument=str(item["instrument"]),
                label_strength=float(item["label_strength"]),
                stiffness_index=float(item["stiffness_index"]),
                tip_opening_min_mm=float(item["tip_opening_min_mm"]),
                tip_opening_max_mm=float(item["tip_opening_max_mm"]),
                facing_length=str(item["facing_length"]),
                timbre_vector=tuple(float(v) for v in item["timbre_vector"]),
                active_lot=str(item.get("active_lot", "")),
            )
        )
    return tuple(nodes)


def _extract_rewrite_edges(payload: dict[str, Any]) -> tuple[RewriteEdge, ...]:
    edges: list[RewriteEdge] = []
    for item in payload.get("rewrite_edges", ()):
        edges.append(
            RewriteEdge(
                src=str(item["src"]),
                dst=str(item["dst"]),
                weight=float(item["weight"]),
                reason=str(item.get("reason", "cross_brand_step")),
            )
        )
    return tuple(edges)


def _extract_lot_rules(payload: dict[str, Any]) -> tuple[DiscontinuedLotRule, ...]:
    rules: list[DiscontinuedLotRule] = []
    for item in payload.get("lots", ()):
        rules.append(
            DiscontinuedLotRule(
                lot_code=str(item["lot_code"]).upper(),
                brand=str(item["brand"]),
                cut=str(item["cut"]),
                instrument=str(item["instrument"]),
                sku_id=str(item["sku_id"]),
                disposition=LotDisposition(str(item["disposition"])),
                reason=str(item["reason"]),
                replacement_sku=str(item.get("replacement_sku", "")),
                replacement_lot=str(item.get("replacement_lot", "")),
                valid_from=_parse_iso_utc(str(item["valid_from"])),
                valid_until=_parse_iso_utc(str(item["valid_until"])),
                priority=int(item.get("priority", 50)),
            )
        )
    return tuple(rules)


class ReedDictPublisherService:
    """Publishes or rolls back reed lexicon editions and invalidates downstream caches."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        syngraph: MouthpieceSyngraphService | None = None,
        lot_gate: DiscontinuedLotGateService | None = None,
        timbre_scorer: TimbreLogitScorerService | None = None,
        ledger: ReedRewriteLedgerService | None = None,
    ) -> None:
        self._store = SqliteLexiconWalStore(db_path)
        self._syngraph = syngraph
        self._lot_gate = lot_gate
        self._timbre_scorer = timbre_scorer
        self._ledger = ledger

    def active_edition(self) -> LexiconEditionRecord:
        record = self._store.get_active_edition()
        if record is None:
            raise ReedDomainError("ERR_NO_ACTIVE_EDITION", "Lexicon store has not been seeded", http_status=404)
        return record

    def list_editions(self) -> list[LexiconEditionRecord]:
        return self._store.list_editions()

    def seed_initial(self, *, edition_id: str, payload: dict[str, Any], notes: str = "initial_seed") -> LexiconEditionRecord:
        record = self._store.ensure_seeded(edition_id=edition_id, payload=payload, notes=notes)
        self._propagate(record, action="SEED", record_ledger=False)
        return record

    def deploy_edition(
        self,
        *,
        edition_id: str,
        payload: dict[str, Any],
        expected_version: int,
        notes: str = "",
        actor: str = "lexicon_admin",
    ) -> EditionDeployOutcome:
        """Validate graph acyclicity, commit with optimistic lock, and invalidate downstream caches."""
        edges = _extract_rewrite_edges(payload)
        if self._syngraph is not None and edges:
            cycle_diag = self._syngraph.validate_graph(edges)
            if cycle_diag.has_cycle:
                raise ReedDomainError(
                    "ERR_SYNONYM_CYCLE",
                    f"Rejected edition {edition_id}: rewrite graph contains cycle {cycle_diag.cycle_paths[0]}",
                    http_status=422,
                    details=cycle_diag.to_dict(),
                )

        prev = self._store.get_active_edition()
        prev_ver = prev.version_num if prev is not None else None
        record = self._store.commit_new_edition(
            edition_id=edition_id,
            payload=payload,
            expected_version=expected_version,
            notes=notes,
        )
        invalidated = self._propagate(record, action="DEPLOY", actor=actor, record_ledger=True)
        return EditionDeployOutcome(
            action="DEPLOY",
            edition=record,
            previous_version=prev_ver,
            invalidated_caches=invalidated,
        )

    def rollback_edition(
        self,
        *,
        expected_version: int,
        target_version: int | None = None,
        actor: str = "lexicon_admin",
    ) -> EditionDeployOutcome:
        """Atomically roll back active edition and propagate cache invalidation across modules."""
        record, prev_ver = self._store.rollback_to_version(
            expected_version=expected_version,
            target_version=target_version,
        )
        invalidated = self._propagate(record, action="ROLLBACK", actor=actor, record_ledger=True)
        return EditionDeployOutcome(
            action="ROLLBACK",
            edition=record,
            previous_version=prev_ver,
            invalidated_caches=invalidated,
        )

    def _propagate(
        self,
        record: LexiconEditionRecord,
        *,
        action: str,
        actor: str = "system",
        record_ledger: bool = True,
    ) -> dict[str, int]:
        """Propagate (edition_id, config_hash) to syngraph, lot_gate, timbre_scorer, and ledger."""
        invalidated: dict[str, int] = {}
        payload = record.payload
        nodes = _extract_catalog_nodes(payload) if "catalog_skus" in payload else None
        edges = _extract_rewrite_edges(payload) if "rewrite_edges" in payload else None
        lots = _extract_lot_rules(payload) if "lots" in payload else None
        policy = payload.get("policy", {})

        if self._syngraph is not None:
            drift = float(policy["max_total_stiffness_drift"]) if "max_total_stiffness_drift" in policy else None
            invalidated["mouthpiece_syngraph"] = self._syngraph.invalidate_edition(
                record.edition_id,
                record.config_hash,
                nodes=nodes,
                edges=edges,
                max_total_drift=drift,
            )

        if self._lot_gate is not None:
            invalidated["discontinued_lot_gate"] = self._lot_gate.invalidate_edition(
                record.edition_id,
                record.config_hash,
                rules=lots,
            )

        if self._timbre_scorer is not None:
            temp = float(policy["temperature"]) if "temperature" in policy else None
            ood_th = float(policy["ood_energy_threshold"]) if "ood_energy_threshold" in policy else None
            invalidated["timbre_logit_scorer"] = self._timbre_scorer.invalidate_edition(
                record.edition_id,
                record.config_hash,
                temperature=temp,
                ood_energy_threshold=ood_th,
            )

        if record_ledger and self._ledger is not None:
            self._ledger.record_edition_transition(
                EditionTransitionEvent(
                    action=action,
                    edition_id=record.edition_id,
                    version_num=record.version_num,
                    config_hash=record.config_hash,
                    invalidated_caches=invalidated,
                    actor=actor,
                )
            )
        return invalidated
