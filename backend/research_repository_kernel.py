"""Explicit research transactions on SQLiteResearchRepository's existing root."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _hash(value: Any) -> str:
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _fail(code: str = "RESEARCH_INVALID_STATE") -> None:
    # Imported lazily because this mixin is part of the existing repository.
    from .research import ResearchError
    raise ResearchError(code)


class ResearchKernelRepositoryMixin:
    @staticmethod
    def _kernel_root(connection: sqlite3.Connection, research_id: str) -> sqlite3.Row:
        row = connection.execute("SELECT * FROM research_runs WHERE id=?", (research_id,)).fetchone()
        if row is None:
            _fail("RESEARCH_NOT_FOUND")
        if row["mode"] != "explicit":
            _fail("RESEARCH_MODE_MISMATCH")
        return row

    @staticmethod
    def _kernel_idle(connection: sqlite3.Connection, root: sqlite3.Row) -> None:
        if root["state"] != "paused" or connection.execute(
            "SELECT 1 FROM model_runs WHERE research_id=? AND status='running'", (root["id"],)
        ).fetchone():
            _fail()

    @staticmethod
    def _model(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "modelRunId": row["id"], "researchId": row["research_id"],
            "purpose": row["purpose"], "status": row["status"],
            "idempotencyKey": row["idempotency_key"],
            "manifest": json.loads(row["manifest_json"]), "manifestHash": row["manifest_hash"],
            "manifestFinalized": bool(row["manifest_finalized"]),
            "boundVersionIds": json.loads(row["bound_version_ids_json"]),
            "route": json.loads(row["route_json"]), "usage": json.loads(row["usage_json"]),
            "resultId": row["result_id"], "errorCode": row["error_code"],
            "createdAt": row["created_at"], "finishedAt": row["finished_at"],
        }

    @staticmethod
    def _bindings(connection: sqlite3.Connection, research_id: str) -> list[dict[str, Any]]:
        return [{"evidenceVersionId": row["evidence_version_id"], "taskId": row["task_id"],
                 "datasetId": row["dataset_id"], "boundAt": row["bound_at"]}
                for row in connection.execute(
                    "SELECT * FROM research_evidence_bindings WHERE research_id=? ORDER BY evidence_version_id",
                    (research_id,),
                )]

    def kernel_detail(self, research_id: str) -> dict[str, Any]:
        with self._connect() as connection:
            connection.execute("BEGIN")
            self._kernel_root(connection, research_id)
            assets = {}
            for key, table in (("plan", "research_plans"), ("report", "research_reports")):
                row = connection.execute(
                    f"SELECT payload_json FROM {table} WHERE research_id=?", (research_id,)
                ).fetchone()
                assets[key] = json.loads(row[0]) if row else None
            assets["bindings"] = self._bindings(connection, research_id)
            assets["modelRuns"] = [self._model(row) for row in connection.execute(
                "SELECT * FROM model_runs WHERE research_id=? ORDER BY created_at,id", (research_id,)
            )]
            return assets

    def reserve_model_run(
        self, research_id: str, purpose: str, idempotency_key: str,
        manifest: dict[str, Any], route: dict[str, Any],
    ) -> tuple[dict[str, Any], bool]:
        if purpose not in {"planning", "analysis"} or not idempotency_key or len(idempotency_key) > 200:
            _fail("RESEARCH_INVALID_REQUEST")
        fingerprint = _hash({"manifest": manifest, "route": route})
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            root = self._kernel_root(connection, research_id)
            existing = connection.execute(
                "SELECT * FROM model_runs WHERE research_id=? AND purpose=? AND idempotency_key=?",
                (research_id, purpose, idempotency_key),
            ).fetchone()
            if existing:
                if existing["request_fingerprint"] != fingerprint:
                    _fail("RESEARCH_IDEMPOTENCY_CONFLICT")
                return self._model(existing), False
            self._kernel_idle(connection, root)
            if purpose == "planning" and connection.execute(
                "SELECT 1 FROM research_plans WHERE research_id=?", (research_id,)
            ).fetchone():
                _fail("RESEARCH_PLAN_EXISTS")
            bound_ids = [binding["evidenceVersionId"] for binding in self._bindings(connection, research_id)]
            if purpose == "analysis":
                if not bound_ids and not manifest.get("datasets"):
                    _fail("RESEARCH_EVIDENCE_REQUIRED")
                if connection.execute(
                    "SELECT 1 FROM crawler_tasks WHERE research_id=? "
                    "AND status NOT IN ('completed','failed','cancelled') LIMIT 1", (research_id,),
                ).fetchone():
                    _fail("RESEARCH_COLLECTION_ACTIVE")
            usage, budget = json.loads(root["usage_json"]), json.loads(root["budget_json"])
            if usage.get("modelCalls", 0) >= budget["maxModelCalls"]:
                _fail("RESEARCH_BUDGET_REACHED")
            usage["modelCalls"] = usage.get("modelCalls", 0) + 1
            model_id, now = f"model_run_{uuid4().hex}", _now()
            connection.execute(
                """INSERT INTO model_runs (id,research_id,purpose,status,idempotency_key,
                    request_fingerprint,manifest_json,manifest_finalized,manifest_hash,
                    bound_version_ids_json,route_json,created_at)
                    VALUES (?,?,?,'running',?,?,?,?,?,?,?,?)""",
                (model_id, research_id, purpose, idempotency_key, fingerprint, _json(manifest),
                 0, _hash(manifest), _json(bound_ids), _json(route), now),
            )
            connection.execute(
                """UPDATE research_runs SET state='running',phase=?,usage_json=?,updated_at=?,
                    started_at=COALESCE(started_at,?),finished_at=NULL,error_code=NULL,stop_reason=NULL,
                    resumable=0 WHERE id=?""",
                ("planning" if purpose == "planning" else "reporting", _json(usage), now, now, research_id),
            )
            return self._model(connection.execute("SELECT * FROM model_runs WHERE id=?", (model_id,)).fetchone()), True

    def freeze_model_input(self, model_run_id: str, manifest: dict[str, Any]) -> dict[str, Any]:
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            model = self._running_model(connection, model_run_id)
            if manifest.get("purpose") != model["purpose"]:
                _fail("RESEARCH_INVALID_REQUEST")
            if model["manifest_finalized"]:
                if model["manifest_hash"] != _hash(manifest):
                    _fail("RESEARCH_INPUT_FROZEN")
                return self._model(model)
            connection.execute(
                "UPDATE model_runs SET manifest_json=?,manifest_hash=?,manifest_finalized=1 WHERE id=?",
                (_json(manifest), _hash(manifest), model_run_id),
            )
            return self._model(connection.execute("SELECT * FROM model_runs WHERE id=?", (model_run_id,)).fetchone())

    def _running_model(self, connection: sqlite3.Connection, model_run_id: str,
                       purpose: str | None = None) -> sqlite3.Row:
        model = connection.execute("SELECT * FROM model_runs WHERE id=?", (model_run_id,)).fetchone()
        if model is None:
            _fail("RESEARCH_MODEL_RUN_NOT_FOUND")
        root = self._kernel_root(connection, model["research_id"])
        expected_phase = "planning" if model["purpose"] == "planning" else "reporting"
        if (model["status"] != "running" or (purpose is not None and model["purpose"] != purpose)
                or root["state"] != "running" or root["phase"] != expected_phase):
            _fail()
        return model

    def fail_model_run(self, model_run_id: str, code: str, status: str = "failed") -> dict[str, Any]:
        if status not in {"failed", "interrupted"}:
            _fail("RESEARCH_INVALID_REQUEST")
        # Only stable application codes belong in durable/public model history.
        if not code or len(code) > 100 or any(not (char.isupper() or char.isdigit() or char == "_") for char in code):
            code = "RESEARCH_MODEL_FAILED"
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            model = connection.execute("SELECT * FROM model_runs WHERE id=?", (model_run_id,)).fetchone()
            if model is None:
                _fail("RESEARCH_MODEL_RUN_NOT_FOUND")
            if model["status"] != "running":
                return self._model(model)
            now = _now()
            connection.execute(
                "UPDATE model_runs SET status=?,error_code=?,finished_at=? WHERE id=?",
                (status, code, now, model_run_id),
            )
            connection.execute(
                """UPDATE research_runs SET state='paused',updated_at=?,error_code=?,stop_reason=?,resumable=0
                    WHERE id=? AND mode='explicit' AND state='running'""",
                (now, code, code, model["research_id"]),
            )
            return self._model(connection.execute("SELECT * FROM model_runs WHERE id=?", (model_run_id,)).fetchone())

    def accept_plan(self, model_run_id: str, plan: dict[str, Any], usage: dict[str, Any]) -> dict[str, Any]:
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            model = self._running_model(connection, model_run_id, "planning")
            research_id = model["research_id"]
            plan_id = plan.get("planId")
            if (not model["manifest_finalized"] or plan.get("researchId") != research_id
                    or not isinstance(plan_id, str) or not plan_id or len(plan_id) > 100
                    or any(not (char.isascii() and (char.isalnum() or char in "_-")) for char in plan_id)):
                _fail("RESEARCH_INVALID_PLAN")
            now = _now()
            plan = {**plan, "planId": plan_id, "researchId": research_id,
                    "modelRunId": model_run_id, "createdAt": now}
            connection.execute(
                "INSERT INTO research_plans (id,research_id,model_run_id,payload_json,created_at) VALUES (?,?,?,?,?)",
                (plan_id, research_id, model_run_id, _json(plan), now),
            )
            self._complete_model(connection, model_run_id, plan_id, usage, now)
            connection.execute(
                """UPDATE research_runs SET state='paused',phase='collecting',updated_at=?,
                    error_code=NULL,stop_reason=NULL WHERE id=?""", (now, research_id),
            )
            return plan

    @staticmethod
    def _complete_model(connection: sqlite3.Connection, model_run_id: str, result_id: str,
                        usage: dict[str, Any], now: str) -> None:
        connection.execute(
            "UPDATE model_runs SET status='completed',result_id=?,usage_json=?,finished_at=? WHERE id=?",
            (result_id, _json(usage), now, model_run_id),
        )

    def commit_report(self, model_run_id: str, report: dict[str, Any], usage: dict[str, Any]) -> dict[str, Any]:
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            model = self._running_model(connection, model_run_id, "analysis")
            research_id = model["research_id"]
            if not model["manifest_finalized"] or report.get("researchId") not in {None, research_id}:
                _fail("RESEARCH_INVALID_REPORT")
            bound = {binding["evidenceVersionId"]: binding for binding in self._bindings(connection, research_id)}
            reserved = set(json.loads(model["bound_version_ids_json"]))
            manifest = json.loads(model["manifest_json"])
            dataset_input = bool(manifest.get("datasets"))
            source_key = "sourceId" if dataset_input else "evidenceVersionId"
            selected = {item[source_key]: item for item in manifest.get("records", [])}
            citations = report.get("citations", [])
            if not isinstance(citations, list) or not citations:
                _fail("RESEARCH_INVALID_REPORT")
            for citation in citations:
                if not isinstance(citation, dict):
                    _fail("RESEARCH_INVALID_CITATION")
                if dataset_input:
                    source = selected.get(citation.get("sourceId"))
                    if not source or any(citation.get(key) != source.get(key)
                                         for key in ("taskId", "datasetId", "recordId")):
                        _fail("RESEARCH_INVALID_CITATION")
                    continue
                version_id = citation.get("evidenceVersionId")
                binding = bound.get(version_id)
                source = selected.get(version_id)
                if version_id not in reserved or not binding or not source:
                    _fail("RESEARCH_INVALID_CITATION")
                row = connection.execute(
                    "SELECT content_hash FROM evidence_versions WHERE evidence_version_id=?", (version_id,)
                ).fetchone()
                if (citation.get("taskId") != binding["taskId"] or citation.get("datasetId") != binding["datasetId"]
                        or row is None or citation.get("contentHash") != row[0]
                        or any(citation.get(key) != source.get(key) for key in ("taskId", "datasetId", "contentHash"))):
                    _fail("RESEARCH_INVALID_CITATION")
            markdown = report.get("markdown")
            if not isinstance(markdown, str) or not markdown.strip() or len(markdown) > 200_000:
                _fail("RESEARCH_INVALID_REPORT")
            now, report_id = _now(), f"research_report_{uuid4().hex}"
            report = {**report, "reportId": report_id, "researchId": research_id, "modelRunId": model_run_id,
                      "createdAt": now, "contentHash": hashlib.sha256(markdown.encode("utf-8")).hexdigest()}
            connection.execute(
                "INSERT INTO research_reports (id,research_id,model_run_id,payload_json,created_at) VALUES (?,?,?,?,?)",
                (report_id, research_id, model_run_id, _json(report), now),
            )
            self._complete_model(connection, model_run_id, report_id, usage, now)
            connection.execute(
                """UPDATE research_runs SET state='completed',phase='reporting',updated_at=?,finished_at=?,
                    result_text=?,error_code=NULL,stop_reason=NULL,resumable=0 WHERE id=?""",
                (now, now, markdown, research_id),
            )
            return report

    def bind_versions(self, research_id: str, version_ids: list[str]) -> list[dict[str, Any]]:
        if not version_ids or len(version_ids) > 1000 or any(not isinstance(value, str) for value in version_ids):
            _fail("RESEARCH_EVIDENCE_INVALID")
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            root = self._kernel_root(connection, research_id)
            self._kernel_idle(connection, root)
            proven_datasets: dict[str, set[str]] = {}
            requested = set(version_ids)
            rows = []
            for version_id in sorted(set(version_ids)):
                row = connection.execute(
                    """SELECT v.evidence_version_id,v.task_id,v.dataset_id,
                        t.research_id AS owner_research_id,t.status AS task_status,
                        f.task_id AS file_task_id,f.evidence_mode FROM evidence_versions v
                        JOIN crawler_tasks t ON t.id=v.task_id JOIN result_files f ON f.id=v.dataset_id
                        WHERE v.evidence_version_id=?""", (version_id,),
                ).fetchone()
                if row is None:
                    _fail("RESEARCH_EVIDENCE_INVALID")
                claim = connection.execute(
                    "SELECT research_id FROM research_evidence_bindings WHERE evidence_version_id=?", (version_id,)
                ).fetchone()
                if row["owner_research_id"] not in {None, research_id} or (claim and claim[0] != research_id):
                    _fail("RESEARCH_EVIDENCE_OWNERSHIP")
                if (row["file_task_id"] != row["task_id"] or row["evidence_mode"] != "managed"
                        or row["task_status"] not in {"completed", "failed", "cancelled"}):
                    _fail("RESEARCH_EVIDENCE_INVALID")
                dataset_id = row["dataset_id"]
                if dataset_id not in proven_datasets:
                    proven_datasets[dataset_id] = self._bindable_dataset_versions(
                        connection, row["task_id"], dataset_id, requested,
                    )
                if version_id not in proven_datasets[dataset_id]:
                    _fail("RESEARCH_EVIDENCE_INVALID")
                rows.append(row)
            now = _now()
            for row in rows:
                connection.execute(
                    """INSERT OR IGNORE INTO research_evidence_bindings
                        (research_id,evidence_version_id,task_id,dataset_id,bound_at) VALUES (?,?,?,?,?)""",
                    (research_id, row["evidence_version_id"], row["task_id"], row["dataset_id"], now),
                )
            connection.execute("UPDATE research_runs SET updated_at=? WHERE id=?", (now, research_id))
            return self._bindings(connection, research_id)

    def _bindable_dataset_versions(
        self, connection: sqlite3.Connection, task_id: str, dataset_id: str, version_ids: set[str],
    ) -> set[str]:
        from .evidence_read import EvidenceReadService
        from .evidence_repository import SQLiteEvidenceRepository, validate_capture_manifest
        from .platforms import get_platform_adapter
        from .result_repository import SQLiteResultRepository

        try:
            file = next(file for file in SQLiteResultRepository(self.database)._files(connection, task_id)
                        if file.id == dataset_id)
            dataset = SQLiteEvidenceRepository.load_managed_dataset(connection, dataset_id)
            if not dataset.manifest or dataset.manifest["capture_status"] != "created" or not dataset.version_rows:
                _fail("RESEARCH_EVIDENCE_INVALID")
            validation = validate_capture_manifest(file, dataset)
            if validation.error_code or validation.force_unverifiable:
                _fail("RESEARCH_EVIDENCE_INVALID")
            reader = EvidenceReadService(None)
            read = reader.read(file, get_platform_adapter(dataset.version_rows[0].platform), dataset=dataset,
                               version_ids=version_ids, validation=validation)
            if read.error_code or read.structural_issue:
                _fail("RESEARCH_EVIDENCE_INVALID")
            return {evidence.evidence_version_id for _, normalized, _, evidence in read.records
                    if evidence and any(str(normalized.get(key) or "").strip() for key in ("title", "content"))}
        except (ValueError, TypeError, KeyError, StopIteration):
            _fail("RESEARCH_EVIDENCE_INVALID")

    def begin_collection(self, research_id: str) -> None:
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            root = self._kernel_root(connection, research_id)
            self._kernel_idle(connection, root)
            if not connection.execute("SELECT 1 FROM research_plans WHERE research_id=?", (research_id,)).fetchone():
                _fail("RESEARCH_PLAN_REQUIRED")
            now = _now()
            connection.execute(
                """UPDATE research_runs SET state='running',phase='collecting',updated_at=?,
                    started_at=COALESCE(started_at,?),error_code=NULL,stop_reason=NULL WHERE id=?""",
                (now, now, research_id),
            )

    def end_collection(self, research_id: str, error_code: str | None = None) -> None:
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._kernel_root(connection, research_id)
            connection.execute(
                """UPDATE research_runs SET state='paused',updated_at=?,error_code=?,stop_reason=?
                    WHERE id=? AND state='running' AND phase='collecting'
                    AND NOT EXISTS (SELECT 1 FROM model_runs WHERE research_id=? AND status='running')""",
                (_now(), error_code, error_code, research_id, research_id),
            )

    def reconcile_kernel_interrupted(self) -> None:
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            now = _now()
            connection.execute(
                """UPDATE model_runs SET status='interrupted',error_code='RESEARCH_INTERRUPTED',finished_at=?
                    WHERE status='running' AND research_id IN (SELECT id FROM research_runs WHERE mode='explicit')""",
                (now,),
            )
            connection.execute(
                """UPDATE research_runs SET state='paused',
                    updated_at=?,error_code='RESEARCH_INTERRUPTED',stop_reason='APP_INTERRUPTED',resumable=0
                    WHERE mode='explicit' AND state IN ('queued','running')""", (now,),
            )
