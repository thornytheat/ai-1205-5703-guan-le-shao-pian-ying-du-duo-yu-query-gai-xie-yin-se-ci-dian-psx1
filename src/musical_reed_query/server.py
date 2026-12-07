"""Standard-library ThreadingHTTPServer JSON API for musical_reed_query."""

from __future__ import annotations

import argparse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from musical_reed_query.core import ReedDomainError
from musical_reed_query.pipeline import ReedQueryPipeline

ROUTE_INDEX: tuple[dict[str, str], ...] = (
    {"method": "GET", "path": "/healthz", "module": "core", "description": "Service liveness and active edition hash"},
    {"method": "GET", "path": "/routes", "module": "core", "description": "Machine-readable route catalog"},
    {"method": "POST", "path": "/api/v1/reeds/lex", "module": "reed_strength_lexer", "description": "Multilingual UTF-8 span tokenization"},
    {"method": "POST", "path": "/api/v1/reeds/normalize", "module": "cane_cut_normalizer", "description": "Cross-brand stiffness & tip opening calibration"},
    {"method": "POST", "path": "/api/v1/reeds/rewrite", "module": "mouthpiece_syngraph", "description": "Tarjan cycle check + constrained beam rewrite"},
    {"method": "POST", "path": "/api/v1/reeds/lot-check", "module": "discontinued_lot_gate", "description": "Half-open UTC discontinued lot block check"},
    {"method": "POST", "path": "/api/v1/reeds/score-timbre", "module": "timbre_logit_scorer", "description": "Calibrated timbre scoring and energy OOD gate"},
    {"method": "POST", "path": "/api/v1/reeds/query", "module": "pipeline", "description": "End-to-end reed query rewrite and block decision"},
    {"method": "GET", "path": "/api/v1/reeds/dict/active", "module": "reed_dict_publisher", "description": "Inspect active dictionary edition & cache stats"},
    {"method": "POST", "path": "/api/v1/reeds/dict/deploy", "module": "reed_dict_publisher", "description": "Optimistic-lock dictionary deploy & cache invalidation"},
    {"method": "POST", "path": "/api/v1/reeds/dict/rollback", "module": "reed_dict_publisher", "description": "Atomic edition rollback & cache invalidation"},
    {"method": "GET", "path": "/api/v1/reeds/ledger", "module": "reed_rewrite_ledger", "description": "Recent hash-chained ledger entries & verification"},
    {"method": "GET", "path": "/api/v1/reeds/calibration/active", "module": "calibration_governance", "description": "Active dictionary+calibration version basis and governance gates"},
    {"method": "POST", "path": "/api/v1/reeds/calibration/finetune", "module": "calibration_governance", "description": "Submit online fine-tune; system adjudicates independent activation"},
    {"method": "POST", "path": "/api/v1/reeds/batch-inspect", "module": "pipeline", "description": "Version-pinned batch inspection receipt (no mixed dictionary editions)"},
    {"method": "POST", "path": "/api/v1/reeds/audit/recover", "module": "reed_dict_publisher", "description": "Recover interrupted audit writes and reconcile missing transition events"},
    {"method": "POST", "path": "/api/v1/reeds/replay", "module": "pipeline", "description": "Re-check a historical inquiry against its pinned dictionary edition"},
)


