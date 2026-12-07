"""Command-line interface for musical_reed_query."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Sequence

from musical_reed_query.core import ReedDomainError
from musical_reed_query.pipeline import ReedQueryPipeline
from musical_reed_query.server import run_http_server


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="musical-reed-query",
        description="Multilingual woodwind reed strength query rewrite and timbre lexicon CLI",
    )
    parser.add_argument("--state-dir", default=None, help="Writable state directory for SQLite WAL stores")
    sub = parser.add_subparsers(dest="command", required=True)

    p_demo = sub.add_parser("demo", help="Run realistic multilingual query batch from sample_data")
    p_demo.add_argument("--queries", default=None, help="Optional path to queries JSON file")
    p_demo.add_argument("--export-ledger", default=None, help="Optional JSON path to export audit manifest")

    sub.add_parser("degraded", help="Run deterministic degraded-input and edge-case diagnostic suite")

    p_q = sub.add_parser("query", help="Rewrite and score a single multilingual reed query")
    p_q.add_argument("text", help="Raw query string")
    p_q.add_argument("--tip-mm", type=float, default=None, help="Mouthpiece tip opening in mm")
    p_q.add_argument("--facing", default=None, help="Mouthpiece facing length (short/medium/medium_long/long)")
    p_q.add_argument("--timbre", default=None, help="Target timbre archetype")
    p_q.add_argument("--lot", default="", help="Requested cane lot code")
    p_q.add_argument("--at", default=None, help="UTC ISO-8601 timestamp for lot gate evaluation")

    p_dep = sub.add_parser("deploy", help="Deploy a new dictionary edition with optimistic locking")
    p_dep.add_argument("--edition-id", required=True, help="New edition identifier")
    p_dep.add_argument("--expected-version", type=int, required=True, help="Expected current version")
    p_dep.add_argument("--temperature", type=float, default=None, help="Updated calibration temperature")
    p_dep.add_argument("--notes", default="cli_deploy", help="Deployment notes")

    p_rb = sub.add_parser("rollback", help="Roll back to a prior dictionary edition")
    p_rb.add_argument("--expected-version", type=int, required=True, help="Expected current version")
    p_rb.add_argument("--target-version", type=int, default=None, help="Target version number")

    p_batch = sub.add_parser("batch", help="Run a version-pinned batch inspection and emit receipts")
    p_batch.add_argument("--queries", default=None, help="Optional path to queries JSON file")
    p_batch.add_argument("--batch-id", default=None, help="Explicit batch identifier")
    p_batch.add_argument("--export-receipt", default=None, help="Optional JSON path for the batch receipt")

    p_cal = sub.add_parser("calibrate", help="Submit an online fine-tune; the system adjudicates independent activation")
    p_cal.add_argument("--temperature", type=float, default=None, help="Fitted calibration temperature")
    p_cal.add_argument("--logits-file", default=None, help="JSON file with {logits_batch, labels} for fitting")
    p_cal.add_argument("--samples", type=int, default=None, help="Validation sample count")
    p_cal.add_argument("--notes", default="cli_online_finetune", help="Calibration notes")
    p_cal.add_argument("--calibration-id", default=None, help="Optional explicit calibration version id")

    sub.add_parser("recover-audit", help="Recover interrupted audit writes and reconcile edition transitions")

    p_replay = sub.add_parser("replay", help="Re-check an old inquiry against a historical dictionary edition")
    p_replay.add_argument("--query-id", default=None, help="Historical query id from the ledger")
    p_replay.add_argument("--edition-id", default=None, help="Historical dictionary edition id")
    p_replay.add_argument("--version-num", type=int, default=None, help="Historical dictionary version number")
    p_replay.add_argument("--lot", default=None, help="Lot code to re-evaluate")
    p_replay.add_argument("--sku", default="", help="SKU id for the lot rule")
    p_replay.add_argument("--at", default=None, help="UTC ISO-8601 evaluation timestamp")

    p_srv = sub.add_parser("serve", help="Start the ThreadingHTTPServer API")
    p_srv.add_argument("--host", default="127.0.0.1")
    p_srv.add_argument("--port", type=int, default=8000)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "serve":
        run_http_server(host=args.host, port=args.port, state_dir=args.state_dir)
        return 0

    try:
        pipe = ReedQueryPipeline(state_dir=args.state_dir)
        if args.command == "demo":
            out = pipe.run_batch_demo(queries_path=args.queries)
            if args.export_ledger:
                exported = pipe.ledger.export_manifest(Path(args.export_ledger))
                out["exported_manifest"] = str(exported)
        elif args.command == "degraded":
            out = pipe.run_degraded_demo()
        elif args.command == "query":
            out = pipe.run_query(
                args.text,
                mouthpiece_tip_mm=args.tip_mm,
                mouthpiece_facing=args.facing,
                target_timbre=args.timbre,
                requested_lot=args.lot,
                evaluated_at=args.at,
            )
        elif args.command == "deploy":
            override = None
            if args.temperature is not None:
                override = {"policy": {**pipe.policy_cfg, "temperature": args.temperature}}
            out = pipe.deploy_edition(
                edition_id=args.edition_id,
                expected_version=args.expected_version,
                payload_override=override,
                notes=args.notes,
            ).to_dict()
        elif args.command == "rollback":
            out = pipe.rollback_edition(
                expected_version=args.expected_version,
                target_version=args.target_version,
            ).to_dict()
        elif args.command == "batch":
            out = pipe.run_batch_inspection(
                queries_path=args.queries,
                batch_id=args.batch_id,
                export_path=args.export_receipt,
            )
        elif args.command == "calibrate":
            logits_batch = None
            labels = None
            if args.logits_file:
                with open(args.logits_file, "r", encoding="utf-8") as handle:
                    fit_data = json.load(handle)
                logits_batch = fit_data.get("logits_batch")
                labels = fit_data.get("labels")
            out = pipe.submit_online_calibration(
                temperature=args.temperature,
                logits_batch=logits_batch,
                labels=labels,
                sample_count=args.samples,
                notes=args.notes,
                calibration_id=args.calibration_id,
            )
        elif args.command == "recover-audit":
            out = pipe.recover_audit_writes()
        elif args.command == "replay":
            out = pipe.replay_historical_query(
                query_id=args.query_id,
                edition_id=args.edition_id,
                version_num=args.version_num,
                lot_code=args.lot,
                sku_id=args.sku,
                evaluated_at=args.at,
            )
        else:
            parser.print_help()
            return 2
    except ReedDomainError as exc:
        print(json.dumps(exc.to_dict(), indent=2, ensure_ascii=False), file=sys.stderr)
        return 1

    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
