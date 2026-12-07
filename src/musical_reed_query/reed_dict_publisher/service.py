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
from musical_reed_query.reed_rewrite_ledger.contracts import (
    EditionTransitionEvent,
    LedgerEntryKind,
)
from musical_reed_query.reed_rewrite_ledger.service import ReedRewriteLedgerService
from musical_reed_query.timbre_logit_scorer.service import TimbreLogitScorerService

from .contracts import EditionDeployOutcome, LexiconEditionRecord
from .lexicon_wal import (
    SqliteLexiconWalStore,
    deploy_intent_key,
    rollback_intent_key,
)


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
    """Publishes or rolls back reed lexicon editions and invalidates downstream caches.

    Audit transitions are written through a transactional outbox (``audit_intents``) that is
    committed together with the edition switch. ``recover_audit_writes`` redelivers any
    interrupted audit writes and reconciles edition rows that never reached the ledger, so a
    dictionary switch that took effect remains discoverable after recovery.
    """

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

    @property
    def store(self) -> SqliteLexiconWalStore:
        """Expose the underlying WAL store for historical lookups and recovery tooling."""
        return self._store

    def active_edition(self) -> LexiconEditionRecord:
        record = self._store.get_active_edition()
        if record is None:
            raise ReedDomainError("ERR_NO_ACTIVE_EDITION", "Lexicon store has not been seeded", http_status=404)
        return record

    def list_editions(self) -> list[LexiconEditionRecord]:
        return self._store.list_editions()

    def get_edition(self, *, edition_id: str | None = None, version_num: int | None = None) -> LexiconEditionRecord | None:
        """Resolve a historical edition by id or version number for point-in-time replay."""
        if edition_id is not None:
            return self._store.get_edition_by_id(edition_id)
        if version_num is not None:
            return self._store.get_edition_by_version(version_num)
        return None

    def seed_initial(self, *, edition_id: str, payload: dict[str, Any], notes: str = "initial_seed") -> LexiconEditionRecord:
        record = self._store.ensure_seeded(edition_id=edition_id, payload=payload, notes=notes)
        self._propagate(record, action="SEED", actor="system")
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
            audit_intent_action="DEPLOY",
            actor=actor,
        )
        invalidated = self._propagate(record, action="DEPLOY", actor=actor)
        intent_key = deploy_intent_key(record.version_num, record.edition_id)
        self._attach_transition_event(
            intent_key=intent_key,
            event=EditionTransitionEvent(
                action="DEPLOY",
                edition_id=record.edition_id,
                version_num=record.version_num,
                config_hash=record.config_hash,
                invalidated_caches=invalidated,
                actor=actor,
                intent_key=intent_key,
            ),
        )
        self._flush_audit_intents()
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
            actor=actor,
        )
        invalidated = self._propagate(record, action="ROLLBACK", actor=actor)
        intent_key = rollback_intent_key(prev_ver, record.version_num)
        self._attach_transition_event(
            intent_key=intent_key,
            event=EditionTransitionEvent(
                action="ROLLBACK",
                edition_id=record.edition_id,
                version_num=record.version_num,
                config_hash=record.config_hash,
                invalidated_caches=invalidated,
                actor=actor,
                intent_key=intent_key,
            ),
        )
        self._flush_audit_intents()
        return EditionDeployOutcome(
            action="ROLLBACK",
            edition=record,
            previous_version=prev_ver,
            invalidated_caches=invalidated,
        )

    def _attach_transition_event(self, *, intent_key: str, event: EditionTransitionEvent) -> None:
        """Update the outbox intent with the final event payload (cache counts included)."""
        payload = event.to_dict()
        self._store.update_intent_event_payload(intent_key, payload)

    def _event_from_intent(self, intent: dict[str, Any]) -> EditionTransitionEvent:
        event_payload = intent["event_payload"]
        return EditionTransitionEvent(
            action=str(event_payload.get("action", intent["action"])),
            edition_id=str(event_payload.get("edition_id", intent["edition_id"])),
            version_num=int(event_payload.get("version_num", intent["version_num"])),
            config_hash=str(event_payload.get("config_hash", intent["config_hash"])),
            invalidated_caches=dict(event_payload.get("invalidated_caches", {})),
            actor=str(event_payload.get("actor", "system")),
            intent_key=intent["intent_key"],
            recovered=bool(event_payload.get("recovered", False)),
            recovery_reason=str(event_payload.get("recovery_reason", "")),
        )

    def _deliver_intent(self, intent: dict[str, Any]) -> str:
        """Deliver one outbox intent to the ledger and mark it sent. Returns the key."""
        key = intent["intent_key"]
        if self._ledger is None:
            # No audit sink configured in this wiring; drop the intent as delivered.
            self._store.mark_intent_sent(key)
            return key
        event = self._event_from_intent(intent)
        try:
            self._ledger.record_edition_transition(event, idempotency_key=key)
            self._store.mark_intent_sent(key)
        except Exception:
            # Keep the intent PENDING so a later recovery pass retries.
            self._store.mark_intent_failed(key)
            raise
        return key

    def _flush_audit_intents(self) -> list[str]:
        """Deliver all pending outbox intents to the hash-chained ledger exactly once."""
        return [self._deliver_intent(intent) for intent in self._store.list_pending_intents()]

    def recover_audit_writes(self) -> dict[str, Any]:
        """Recover audit continuity after an interrupted ledger write or process restart.

        Two layers are reconciled:

        1. transactional outbox intents left PENDING because ledger delivery was interrupted;
        2. edition rows whose transition event is absent from the ledger entirely (e.g. a
           crash between the edition commit and outbox/audit write in an older path).

        Every repaired entry is appended to the same SHA-256 hash chain and marked
        ``recovered=True``; the chain remains verifiable.
        """
        flushed: list[str] = []
        flush_errors: list[dict[str, str]] = []
        for intent in self._store.list_pending_intents():
            try:
                flushed.append(self._deliver_intent(intent))
            except Exception as exc:  # noqa: BLE001 - recovery must report and continue
                flush_errors.append({"intent_key": intent["intent_key"], "error": f"{type(exc).__name__}: {exc}"})

        recovered: list[dict[str, Any]] = self._reconcile_missing_transitions()
        report: dict[str, Any] = {
            "flushed_intent_keys": flushed,
            "flush_errors": flush_errors,
            "recovered_transitions": recovered,
            "recovered_count": len(recovered),
        }
        if self._ledger is not None:
            report["ledger_verification"] = self._ledger.verify_integrity().to_dict()
        return report

    def _reconcile_missing_transitions(self) -> list[dict[str, Any]]:
        """Append recovered EDITION_TRANSITION entries for committed editions lacking audit."""
        if self._ledger is None:
            return []
        editions = self._store.list_editions()  # newest first
        existing_pairs: set[tuple[str, int]] = set()
        for entry in self._ledger.recent_entries(limit=100000, kind=LedgerEntryKind.EDITION_TRANSITION):
            payload = entry.get("payload", {})
            if payload.get("edition_id") and payload.get("version_num") is not None:
                existing_pairs.add((str(payload["edition_id"]), int(payload["version_num"])))

        recovered: list[dict[str, Any]] = []
        for record in reversed(editions):  # commit order
            # Version 1 is the bootstrap seed, which by design has no switch audit event.
            if record.version_num <= 1:
                continue
            if (record.edition_id, record.version_num) in existing_pairs:
                continue
            idem_key = f"RECONCILE:DEPLOY:v{record.version_num}:{record.edition_id}"
            event = EditionTransitionEvent(
                action="DEPLOY",
                edition_id=record.edition_id,
                version_num=record.version_num,
                config_hash=record.config_hash,
                invalidated_caches={},
                actor="audit_recovery",
                intent_key=idem_key,
                recovered=True,
                recovery_reason="edition_switch_committed_but_audit_write_interrupted",
            )
            appended = self._ledger.record_edition_transition(event, idempotency_key=idem_key)
            recovered.append(
                {
                    "seq_id": appended["seq_id"],
                    "edition_id": record.edition_id,
                    "version_num": record.version_num,
                    "entry_hash": appended["entry_hash"],
                    "idempotency_key": idem_key,
                }
            )
        return recovered

    def _propagate(
        self,
        record: LexiconEditionRecord,
        *,
        action: str,
        actor: str = "system",
    ) -> dict[str, int]:
        """Propagate (edition_id, config_hash) to syngraph, lot_gate, and timbre_scorer."""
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

        return invalidated
