"""Phase 2 failure-first OS/HTTP acceptance; see PHASE2_FAILURE_MATRIX.md."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile
from uuid import uuid4

import httpx
from kernel_acceptance import Acceptance, Provider, ROOT, sha


class Phase2Acceptance(Acceptance):
    def __init__(self, *args):
        super().__init__(*args)
        self.client.timeout = httpx.Timeout(300)
        self.cases = {}
        self.measurements = []
        self.source_before = {p.relative_to(ROOT).as_posix(): sha(p)
                              for folder in ("backend", "scripts") for p in (ROOT / folder).glob("*.py")}

    def measured(self, operation, versions=(), **payload):
        body = self.ok("POST", "/_fixture_phase2_measure", json={"operation": operation, "versionIds": list(versions), **payload})
        self.measurements.append({"operation": operation, "versionIds": list(versions), **payload, **body})
        return body

    def file_rows(self, task):
        with sqlite3.connect(self.database) as connection:
            connection.row_factory = sqlite3.Row
            files = [dict(row) for row in connection.execute("SELECT * FROM result_files WHERE task_id=? ORDER BY path", (task,))]
            for file in files:
                file["versions"] = [dict(row) for row in connection.execute("SELECT * FROM evidence_versions WHERE dataset_id=? ORDER BY record_ordinal", (file["id"],))]
            return files

    def immutable_history(self, task):
        with sqlite3.connect(self.database) as connection:
            connection.row_factory = sqlite3.Row
            rows = {table: [dict(row) for row in connection.execute(
                f"SELECT * FROM {table} WHERE task_id=? ORDER BY rowid", (task,))]
                for table in ("evidence_versions", "evidence_captures", "result_files")}
        return {"sha256": hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest(),
                "rows": {table: len(values) for table, values in rows.items()}}

    def execute(self):
        self.start()
        profile = self.ok("POST", "/api/ai/models", json={"name": "Phase 2 controlled HTTP", "provider": "custom", "model": "fixture-model",
                          "baseUrl": self.provider.endpoint, "timeoutSeconds": 10, "isDefault": True})
        self.connection = profile["id"]
        for count in (500, 2000):
            with self.scenario(f"P2-PERF-{count}"):
                self.set_control(phase2Rows=count)
                task, all_ids = self.ordinary_task()
                files = self.file_rows(task)
                assert len(files) == 2 and all(file["record_count"] == count for file in files)
                selected = [files[0]["versions"][count // 2]["evidence_version_id"],
                            files[0]["versions"][-1]["evidence_version_id"],
                            files[1]["versions"][count // 3]["evidence_version_id"]]
                research, _ = self.create(f"P2 performance {count}")
                read = self.measured("read", selected, recordsPerFile=count)
                bind = self.measured("bind", selected, researchId=research, recordsPerFile=count)
                self.check(f"P2-PERF-{count}", read["error"] is None and bind["error"] is None
                           and len(read["result"]) == len(selected) and len(bind["result"]) == len(selected)
                           and read["metrics"]["snapshotProjections"] == len(selected)
                           and bind["metrics"]["snapshotProjections"] == len(selected)
                           and read["metrics"]["sourceLocatorReads"] == count * 2
                           and read["metrics"]["versionDeserializations"] >= count * 2
                           and read["metrics"]["versionDeserializations"] <= count * 4 + len(selected)
                           and bind["metrics"]["versionDeserializations"] == count * 2
                           and read["metrics"]["snapshotCalls"] <= count * 4 + len(selected) * 2
                           and bind["metrics"]["snapshotCalls"] <= count * 2 + len(selected),
                           read=read["metrics"], bind=bind["metrics"])
                if count == 500:
                    self.primary = {"task": task, "files": files, "selected": selected, "research": research,
                                    "read": read, "allIds": all_ids}
        self.set_control()
        if not hasattr(self, "primary"):
            raise AssertionError("performance fixture unavailable")
        with self.scenario("P2-ISOLATION"):
            p = self.primary
            records = p["read"]["result"]
            expected = {version["evidence_version_id"]: (file["id"], json.loads(version["snapshot_json"])["rawSanitized"]["desc"])
                        for file in p["files"] for version in file["versions"] if version["evidence_version_id"] in p["selected"]}
            self.check("P2-ISOLATION", all((records[key]["datasetId"], records[key]["projection"]["content"]) == value for key, value in expected.items()),
                       task=p["task"], files=[file["id"] for file in p["files"]], selected=records)
        with self.scenario("P2-OWNERSHIP"):
            foreign, _ = self.create("P2 foreign mixed batch")
            unclaimed = next(value for value in self.primary["allIds"] if value not in self.primary["selected"])
            status, body = self.action(foreign, "bind", evidenceVersionIds=[unclaimed, self.primary["selected"][0]])
            detail = self.detail(foreign)
            self.check("P2-OWNERSHIP", status == 409 and body.get("error", {}).get("code") == "RESEARCH_EVIDENCE_OWNERSHIP" and detail["bindings"] == [],
                       http=status, body=body, bindings=detail["bindings"])
        with self.scenario("P2-TRANSACTION"):
            research, _ = self.create("P2 caller rollback")
            result = self.measured("transaction", researchId=research, datasetId=self.primary["files"][0]["id"])
            values = [value for value in self.primary["allIds"] if value not in self.primary["selected"]][:3]
            rollback = self.measured("bindRollback", values, researchId=research)
            self.check("P2-TRANSACTION", result["error"] is None and result["result"].get("rolledBack")
                       and result["result"].get("stillInTransaction") and result["result"].get("uncommittedVisible")
                       and result["result"].get("rows") == self.primary["files"][0]["record_count"]
                       and result["result"].get("injectedFailure") == "phase2 injected caller failure"
                       and rollback["error"] is None and rollback["result"]
                       and rollback["result"].get("error") == "phase2 second binding"
                       and rollback["result"].get("distinctInsertStatements", 0) >= 2
                       and self.detail(research)["bindings"] == [], loader=result, batch=rollback)
        with self.scenario("P2-METADATA"):
            self.metadata()
        with self.scenario("P2-HISTORY"):
            self.history()

    @staticmethod
    def history_item(item):
        return {**item, "evidence": {key: value for key, value in item["evidence"].items() if key != "integrityStatus"}}

    def history(self):
        p = self.primary
        file = p["files"][0]
        route = f"/api/tasks/{p['task']}/results/{file['id']}/records"
        offset = 250
        before = self.ok("GET", route, params={"offset": offset, "limit": 2})
        source = next(self.data.rglob(Path(file["path"]).name))
        original, stamp = source.read_bytes(), source.stat()
        changed = original.replace(b"ALPHA", b"DELTA")
        immutable_before = self.immutable_history(p["task"])
        import os
        try:
            source.write_bytes(changed)
            os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            current = self.ok("GET", route, params={"offset": offset, "limit": 2})
            search = self.ok("GET", route, params={"q": "FILE-0 ROW-000250", "limit": 2})
            exported = self.ok("POST", f"/api/tasks/{p['task']}/results/{file['id']}/export", json={"format": "jsonl"})
            export_rows = [json.loads(line) for line in Path(exported["path"]).read_text(encoding="utf-8").splitlines()]
            shutil.copyfile(exported["path"], self.artifact / "history-export.jsonl")
            calls = len(self.provider.calls)
            status, body = self.action(p["research"], "analyze", idempotencyKey="phase2-A-history")
            manifest = self.provider.calls[calls:][-1]["manifest"] if self.provider.calls[calls:] else {}
            expected = p["read"]["result"]
            self.branch("P2-HISTORY", "changed-pagination-search-export-analysis",
                        current["evidenceStatus"] == "changed" and [self.history_item(item) for item in current["items"]] == [self.history_item(item) for item in before["items"]]
                        and search["total"] == 1 and self.history_item(search["items"][0]) == self.history_item(before["items"][0])
                        and len(export_rows) == 500 and export_rows[offset] == before["items"][0]["raw"]
                        and status == 200 and bool(body.get("report")) and len(manifest.get("records", [])) == 3
                        and {record["evidenceVersionId"] for record in manifest.get("records", [])} == set(expected)
                        and all(all(record[key] == expected[record["evidenceVersionId"]][key]
                                    for key in ("projection", "taskId", "datasetId", "contentHash"))
                                for record in manifest.get("records", []))
                        and changed != original and len(original) == len(changed)
                        and source.stat().st_mtime_ns == stamp.st_mtime_ns
                        and self.immutable_history(p["task"]) == immutable_before,
                        page=current, search=search, exportCount=len(export_rows), analysisStatus=status, analysisManifest=manifest,
                        sameLength=len(original) == len(changed), sameMtime=source.stat().st_mtime_ns == stamp.st_mtime_ns)
            source.unlink()
            missing = self.ok("GET", route, params={"offset": offset, "limit": 2})
            self.branch("P2-HISTORY", "missing-retains-history", missing["evidenceStatus"] == "missing"
                        and [self.history_item(item) for item in missing["items"]] == [self.history_item(item) for item in before["items"]]
                        and self.immutable_history(p["task"]) == immutable_before, page=missing)
            self.stop()
            self.start()
            restarted = self.ok("GET", route, params={"offset": offset, "limit": 2})
            reread = self.measured("read", p["selected"], restart=True)
            self.branch("P2-HISTORY", "restart-history-provenance", restarted["evidenceStatus"] == "missing"
                        and [self.history_item(item) for item in restarted["items"]] == [self.history_item(item) for item in before["items"]]
                        and reread["error"] is None and set(reread["result"]) == set(expected)
                        and all(all(record[field] == expected[key][field]
                                    for field in ("projection", "contentHash", "taskId", "datasetId", "publication"))
                                for key, record in reread["result"].items())
                        and self.immutable_history(p["task"]) == immutable_before,
                        page=restarted, immutableBefore=immutable_before, immutableAfter=self.immutable_history(p["task"]))
        finally:
            source.write_bytes(original)
            os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        self.check("P2-HISTORY", all(value["status"] == "PASS" for value in self.branches["P2-HISTORY"].values()), branches=self.branches["P2-HISTORY"])

    def metadata(self):
        p = self.primary
        file = p["files"][0]
        row = file["versions"][0]
        assert row["evidence_version_id"] not in p["selected"]
        with sqlite3.connect(self.database) as connection:
            connection.row_factory = sqlite3.Row
            manifest = dict(connection.execute("SELECT * FROM evidence_captures WHERE dataset_id=?", (file["id"],)).fetchone())
        for fault in ("non-selected-raw-hash", "non-selected-fallback-shape", "missing-manifest", "contradictory-manifest"):
            try:
                with sqlite3.connect(self.database) as connection:
                    if fault.startswith("non-selected"):
                        snapshot = json.loads(row["snapshot_json"])
                        if fault == "non-selected-raw-hash":
                            snapshot["rawSanitized"]["desc"] = "metadata tamper"
                        else:
                            snapshot.pop("rawSanitized")
                            snapshot["metrics"] = [None]
                        connection.execute("UPDATE evidence_versions SET snapshot_json=? WHERE evidence_version_id=?", (json.dumps(snapshot), row["evidence_version_id"]))
                    elif fault == "missing-manifest":
                        connection.execute("DELETE FROM evidence_captures WHERE dataset_id=?", (file["id"],))
                    else:
                        connection.execute("UPDATE evidence_captures SET task_id=? WHERE dataset_id=?", ("foreign-task", file["id"]))
                result = self.measured("read", p["selected"], fault=fault)
                bind = self.measured("bind", p["selected"], researchId=p["research"], fault=fault)
                with sqlite3.connect(self.database) as connection:
                    unchanged = all(connection.execute("SELECT snapshot_json FROM evidence_versions WHERE evidence_version_id=?", (version,)).fetchone()[0]
                                    == next(r["snapshot_json"] for f in p["files"] for r in f["versions"] if r["evidence_version_id"] == version)
                                    for version in p["selected"])
                self.branch("P2-METADATA", fault, result["error"] is not None and result["error"].get("code") == "RESEARCH_EVIDENCE_INVALID"
                            and bind["error"] is not None and bind["error"].get("code") == "RESEARCH_EVIDENCE_INVALID" and unchanged,
                            read=result, bind=bind, selectedSnapshotsUnchanged=unchanged)
            finally:
                with sqlite3.connect(self.database) as connection:
                    connection.execute("UPDATE evidence_versions SET snapshot_json=? WHERE evidence_version_id=?", (row["snapshot_json"], row["evidence_version_id"]))
                    connection.execute("DELETE FROM evidence_captures WHERE capture_id=?", (manifest["capture_id"],))
                    connection.execute(f"INSERT INTO evidence_captures({','.join(manifest)}) VALUES({','.join('?' for _ in manifest)})", tuple(manifest.values()))
        self.check("P2-METADATA", all(value["status"] == "PASS" for value in self.branches["P2-METADATA"].values()), branches=self.branches["P2-METADATA"])

    def artifacts(self):
        (self.artifact / "measurements.json").write_text(json.dumps(self.measurements, indent=2, ensure_ascii=False), encoding="utf-8")
        (self.artifact / "branches.json").write_text(json.dumps(self.branches, indent=2, ensure_ascii=False), encoding="utf-8")
        shutil.copyfile(ROOT / "scripts/PHASE2_FAILURE_MATRIX.md", self.artifact / "failure-matrix.md")
        super().artifacts()
        path = self.artifact / "verdict.json"
        verdict = json.loads(path.read_text(encoding="utf-8"))
        verdict["sourceSha256Before"] = self.source_before
        verdict["sourceStable"] = self.source_before == verdict["sourceSha256"]
        if not verdict["sourceStable"]:
            self.cases["SOURCE-STABILITY"] = {"status": "FAIL"}
            verdict["cases"] = self.cases
        verdict["command"] = [".venv/Scripts/python.exe", "scripts/kernel_e2e.py", "--phase2"]
        verdict["performanceScope"] = "Two native JSONL files with 500 or 2000 records each, K=3. tracemalloc-instrumented Python peak, not process RSS; SQL rows count fetched rows including repeated loads. Million-record scale NOT_VERIFIED."
        path.write_text(json.dumps(verdict, indent=2), encoding="utf-8")
        (self.artifact / "sha256.json").write_text(json.dumps({p.relative_to(self.artifact).as_posix(): sha(p) for p in self.artifact.rglob("*") if p.is_file() and p.name != "sha256.json"}, indent=2), encoding="utf-8")


def run():
    artifact = ROOT / "data/research-mvp-phase2-e2e" / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8])
    artifact.mkdir(parents=True)
    provider = Provider()
    with tempfile.TemporaryDirectory(prefix="kernel-phase2-e2e-", ignore_cleanup_errors=True) as name:
        acceptance = Phase2Acceptance(artifact, Path(name), provider, False)
        try:
            acceptance.execute()
        except Exception as exc:
            acceptance.cases["HARNESS"] = {"status": "FAIL", "error": type(exc).__name__, "message": str(exc)[:1200]}
        finally:
            acceptance.stop()
            provider.close()
            acceptance.artifacts()
            acceptance.client.close()
    print(json.dumps({"artifact": str(artifact), "cases": {key: value["status"] for key, value in acceptance.cases.items()}}, ensure_ascii=False))
    return int(any(value["status"] != "PASS" for value in acceptance.cases.values()))


if __name__ == "__main__":
    raise SystemExit(run())