def make_handler(pipeline: ReedQueryPipeline) -> type[BaseHTTPRequestHandler]:
    """Create an HTTP handler bound to a shared ReedQueryPipeline instance."""

    class ReedHttpHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, status_code: int, payload: Any) -> None:
            body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self) -> dict[str, Any]:
            length_raw = self.headers.get("Content-Length", "0")
            try:
                length = int(length_raw)
            except ValueError as exc:
                raise ReedDomainError("ERR_BAD_CONTENT_LENGTH", "Invalid Content-Length header", http_status=400) from exc
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ReedDomainError("ERR_INVALID_JSON", f"Malformed JSON payload: {exc}", http_status=400) from exc
            if not isinstance(parsed, dict):
                raise ReedDomainError("ERR_JSON_SCHEMA", "Request body must be a JSON object", http_status=400)
            return parsed

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            try:
                if path == "/healthz":
                    ed = pipeline.publisher.active_edition()
                    basis = pipeline.current_basis(edition=ed)
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "status": "ok",
                            "service": "musical_reed_query",
                            "active_edition": ed.edition_id,
                            "version_num": ed.version_num,
                            "config_hash": ed.config_hash,
                            "calibration_id": basis.calibration_id,
                            "calibration_source": basis.calibration_source,
                            "calibration_hash": basis.calibration_hash,
                        },
                    )
                    return
                if path == "/routes":
                    self._send_json(HTTPStatus.OK, {"routes": list(ROUTE_INDEX)})
                    return
                if path == "/api/v1/reeds/calibration/active":
                    self._send_json(HTTPStatus.OK, pipeline.calibration_status())
                    return
                if path == "/api/v1/reeds/dict/active":
                    ed = pipeline.publisher.active_edition()
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "edition": ed.to_dict(include_payload=False),
                            "caches": {
                                "mouthpiece_syngraph": pipeline.syngraph.cache_stats(),
                                "discontinued_lot_gate": pipeline.lot_gate.cache_stats(),
                                "timbre_logit_scorer": pipeline.timbre_scorer.cache_stats(),
                            },
                        },
                    )
                    return
                if path == "/api/v1/reeds/ledger":
                    qs = parse_qs(parsed.query)
                    limit = min(200, max(1, int(qs.get("limit", ["25"])[0])))
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "verification": pipeline.ledger.verify_integrity().to_dict(),
                            "entries": pipeline.ledger.recent_entries(limit=limit),
                        },
                    )
                    return
                self._send_json(HTTPStatus.NOT_FOUND, {"error_code": "ERR_NOT_FOUND", "path": path})
            except ReedDomainError as exc:
                self._send_json(exc.http_status, exc.to_dict())

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            try:
                body = self._read_json_body()
                if path == "/api/v1/reeds/lex":
                    text = str(body.get("query", ""))
                    res = pipeline.lexer.analyze(text)
                    self._send_json(HTTPStatus.OK, res.to_dict())
                    return

                if path == "/api/v1/reeds/normalize":
                    res = pipeline.normalizer.normalize(
                        brand=body.get("brand"),
                        cut=body.get("cut"),
                        instrument=body.get("instrument"),
                        strength_value=body.get("strength_value"),
                        mouthpiece_tip_mm=body.get("mouthpiece_tip_mm"),
                        mouthpiece_facing=body.get("mouthpiece_facing"),
                    )
                    self._send_json(HTTPStatus.OK, res.to_dict())
                    return

                if path == "/api/v1/reeds/rewrite":
                    res = pipeline.syngraph.rewrite(
                        brand=str(body.get("brand", "vandoren")),
                        cut=str(body.get("cut", "traditional")),
                        instrument=str(body.get("instrument", "bb_clarinet")),
                        stiffness_index=float(body.get("stiffness_index", 3.0)),
                        mouthpiece_tip_mm=body.get("mouthpiece_tip_mm"),
                    )
                    self._send_json(HTTPStatus.OK, res.to_dict())
                    return

                if path == "/api/v1/reeds/lot-check":
                    res = pipeline.lot_gate.evaluate_lot(
                        lot_code=str(body.get("lot_code", "")),
                        sku_id=str(body.get("sku_id", "")),
                        evaluated_at=body.get("evaluated_at"),
                    )
                    self._send_json(HTTPStatus.OK, res.to_dict())
                    return

                if path == "/api/v1/reeds/score-timbre":
                    candidates = body.get("candidates")
                    if candidates is None:
                        candidates = list(pipeline.catalog_data.get("catalog_skus", ()))[:6]
                    res = pipeline.timbre_scorer.score_candidates(
                        target_timbre=str(body.get("target_timbre", "balanced_orchestral")),
                        target_stiffness=float(body.get("target_stiffness", 3.0)),
                        candidates=candidates,
                        lexical_coverage=float(body.get("lexical_coverage", 1.0)),
                    )
                    self._send_json(HTTPStatus.OK, res.to_dict())
                    return

                if path == "/api/v1/reeds/query":
                    res = pipeline.run_query(
                        str(body.get("query", "")),
                        query_id=str(body.get("query_id", "HTTP-Q")),
                        mouthpiece_tip_mm=body.get("mouthpiece_tip_mm"),
                        mouthpiece_facing=body.get("mouthpiece_facing"),
                        target_timbre=body.get("target_timbre"),
                        requested_lot=str(body.get("requested_lot", "")),
                        evaluated_at=body.get("evaluated_at"),
                    )
                    self._send_json(HTTPStatus.OK, res)
                    return

                if path == "/api/v1/reeds/dict/deploy":
                    if "edition_id" not in body or "expected_version" not in body:
                        raise ReedDomainError(
                            "ERR_MISSING_FIELDS",
                            "deploy requires edition_id and expected_version",
                            http_status=400,
                        )
                    outcome = pipeline.deploy_edition(
                        edition_id=str(body["edition_id"]),
                        expected_version=int(body["expected_version"]),
                        payload_override=body.get("payload_override"),
                        notes=str(body.get("notes", "api_deploy")),
                    )
                    self._send_json(HTTPStatus.OK, outcome.to_dict())
                    return

                if path == "/api/v1/reeds/dict/rollback":
                    if "expected_version" not in body:
                        raise ReedDomainError(
                            "ERR_MISSING_FIELDS",
                            "rollback requires expected_version",
                            http_status=400,
                        )
                    outcome = pipeline.rollback_edition(
                        expected_version=int(body["expected_version"]),
                        target_version=body.get("target_version"),
                    )
                    self._send_json(HTTPStatus.OK, outcome.to_dict())
                    return

                if path == "/api/v1/reeds/calibration/finetune":
                    result = pipeline.submit_online_calibration(
                        temperature=body.get("temperature"),
                        logits_batch=body.get("logits_batch"),
                        labels=body.get("labels"),
                        sample_count=body.get("sample_count"),
                        raw_ece=body.get("raw_ece"),
                        calibrated_ece=body.get("calibrated_ece"),
                        raw_nll=body.get("raw_nll"),
                        calibrated_nll=body.get("calibrated_nll"),
                        evidence=body.get("evidence"),
                        notes=str(body.get("notes", "api_online_finetune")),
                        actor=str(body.get("actor", "online_tuner")),
                        calibration_id=body.get("calibration_id"),
                    )
                    self._send_json(HTTPStatus.OK, result)
                    return

                if path == "/api/v1/reeds/batch-inspect":
                    queries = body.get("queries")
                    result = pipeline.run_batch_inspection(
                        queries=queries if isinstance(queries, list) else None,
                        queries_path=body.get("queries_path"),
                        batch_id=body.get("batch_id"),
                        export_path=body.get("export_path"),
                    )
                    self._send_json(HTTPStatus.OK, result)
                    return

                if path == "/api/v1/reeds/audit/recover":
                    report = pipeline.recover_audit_writes()
                    self._send_json(HTTPStatus.OK, report)
                    return

                if path == "/api/v1/reeds/replay":
                    report = pipeline.replay_historical_query(
                        query_id=body.get("query_id"),
                        edition_id=body.get("edition_id"),
                        version_num=body.get("version_num"),
                        lot_code=body.get("lot_code"),
                        sku_id=str(body.get("sku_id", "")),
                        evaluated_at=body.get("evaluated_at"),
                    )
                    self._send_json(HTTPStatus.OK, report)
                    return

                self._send_json(HTTPStatus.NOT_FOUND, {"error_code": "ERR_NOT_FOUND", "path": path})
            except ReedDomainError as exc:
                self._send_json(exc.http_status, exc.to_dict())
            except (TypeError, ValueError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error_code": "ERR_BAD_PARAMETER", "message": str(exc)})

    return ReedHttpHandler


def create_http_server(
    *,
    host: str = "127.0.0.1",
    port: int = 8000,
    state_dir: str | Path | None = None,
) -> ThreadingHTTPServer:
    """Instantiate a ThreadingHTTPServer ready to serve requests."""
    pipeline = ReedQueryPipeline(state_dir=state_dir)
    handler_cls = make_handler(pipeline)
    return ThreadingHTTPServer((host, port), handler_cls)


def run_http_server(
    *,
    host: str = "0.0.0.0",
    port: int = 8000,
    state_dir: str | Path | None = None,
) -> None:
    """Start the HTTP API server and block until interrupted."""
    server = create_http_server(host=host, port=port, state_dir=state_dir)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    argp = argparse.ArgumentParser(description="Start musical_reed_query HTTP API")
    argp.add_argument("--host", default="0.0.0.0")
    argp.add_argument("--port", type=int, default=8000)
    argp.add_argument("--state-dir", default=None)
    ns = argp.parse_args()
    run_http_server(host=ns.host, port=ns.port, state_dir=ns.state_dir)
