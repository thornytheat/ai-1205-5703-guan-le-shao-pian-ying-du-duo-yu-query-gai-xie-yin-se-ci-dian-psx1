"""End-to-end orchestration pipeline connecting all seven reed query subpackages.

Beyond the original seven-module chain this layer owns the two version axes required by the
batch inspection receipt contract:

* dictionary edition pinning (``edition_id`` / ``version_num`` / ``config_hash``);
* calibration version governance (bundled vs adjudicated online fine-tune).

It also provides crash-recoverable audit reconciliation and point-in-time historical replay.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from musical_reed_query.calibration_governance import (
    CalibrationGovernanceService,
    AdjudicationMode,
)
from musical_reed_query.cane_cut_normalizer import CaneCutNormalizerService
from musical_reed_query.core import (
    ReedDomainError,
    load_json_asset,
    project_root_dir,
    resolve_state_dir,
)
from musical_reed_query.discontinued_lot_gate import DiscontinuedLotGateService
from musical_reed_query.mouthpiece_syngraph import (
    CatalogSkuNode,
    MouthpieceSyngraphService,
    RewriteEdge,
)
from musical_reed_query.query_chain import QueryRuntime, execute_query_chain
from musical_reed_query.receipts import (
    BATCH_RECEIPT_SCHEMA,
    VersionBasis,
    new_batch_id,
    new_receipt_id,
    utc_now_iso,
)
from musical_reed_query.reed_dict_publisher import (
    EditionDeployOutcome,
    ReedDictPublisherService,
)
from musical_reed_query.reed_dict_publisher.service import _extract_lot_rules
from musical_reed_query.reed_rewrite_ledger import (
    LedgerEntryKind,
    ReedRewriteLedgerService,
)
from musical_reed_query.reed_strength_lexer import ReedStrengthLexerService
from musical_reed_query.timbre_logit_scorer import TimbreLogitScorerService
from musical_reed_query.timbre_logit_scorer.acoustic_calibrator import (
    decimal_logsumexp_oracle,
    fit_temperature_scaling,
    stabilized_logsumexp,
)
from musical_reed_query.versioned_runtime import build_runtime_from_edition


class ReedQueryPipeline:
    """Coordinates lexical analysis, cane normalization, graph rewrite, lot gating, timbre scoring, WAL audit, version pinning, and recovery."""

    def __init__(
        self,
        *,
        state_dir: str | Path | None = None,
        config_path: str | Path | None = None,
        catalog_path: str | Path | None = None,
        lots_path: str | Path | None = None,
        auto_recover_audit: bool = True,
    ) -> None:
        root = project_root_dir()
        self.root = root
        self.state_dir = resolve_state_dir(state_dir)
        self.policy_cfg = load_json_asset(config_path or (root / "configs" / "reed_policy.json"))
        self.catalog_data = load_json_asset(catalog_path or (root / "sample_data" / "reed_catalog_v2.json"))
        self.lots_data = load_json_asset(lots_path or (root / "sample_data" / "discontinued_lots.json"))

        self._sku_index: dict[str, dict[str, Any]] = {
            str(item["sku_id"]): item for item in self.catalog_data.get("catalog_skus", ())
        }

        nodes = [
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
            for item in self.catalog_data.get("catalog_skus", ())
        ]
        edges = [
            RewriteEdge(
                src=str(e["src"]),
                dst=str(e["dst"]),
                weight=float(e["weight"]),
                reason=str(e.get("reason", "cross_brand_step")),
            )
            for e in self.catalog_data.get("rewrite_edges", ())
        ]

        allowed_cuts = {
            k: tuple(v)
            for k, v in self.policy_cfg.get("default_cut_compatibility", {}).items()
        } or None

        self.lexer = ReedStrengthLexerService()
        self.normalizer = CaneCutNormalizerService()
        self.syngraph = MouthpieceSyngraphService(
            nodes,
            edges,
            edition_id=str(self.policy_cfg.get("edition_id", "reed-lexicon-2026.01")),
            beam_width=int(self.policy_cfg.get("beam_width", 4)),
            max_hops=int(self.policy_cfg.get("max_rewrite_hops", 3)),
            length_alpha=float(self.policy_cfg.get("length_penalty_alpha", 0.65)),
            ngram_size=int(self.policy_cfg.get("no_repeat_ngram_size", 2)),
            max_step_delta=float(self.policy_cfg.get("max_stiffness_step", 0.45)),
            max_total_drift=float(self.policy_cfg.get("max_total_stiffness_drift", 0.38)),
            allowed_cuts=allowed_cuts,
        )
        self.lot_gate = DiscontinuedLotGateService.from_raw_records(
            list(self.lots_data.get("lots", ())),
            edition_id=str(self.policy_cfg.get("edition_id", "reed-lexicon-2026.01")),
        )
        self.timbre_scorer = TimbreLogitScorerService(
            edition_id=str(self.policy_cfg.get("edition_id", "reed-lexicon-2026.01")),
            temperature=float(self.policy_cfg.get("temperature", 1.35)),
            ood_energy_threshold=float(self.policy_cfg.get("ood_energy_threshold", -1.45)),
            ood_distance_threshold=float(self.policy_cfg.get("ood_distance_threshold", 3.2)),
        )
        self.ledger = ReedRewriteLedgerService(self.state_dir / "reed_ledger.sqlite")
        self.publisher = ReedDictPublisherService(
            self.state_dir / "reed_editions.sqlite",
            syngraph=self.syngraph,
            lot_gate=self.lot_gate,
            timbre_scorer=self.timbre_scorer,
            ledger=self.ledger,
        )

        initial_payload = {
            "policy": self.policy_cfg,
            "catalog_skus": self.catalog_data.get("catalog_skus", ()),
            "rewrite_edges": self.catalog_data.get("rewrite_edges", ()),
            "lots": self.lots_data.get("lots", ()),
        }
        self.publisher.seed_initial(
            edition_id=str(self.policy_cfg.get("edition_id", "reed-lexicon-2026.01")),
            payload=initial_payload,
            notes="bootstrap_initial_lexicon",
        )

        # Persistent calibration version registry (online fine-tunes survive restarts).
        self.governance = CalibrationGovernanceService(
            self.state_dir / "reed_calibration.sqlite",
            config=self.policy_cfg.get("calibration_governance"),
        )

        # Recover any edition switch whose audit write was interrupted before serving.
        self.startup_recovery: dict[str, Any] | None = None
        if auto_recover_audit:
            try:
                self.startup_recovery = self.recover_audit_writes()
            except Exception as exc:  # noqa: BLE001 - startup must stay usable for read-only paths
                self.startup_recovery = {"error": f"{type(exc).__name__}: {exc}"}

        # Reload the effective calibration basis (online if still compatible, else bundled).
        active_ed = self.publisher.active_edition()
        restored_cal = self.governance.restore_on_startup(active_ed)
        self.timbre_scorer.apply_calibration(
            calibration_id=restored_cal.calibration_id,
            calibration_hash=restored_cal.calibration_hash,
            calibration_source=restored_cal.source.value
            if hasattr(restored_cal.source, "value")
            else str(restored_cal.source),
            temperature=restored_cal.temperature,
            ood_energy_threshold=restored_cal.ood_energy_threshold,
            ood_distance_threshold=restored_cal.ood_distance_threshold,
        )

    # ------------------------------------------------------------------ version basis

    def _live_runtime(self) -> QueryRuntime:
        return QueryRuntime(
            lexer=self.lexer,
            normalizer=self.normalizer,
            syngraph=self.syngraph,
            lot_gate=self.lot_gate,
            timbre_scorer=self.timbre_scorer,
            sku_index=self._sku_index,
        )

    def current_basis(
        self,
        *,
        edition: Any | None = None,
        batch_id: str | None = None,
        pin_scope: str = "SINGLE_QUERY",
    ) -> VersionBasis:
        """Resolve the exact dictionary + calibration version basis currently in force."""
        ed = edition or self.publisher.active_edition()
        cal = self.governance.effective_for(ed)
        return VersionBasis.from_records(ed, cal, batch_id=batch_id, pin_scope=pin_scope)

    def calibration_status(self) -> dict[str, Any]:
        """Return the active version basis, governance gates, and all persisted calibrations."""
        ed = self.publisher.active_edition()
        basis = self.current_basis(edition=ed)
        return {
            "active_basis": basis.to_dict(),
            "governance_config": self.governance.config.to_dict(),
            "versions": [c.to_dict() for c in self.governance.list_versions()],
            "scorer": self.timbre_scorer.cache_stats(),
            "startup_recovery": self.startup_recovery,
        }

    # ------------------------------------------------------------------ query entry

    def run_query(
        self,
        raw_text: str,
        *,
        query_id: str = "Q-ADHOC",
        mouthpiece_tip_mm: float | None = None,
        mouthpiece_facing: str | None = None,
        target_timbre: str | None = None,
        requested_lot: str = "",
        evaluated_at: str | datetime | None = None,
        record_ledger: bool = True,
        batch_id: str | None = None,
        receipt_id: str | None = None,
    ) -> dict[str, Any]:
        """Execute the full multilingual reed query rewrite, lot gate, and timbre calibration chain."""
        basis = self.current_basis(batch_id=batch_id, pin_scope="SINGLE_QUERY" if batch_id is None else "BATCH")
        return execute_query_chain(
            raw_text,
            query_id=query_id,
            runtime=self._live_runtime(),
            basis=basis,
            ledger=self.ledger,
            record_ledger=record_ledger,
            mouthpiece_tip_mm=mouthpiece_tip_mm,
            mouthpiece_facing=mouthpiece_facing,
            target_timbre=target_timbre,
            requested_lot=requested_lot,
            evaluated_at=evaluated_at,
            batch_id=batch_id,
            receipt_id=receipt_id or new_receipt_id("RCP"),
        )

    # ------------------------------------------------------------------ editions

    def deploy_edition(
        self,
        *,
        edition_id: str,
        expected_version: int,
        payload_override: dict[str, Any] | None = None,
        notes: str = "",
        actor: str = "lexicon_admin",
    ) -> EditionDeployOutcome:
        """Publish a new dictionary edition with optimistic locking and downstream cache invalidation."""
        base_payload = dict(self.publisher.active_edition().payload)
        if payload_override:
            base_payload.update(payload_override)
        outcome = self.publisher.deploy_edition(
            edition_id=edition_id,
            payload=base_payload,
            expected_version=expected_version,
            notes=notes,
            actor=actor,
        )
        self._sync_calibration_to_edition(outcome.edition)
        return outcome

    def rollback_edition(
        self,
        *,
        expected_version: int,
        target_version: int | None = None,
        actor: str = "lexicon_admin",
    ) -> EditionDeployOutcome:
        """Roll back to a prior edition and invalidate downstream caches."""
        outcome = self.publisher.rollback_edition(
            expected_version=expected_version,
            target_version=target_version,
            actor=actor,
        )
        self._sync_calibration_to_edition(outcome.edition)
        return outcome

    def _sync_calibration_to_edition(self, edition: Any) -> None:
        """A dictionary switch resets the calibration axis to that edition's bundled calibration."""
        cal = self.governance.reset_to_bundled(edition)
        self.timbre_scorer.apply_calibration(
            calibration_id=cal.calibration_id,
            calibration_hash=cal.calibration_hash,
            calibration_source=cal.source.value if hasattr(cal.source, "value") else str(cal.source),
            temperature=cal.temperature,
            ood_energy_threshold=cal.ood_energy_threshold,
            ood_distance_threshold=cal.ood_distance_threshold,
        )

    # ------------------------------------------------------------------ online calibration

    def submit_online_calibration(
        self,
        *,
        temperature: float | None = None,
        logits_batch: list[list[float]] | tuple[Any, ...] | None = None,
        labels: list[int] | tuple[int, ...] | None = None,
        sample_count: int | None = None,
        raw_ece: float | None = None,
        calibrated_ece: float | None = None,
        raw_nll: float | None = None,
        calibrated_nll: float | None = None,
        evidence: dict[str, Any] | None = None,
        notes: str = "online_finetune",
        actor: str = "online_tuner",
        calibration_id: str | None = None,
    ) -> dict[str, Any]:
        """Submit an online fine-tune; the governance system adjudicates independent activation.

        When validation logits/labels are supplied, temperature scaling is fitted first and the
        ECE/NLL evidence is attached to the proposal. A returned ``mode`` of
        ``INDEPENDENT_ACTIVATION`` means the calibration is now the effective calibration axis
        without a dictionary release; ``BUNDLED_RELEASE`` means it is staged for the next
        dictionary edition; ``REJECTED`` means the proposal is unsafe/incompatible.
        """
        active_ed = self.publisher.active_edition()
        metrics: dict[str, float] = {}
        fitted_temperature = temperature
        if logits_batch is not None and labels is not None:
            summary = fit_temperature_scaling(logits_batch, labels)
            fitted_temperature = summary.fitted_temperature
            metrics = {
                "raw_ece": summary.raw_ece,
                "calibrated_ece": summary.calibrated_ece,
                "raw_nll": summary.raw_nll,
                "calibrated_nll": summary.calibrated_nll,
            }
            if sample_count is None:
                sample_count = len(labels)
        if fitted_temperature is None:
            raise ReedDomainError(
                "ERR_CALIBRATION_PARAMETERS_REQUIRED",
                "submit_online_calibration requires temperature or validation logits/labels",
                http_status=400,
            )

        adjudication = self.governance.submit_finetune(
            active_edition=active_ed,
            temperature=fitted_temperature,
            sample_count=int(sample_count or 0),
            raw_ece=raw_ece if raw_ece is not None else metrics.get("raw_ece"),
            calibrated_ece=calibrated_ece if calibrated_ece is not None else metrics.get("calibrated_ece"),
            raw_nll=raw_nll if raw_nll is not None else metrics.get("raw_nll"),
            calibrated_nll=calibrated_nll
            if calibrated_nll is not None
            else metrics.get("calibrated_nll"),
            evidence=evidence or metrics or {},
            notes=notes,
            calibration_id=calibration_id,
            actor=actor,
        )
        cal_record = adjudication.calibration
        idem_key = f"CAL-DEC-{cal_record.calibration_id if cal_record else 'unknown'}"
        self.ledger.append_audit(
            kind=LedgerEntryKind.CALIBRATION_ADJUDICATION,
            edition_id=active_ed.edition_id,
            config_hash=active_ed.config_hash,
            payload=adjudication.to_dict(),
            idempotency_key=idem_key,
        )

        if adjudication.mode == AdjudicationMode.INDEPENDENT_ACTIVATION and cal_record is not None:
            self.timbre_scorer.apply_calibration(
                calibration_id=cal_record.calibration_id,
                calibration_hash=cal_record.calibration_hash,
                calibration_source=cal_record.source.value
                if hasattr(cal_record.source, "value")
                else str(cal_record.source),
                temperature=cal_record.temperature,
                ood_energy_threshold=cal_record.ood_energy_threshold,
                ood_distance_threshold=cal_record.ood_distance_threshold,
            )
            self.ledger.append_audit(
                kind=LedgerEntryKind.CALIBRATION_ACTIVATION,
                edition_id=active_ed.edition_id,
                config_hash=active_ed.config_hash,
                payload={
                    "calibration_id": cal_record.calibration_id,
                    "calibration_hash": cal_record.calibration_hash,
                    "calibration_source": str(cal_record.source),
                    "mode": adjudication.mode.value,
                    "reasons": list(adjudication.reasons),
                    "gate_results": dict(adjudication.gate_results),
                },
                idempotency_key=f"CAL-ACT-{cal_record.calibration_id}",
            )

        return {
            "adjudication": adjudication.to_dict(),
            "active_basis": self.current_basis(edition=active_ed).to_dict(),
            "scorer": self.timbre_scorer.cache_stats(),
        }

    # ------------------------------------------------------------------ audit recovery

    def recover_audit_writes(self) -> dict[str, Any]:
        """Redeliver interrupted audit intents and reconcile missing edition transition events."""
        return self.publisher.recover_audit_writes()

    def recover_audit(self) -> dict[str, Any]:
        """Alias for :meth:`recover_audit_writes`."""
        return self.recover_audit_writes()

    # ------------------------------------------------------------------ batch inspection

    def run_batch_inspection(
        self,
        queries: list[dict[str, Any]] | None = None,
        *,
        queries_path: str | Path | None = None,
        batch_id: str | None = None,
        progress_hook: Callable[[int, dict[str, Any], dict[str, Any]], None] | None = None,
        export_path: str | Path | None = None,
        record_receipt_ledger: bool = True,
    ) -> dict[str, Any]:
        """Run a batch under one pinned dictionary + calibration basis.

        The basis is captured once before the first query and an isolated runtime is built from
        that frozen edition snapshot. A concurrent deploy/rollback during the batch changes the
        live services but cannot alter any result in this batch; every receipt carries the same
        pinned versions and the consistency block proves no version mixing occurred.
        """
        if queries is None:
            if queries_path is not None:
                q_data = load_json_asset(queries_path)
                queries = list(q_data.get("queries", ()))
            else:
                q_data = load_json_asset(self.root / "sample_data" / "multilingual_queries.json")
                queries = list(q_data.get("queries", ()))
        elif isinstance(queries, dict):
            queries = list(queries.get("queries", ()))
        queries = list(queries)

        batch_id = batch_id or new_batch_id()
        issued_at = utc_now_iso()
        pinned_edition = self.publisher.active_edition()
        basis = self.current_basis(edition=pinned_edition, batch_id=batch_id, pin_scope="BATCH_PINNED")
        pinned_runtime = build_runtime_from_edition(
            pinned_edition,
            basis,
            default_policy=self.policy_cfg,
        )

        results: list[dict[str, Any]] = []
        items: list[dict[str, Any]] = []
        for index, raw_item in enumerate(queries):
            item = {"raw_text": str(raw_item)} if isinstance(raw_item, str) else (raw_item or {})
            query_id = str(item.get("query_id") or f"BATCH-Q-{index + 1:03d}")
            raw_text = str(item.get("raw_text") or item.get("query") or "")
            receipt_id = f"RCP-{batch_id.split('-')[-1]}-{index + 1:03d}"
            result = execute_query_chain(
                raw_text,
                query_id=query_id,
                runtime=pinned_runtime,
                basis=basis,
                ledger=self.ledger,
                record_ledger=True,
                mouthpiece_tip_mm=item.get("mouthpiece_tip_mm"),
                mouthpiece_facing=item.get("mouthpiece_facing"),
                target_timbre=item.get("target_timbre"),
                requested_lot=str(item.get("requested_lot", "")),
                evaluated_at=item.get("evaluated_at"),
                batch_id=batch_id,
                receipt_id=receipt_id,
            )
            results.append(result)
            items.append(
                {
                    "query_id": query_id,
                    "receipt_id": receipt_id,
                    "dictionary_edition_id": result["version_basis"]["dictionary_edition_id"],
                    "dictionary_version_num": result["version_basis"]["dictionary_version_num"],
                    "config_hash": result["version_basis"]["dictionary_config_hash"],
                    "calibration_id": result["version_basis"]["calibration_id"],
                    "calibration_hash": result["version_basis"]["calibration_hash"],
                    "calibration_source": result["version_basis"]["calibration_source"],
                    "lot_blocked": result["lot_gate_decision"]["blocked"],
                    "block_disposition": result["lot_gate_decision"]["disposition"],
                    "top_target_sku": result.get("receipt", {}).get("top_target_sku"),
                    "ledger_seq_id": result["ledger_seq_id"],
                }
            )
            if progress_hook is not None:
                progress_hook(index, item, result)

        basis_keys = {
            (
                r["version_basis"]["dictionary_edition_id"],
                r["version_basis"]["dictionary_version_num"],
                r["version_basis"]["dictionary_config_hash"],
                r["version_basis"]["calibration_id"],
                r["version_basis"]["calibration_hash"],
            )
            for r in results
        }
        consistency = {
            "all_results_same_dictionary_edition": len({k[0] for k in basis_keys}) == 1,
            "all_results_same_dictionary_version": len({k[1] for k in basis_keys}) == 1,
            "all_results_same_config_hash": len({k[2] for k in basis_keys}) == 1,
            "all_results_same_calibration_version": len({k[3] for k in basis_keys}) == 1,
            "all_results_same_calibration_hash": len({k[4] for k in basis_keys}) == 1,
            "pinned_basis_matches_every_result": all(
                r["version_basis"]["dictionary_version_num"] == basis.dictionary_version_num
                and r["version_basis"]["calibration_id"] == basis.calibration_id
                for r in results
            ),
            "distinct_basis_count": len(basis_keys),
            "mixed_versions_detected": len(basis_keys) > 1,
        }

        batch_receipt: dict[str, Any] = {
            "schema": BATCH_RECEIPT_SCHEMA,
            "batch_id": batch_id,
            "receipt_id": f"BRC-{batch_id.split('-')[-1]}",
            "issued_at_utc": issued_at,
            "pin_scope": "BATCH_PINNED",
            "pinned": True,
            "basis": basis.to_dict(),
            "query_count": len(queries),
            "blocked_count": sum(1 for r in results if r["lot_gate_decision"]["blocked"]),
            "ood_rejected_count": sum(1 for r in results if r["timbre_scoring"]["is_ood"]),
            "consistency": consistency,
            "items": items,
        }

        if record_receipt_ledger:
            self.ledger.append_audit(
                kind=LedgerEntryKind.BATCH_RECEIPT,
                edition_id=basis.dictionary_edition_id,
                config_hash=basis.dictionary_config_hash,
                payload=batch_receipt,
                idempotency_key=f"BATCH-RECEIPT-{batch_id}",
            )

        verification = self.ledger.verify_integrity().to_dict()
        report = {
            **batch_receipt,
            "results": results,
            "ledger_verification": verification,
        }

        if export_path is not None:
            from musical_reed_query.core import atomic_write_json

            written = atomic_write_json(Path(export_path), report)
            report["exported_receipt_path"] = str(written)
        return report

    def run_batch(
        self,
        queries: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Alias for :meth:`run_batch_inspection`."""
        return self.run_batch_inspection(queries, **kwargs)

    # ------------------------------------------------------------------ historical replay

    def replay_historical_query(
        self,
        *,
        query_id: str | None = None,
        edition_id: str | None = None,
        version_num: int | None = None,
        lot_code: str | None = None,
        sku_id: str = "",
        evaluated_at: str | datetime | None = None,
    ) -> dict[str, Any]:
        """Re-check an old inquiry against the exact historical dictionary edition.

        The lot rules embedded in the stored edition payload are reconstructed into an
        isolated gate, so the historical half-open window verdict (the batch blocking
        conclusion at that time) is reproduced even after newer editions changed the rules.
        """
        original_entry: dict[str, Any] | None = None
        original_payload: dict[str, Any] = {}
        record: Any = None

        if edition_id is not None:
            record = self.publisher.get_edition(edition_id=edition_id)
        elif version_num is not None:
            record = self.publisher.get_edition(version_num=version_num)
        elif query_id is not None:
            original_entry = self.ledger.find_query_record(query_id)
            if original_entry is None:
                raise ReedDomainError(
                    "ERR_QUERY_RECORD_NOT_FOUND",
                    f"No ledger query record found for query_id={query_id}",
                    http_status=404,
                    details={"query_id": query_id},
                )
            original_payload = dict(original_entry.get("payload", {}))
            record = self.publisher.get_edition(edition_id=str(original_entry["edition_id"]))
        else:
            raise ReedDomainError(
                "ERR_MISSING_FIELDS",
                "replay requires query_id, edition_id, or version_num",
                http_status=400,
            )

        if record is None:
            raise ReedDomainError(
                "ERR_HISTORICAL_EDITION_NOT_FOUND",
                "The dictionary edition referenced by the historical inquiry is not stored",
                http_status=404,
                details={"edition_id": edition_id, "version_num": version_num, "query_id": query_id},
            )

        rules = _extract_lot_rules(record.payload) if isinstance(record.payload, dict) and "lots" in record.payload else ()
        historical_gate = DiscontinuedLotGateService(
            rules,
            edition_id=record.edition_id,
            config_hash=record.config_hash,
        )

        resolved_lot = lot_code or original_payload.get("blocked_lot_code") or ""
        resolved_sku = sku_id or original_payload.get("lot_sku_id") or ""
        resolved_at = evaluated_at or original_payload.get("evaluated_at_utc")
        decision = historical_gate.evaluate_lot(
            lot_code=str(resolved_lot or ""),
            sku_id=str(resolved_sku or ""),
            evaluated_at=resolved_at,
        )

        original_blocked = original_payload.get("lot_blocked")
        original_disposition = original_payload.get("lot_disposition")
        if original_entry is not None and original_blocked is None:
            original_blocked = original_entry.get("lot_blocked") if "lot_blocked" in original_entry else None
        conclusion_reproduced = True
        if original_blocked is not None:
            conclusion_reproduced = bool(decision.blocked) == bool(original_blocked)
        disposition_matches = (
            original_disposition is None or decision.disposition.value == original_disposition
        )

        historical_cal = self.governance.bundled_for(record)
        return {
            "query_id": query_id,
            "historical_edition": record.to_dict(include_payload=False),
            "historical_calibration": historical_cal.basis_dict(),
            "replay_basis": VersionBasis.from_records(record, historical_cal, pin_scope="HISTORICAL_REPLAY").to_dict(),
            "lot_code": decision.lot_code,
            "sku_id": decision.sku_id,
            "evaluated_at_utc": decision.evaluated_at_utc,
            "replayed_lot_decision": decision.to_dict(),
            "original_lot_blocked": original_blocked,
            "original_disposition": original_disposition,
            "block_conclusion_reproduced": conclusion_reproduced,
            "disposition_matches": disposition_matches,
            "conclusion": (
                "HISTORICAL_BLOCK_CONCLUSION_REPRODUCED"
                if conclusion_reproduced and disposition_matches
                else "HISTORICAL_CONCLUSION_MISMATCH"
            ),
            "ledger_seq_id": original_entry["seq_id"] if original_entry is not None else None,
        }

    def replay_lot_decision(self, **kwargs: Any) -> dict[str, Any]:
        """Alias for :meth:`replay_historical_query`."""
        return self.replay_historical_query(**kwargs)

    # ------------------------------------------------------------------ API aliases

    def run_batch_receipt(self, queries: list[dict[str, Any]] | None = None, **kwargs: Any) -> dict[str, Any]:
        """Alias for :meth:`run_batch_inspection` (issue a pinned batch receipt)."""
        return self.run_batch_inspection(queries, **kwargs)

    def issue_batch_receipt(self, queries: list[dict[str, Any]] | None = None, **kwargs: Any) -> dict[str, Any]:
        """Alias for :meth:`run_batch_inspection`."""
        return self.run_batch_inspection(queries, **kwargs)

    def create_batch_receipt(self, queries: list[dict[str, Any]] | None = None, **kwargs: Any) -> dict[str, Any]:
        """Alias for :meth:`run_batch_inspection`."""
        return self.run_batch_inspection(queries, **kwargs)

    def recover_audit_log(self) -> dict[str, Any]:
        """Alias for :meth:`recover_audit_writes`."""
        return self.recover_audit_writes()

    def replay_query(self, **kwargs: Any) -> dict[str, Any]:
        """Alias for :meth:`replay_historical_query`."""
        return self.replay_historical_query(**kwargs)

    def replay_by_edition(self, **kwargs: Any) -> dict[str, Any]:
        """Alias for :meth:`replay_historical_query`."""
        return self.replay_historical_query(**kwargs)

    def online_finetune(self, **kwargs: Any) -> dict[str, Any]:
        """Alias for :meth:`submit_online_calibration`."""
        return self.submit_online_calibration(**kwargs)

    def propose_calibration(self, **kwargs: Any) -> dict[str, Any]:
        """Alias for :meth:`submit_online_calibration`."""
        return self.submit_online_calibration(**kwargs)

    def adjudicate_calibration_proposal(self, proposal: Any, *, active_edition: Any | None = None) -> dict[str, Any]:
        """Expose the system adjudication ruling for an externally constructed proposal."""
        ed = active_edition or self.publisher.active_edition()
        bundled = self.governance.bundled_for(ed)
        decision = self.governance.governor.adjudicate(proposal, active_edition=ed, bundled=bundled)
        return decision.to_dict()

    # ------------------------------------------------------------------ demos

    def run_batch_demo(self, queries_path: str | Path | None = None) -> dict[str, Any]:
        """Run all realistic multilingual queries from sample_data and verify the ledger hash chain."""
        root = project_root_dir()
        q_data = load_json_asset(queries_path or (root / "sample_data" / "multilingual_queries.json"))
        results: list[dict[str, Any]] = []
        for item in q_data.get("queries", ()):
            res = self.run_query(
                str(item["raw_text"]),
                query_id=str(item["query_id"]),
                mouthpiece_tip_mm=item.get("mouthpiece_tip_mm"),
                mouthpiece_facing=item.get("mouthpiece_facing"),
                target_timbre=item.get("target_timbre"),
                requested_lot=str(item.get("requested_lot", "")),
            )
            results.append(res)
        verification = self.ledger.verify_integrity().to_dict()
        return {
            "edition": self.publisher.active_edition().to_dict(),
            "total_queries": len(results),
            "blocked_count": sum(1 for r in results if r["lot_gate_decision"]["blocked"]),
            "ood_rejected_count": sum(1 for r in results if r["timbre_scoring"]["is_ood"]),
            "results": results,
            "ledger_verification": verification,
        }

    def run_degraded_demo(self) -> dict[str, Any]:
        """Exercise all 8 edge-case traps deterministically and return verifiable diagnostics."""
        # Combining mark + fullwidth + Unicode fraction + emoji alignment
        tricky_query = "Blatt Vandoren Sta\u0308rke ３½ B-Klarinette 🎶"
        lexed = self.lexer.analyze(tricky_query)
        span_exact = self.lexer.verify_span_alignment(lexed)

        # Cycle detection via Tarjan SCC
        cycle_diag = self.syngraph.validate_graph(
            [
                RewriteEdge("VAN-V12-BBC-3.0", "DAD-RES-BBC-3.0", -0.2),
                RewriteEdge("DAD-RES-BBC-3.0", "GON-FOF-BBC-3.25", -0.2),
                RewriteEdge("GON-FOF-BBC-3.25", "VAN-V12-BBC-3.0", -0.2),
            ]
        )

        # Soft-to-hard mismatch pruning
        soft_to_hard = self.syngraph.rewrite(
            brand="rico",
            cut="orange",
            instrument="bb_clarinet",
            stiffness_index=2.18,
        )

        # Half-open UTC boundary and overlap conflict audit
        overlaps = self.lot_gate.detect_overlaps()
        at_boundary = self.lot_gate.evaluate_lot(
            lot_code="LOT-VT-LEGACY",
            sku_id="VAN-TRAD-BBC-3.0",
            evaluated_at="2025-12-31T23:59:59Z",
        )

        # Extreme ±500 logits stability vs Decimal oracle
        extreme_logits = [500.0, 498.5, -500.0]
        lse_val = stabilized_logsumexp(extreme_logits)
        lse_oracle = decimal_logsumexp_oracle(extreme_logits)
        lse_err = abs(lse_val - lse_oracle)

        # Temperature calibration ECE reduction + OOD rejection
        cal_summary = fit_temperature_scaling(
            [
                [6.0, 0.2, -1.0],
                [5.5, 4.8, -1.0],
                [6.2, 5.4, -0.8],
                [5.8, 0.4, -0.5],
                [4.9, 4.3, -1.2],
                [5.2, 4.7, -0.9],
            ],
            [0, 1, 1, 0, 1, 1],
        )
        ood_res = self.run_query("Vincent Bach 3C silver trumpet mouthpiece", query_id="DEGRADED-OOD")

        #  & Optimistic lock rejection + version deploy cache invalidation
        cur_ver = self.publisher.active_edition().version_num
        stale_rejected = False
        try:
            self.deploy_edition(edition_id="stale-attempt", expected_version=max(0, cur_ver - 1))
        except Exception:
            stale_rejected = True

        deploy_out = self.deploy_edition(
            edition_id=f"reed-lexicon-degraded-v{cur_ver + 1}",
            expected_version=cur_ver,
            payload_override={"policy": {**self.policy_cfg, "temperature": 1.48}},
            notes="degraded_demo_cache_invalidation",
        )
        rollback_out = self.rollback_edition(expected_version=deploy_out.edition.version_num)

        return {
            "guard_45_span_alignment_exact": span_exact,
            "guard_45_flags": [f.value for f in lexed.flags],
            "guard_20_cycle_detected": cycle_diag.has_cycle,
            "guard_20_cycle_path": list(cycle_diag.cycle_paths[0]) if cycle_diag.cycle_paths else [],
            "guard_49_pruned_mismatches": soft_to_hard.pruned_mismatch_count,
            "guard_25_overlaps_found": len(overlaps),
            "guard_25_boundary_disposition": at_boundary.disposition.value,
            "guard_31_extreme_lse_abs_error": lse_err,
            "guard_44_raw_ece": round(cal_summary.raw_ece, 6),
            "guard_44_calibrated_ece": round(cal_summary.calibrated_ece, 6),
            "guard_44_ood_rejected": ood_res["timbre_scoring"]["is_ood"],
            "guard_26_stale_lock_rejected": stale_rejected,
            "guard_54_invalidated_on_deploy": deploy_out.invalidated_caches,
            "guard_54_rolled_back_to_edition": rollback_out.edition.edition_id,
        }
