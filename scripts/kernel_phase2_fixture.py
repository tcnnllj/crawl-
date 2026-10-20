"""Test-only measurement endpoints for the existing OS/HTTP Kernel fixture."""
from __future__ import annotations

from contextlib import contextmanager
import re
import sqlite3
import time
import tracemalloc
from fastapi import Request


@contextmanager
def measure(service):
    from backend.evidence import EvidenceVersion
    from backend.evidence_repository import SQLiteEvidenceRepository
    from backend import evidence_read

    counts = {"sqlRows": {}, "sqlQueries": [], "versionDeserializations": 0,
              "observationDeserializations": 0, "snapshotCalls": 0,
              "snapshotProjections": 0, "sourceLocatorReads": 0}
    original_connect = sqlite3.connect

    class Cursor(sqlite3.Cursor):
        query = None

        def execute(self, sql, parameters=()):
            self.query = None
            if sql.lstrip().upper().startswith("SELECT"):
                match = re.search(r"\bFROM\s+(\w+)", sql, re.IGNORECASE)
                if match and match[1].startswith("evidence_"):
                    self.query = {"table": match[1], "sql": " ".join(sql.split()), "rows": 0}
                    counts["sqlQueries"].append(self.query)
            return super().execute(sql, parameters)

        def counted(self, amount):
            if self.query is not None:
                self.query["rows"] += amount
                table = self.query["table"]
                counts["sqlRows"][table] = counts["sqlRows"].get(table, 0) + amount

        def fetchone(self):
            row = super().fetchone()
            self.counted(int(row is not None))
            return row

        def fetchall(self):
            rows = super().fetchall()
            self.counted(len(rows))
            return rows

        def fetchmany(self, size=None):
            rows = super().fetchmany() if size is None else super().fetchmany(size)
            self.counted(len(rows))
            return rows

        def __next__(self):
            row = super().__next__()
            self.counted(1)
            return row

    class Connection(sqlite3.Connection):
        def execute(self, sql, parameters=()):
            return self.cursor(factory=Cursor).execute(sql, parameters)

    def connect(*args, **kwargs):
        kwargs["factory"] = Connection
        return original_connect(*args, **kwargs)

    replacements = []

    def instrument(owner, name, key, static=False):
        original = getattr(owner, name)
        def counted(*args, **kwargs):
            counts[key] += 1
            return original(*args, **kwargs)
        setattr(owner, name, staticmethod(counted) if static else counted)
        replacements.append((owner, name, original, static))

    sqlite3.connect = connect
    instrument(EvidenceVersion, "snapshot", "snapshotCalls")
    instrument(SQLiteEvidenceRepository, "_row_to_version", "versionDeserializations", True)
    instrument(SQLiteEvidenceRepository, "_row_to_verification", "observationDeserializations", True)
    instrument(evidence_read, "snapshot_projection", "snapshotProjections")
    instrument(service.result_service.verification_service.registry, "read_locator", "sourceLocatorReads")
    tracemalloc.start()
    started = time.perf_counter()
    try:
        yield counts
    finally:
        counts["elapsedSeconds"] = time.perf_counter() - started
        counts["peakMemoryBytes"] = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        sqlite3.connect = original_connect
        for owner, name, original, static in reversed(replacements):
            setattr(owner, name, staticmethod(original) if static else original)
        counts["totalEvidenceSqlRows"] = sum(counts["sqlRows"].values())


def install(app, service):
    from fastapi import HTTPException
    from backend.evidence_repository import SQLiteEvidenceRepository

    @app.post("/_fixture_phase2_measure")
    async def phase2_measure(request: Request):
        if request.headers.get("Authorization") != "Bearer " + app.state.api_token:
            raise HTTPException(status_code=401)
        payload = await request.json()
        research = app.state.research_service
        result, error = None, None
        with measure(service) as metrics:
            try:
                if payload["operation"] == "read":
                    result = research._read_versions(payload["versionIds"])
                elif payload["operation"] == "bind":
                    result = research.repository.bind_versions(payload["researchId"], payload["versionIds"])
                elif payload["operation"] == "transaction":
                    repository = research.repository
                    identifier = payload["researchId"]
                    original = repository.get(identifier).question
                    connection = repository._connect()
                    observed = {}
                    try:
                        with connection:
                            connection.execute("BEGIN IMMEDIATE")
                            connection.execute("UPDATE research_runs SET question=? WHERE id=?", ("phase2 rollback sentinel", identifier))
                            dataset = SQLiteEvidenceRepository.load_managed_dataset(connection, payload["datasetId"])
                            observed = {"rows": len(dataset.version_rows), "stillInTransaction": connection.in_transaction,
                                        "uncommittedVisible": connection.execute("SELECT question FROM research_runs WHERE id=?", (identifier,)).fetchone()[0] == "phase2 rollback sentinel"}
                            raise RuntimeError("phase2 injected caller failure")
                    except RuntimeError as exc:
                        observed["injectedFailure"] = str(exc)
                    finally:
                        connection.close()
                    result = {**observed, "rolledBack": repository.get(identifier).question == original}
                elif payload["operation"] == "bindRollback":
                    repository = research.repository
                    original_connect = repository._connect
                    inserts = []
                    def failing_connect():
                        connection = original_connect()
                        # A trigger fails on the second distinct binding after the first INSERT succeeds.
                        second = sorted(set(payload["versionIds"]))[1]
                        connection.execute("CREATE TEMP TRIGGER phase2_abort BEFORE INSERT ON research_evidence_bindings WHEN NEW.evidence_version_id='" + second.replace("'", "''") + "' BEGIN SELECT RAISE(ABORT, 'phase2 second binding'); END")
                        connection.set_trace_callback(lambda sql: inserts.append(sql) if sql.lstrip().upper().startswith("INSERT OR IGNORE INTO RESEARCH_EVIDENCE_BINDINGS") else None)
                        return connection
                    repository._connect = failing_connect
                    try:
                        repository.bind_versions(payload["researchId"], payload["versionIds"])
                    except sqlite3.DatabaseError as exc:
                        result = {"error": str(exc), "insertStatements": len(inserts),
                                  "distinctInsertStatements": len(set(inserts))}
                    finally:
                        repository._connect = original_connect
                else:
                    raise ValueError("unknown fixture operation")
            except Exception as exc:
                error = {"type": type(exc).__name__, "code": getattr(exc, "code", None), "message": str(exc)}
        return {"result": result, "error": error, "metrics": metrics}
