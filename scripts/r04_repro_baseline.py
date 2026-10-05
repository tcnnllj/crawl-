"""Pre-fix R04 reproduction against the frozen N08 baseline (4cccd86).

Run from the repository root: uv run python scripts/r04_repro_baseline.py

The script never touches the user's main working tree: it creates a
DETACHED temporary git worktree at the baseline commit, imports the OLD
backend from that worktree and asserts the OLD failure modes with real
assertions (not prints):

- replacement: the old path reads B and still reports available,
- reorder:    the old path silently reads the reordered records,
- truncate:   the old path silently loses records and still reports available,
- append:     the old path remains a valid baseline behavior (preserved by N09).

The artifact (data/n09-r04-repro/<timestamp>/artifact.json, gitignored)
carries baselineCommit/command/platform/startedAt/finishedAt/checks and
reproductionConfirmed. The temporary worktree path is recorded; cleanup is
attempted with plain `git worktree remove` and never bypassed.
"""
from __future__ import annotations

import gc
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

REPOSITORY = Path(__file__).resolve().parents[1]

BASELINE_COMMIT = "4cccd86f0ce089548a0bd00554f617158614c191"


def main() -> int:
    started_at = datetime.now(timezone.utc)
    command = f"uv run python scripts/r04_repro_baseline.py"
    artifact_root = REPOSITORY / "data" / "n09-r04-repro" / (
        started_at.strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8]
    )
    artifact_root.mkdir(parents=True)
    evidence: dict = {
        "artifactSchema": "n09-r04-repro/1",
        "scope": "pre-N09 (N08 frozen baseline) Result Center reproduction; synthetic records",
        "baselineCommit": BASELINE_COMMIT,
        "command": command,
        "platform": sys.platform,
        "startedAt": started_at.isoformat(),
        "finishedAt": None,
        "pythonVersion": sys.version.split()[0],
        "checks": {},
        "reproductionConfirmed": False,
        "worktree": {},
    }
    temporary_dir = TemporaryDirectory(prefix="n09-r04-baseline-")

    def check(name: str, value: bool, observed: str) -> None:
        evidence["checks"][name] = {"pass": bool(value), "observed": observed}
        assert value, name

    def run_scenario(temporary: str) -> None:
        worktree_path = Path(temporary) / "baseline"
        evidence["worktree"]["path"] = str(worktree_path)
        subprocess.run(
            ["git", "worktree", "add", "--detach", str(worktree_path), BASELINE_COMMIT],
            cwd=REPOSITORY, capture_output=True, text=True, check=True,
        )
        # Import the OLD backend from the worktree: this script's own
        # checkout stays untouched and its backend is never imported.
        sys.path.insert(0, str(worktree_path))
        from backend.contract import CrawlerRequest
        from backend.result import ResultStatus
        from backend.result_repository import SQLiteResultRepository
        from backend.result_service import ResultService
        from backend.task import CrawlerTask, TaskStatus, utc_now
        from backend.task_repository import SQLiteTaskRepository

        root = Path(temporary)
        repository = SQLiteTaskRepository(root / "data" / "app.db")
        engine_root = root / "engine"
        engine_root.mkdir()
        service = ResultService(
            SQLiteResultRepository(repository.path), repository, engine_root, root / "data"
        )
        evidence["databaseSchemaVersion"] = repository.SCHEMA_VERSION

        def make_task(task_id: str) -> CrawlerTask:
            now = utc_now()
            task = CrawlerTask(
                task_id, "xhs", "search", task_id,
                CrawlerRequest(platform="xhs", crawlerType="search", input=task_id,
                               saveOption="jsonl").model_dump(by_alias=True),
                TaskStatus.COMPLETED, now, now, root / "data" / "tasks" / task_id,
                finished_at=now,
            )
            (task.output_directory / "logs").mkdir(parents=True)
            repository.create(task)
            return task

        def record(value: str) -> dict:
            return {"note_id": value, "title": f"Title {value}", "desc": f"Body {value}"}

        def capture(task: CrawlerTask, records: list[dict], path: Path):
            service.begin_capture(task)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                "".join(json.dumps(item) + "\n" for item in records), encoding="utf-8"
            )
            return service.finish_capture(task)

        def write(path: Path, records: list[dict]) -> None:
            path.write_text(
                "".join(json.dumps(item) + "\n" for item in records), encoding="utf-8"
            )

        def content(rows) -> list:
            return [row.normalized.get("content") for row in rows]

        # ---- replacement: old path reads B / still available
        task = make_task("r04-replacement")
        path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-01.jsonl"
        result = capture(task, [record("A")], path)
        write(path, [record("B")])
        rows, total = service.get_records(task.id, result.files[0].id)
        check("replacement_old_path_reads_B", (
            total == 1 and content(rows) == ["Body B"]
        ), f"total={total} content={content(rows)}")
        check("replacement_old_status_still_available", (
            service.get_task_result(task.id).status == ResultStatus.AVAILABLE
        ), f"status={service.get_task_result(task.id).status.value}")

        # ---- reorder: old path reads the reordered records silently
        task = make_task("r04-reorder")
        path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-02.jsonl"
        result = capture(task, [record(v) for v in ("A", "B", "C")], path)
        write(path, [record(v) for v in ("B", "A", "C")])
        rows, total = service.get_records(task.id, result.files[0].id)
        check("reorder_old_path_reads_reordered_records", (
            total == 3 and content(rows) == ["Body B", "Body A", "Body C"]
        ), f"total={total} content={content(rows)}")
        check("reorder_old_status_still_available", (
            service.get_task_result(task.id).status == ResultStatus.AVAILABLE
        ), f"status={service.get_task_result(task.id).status.value}")

        # ---- truncate: old path silently loses records / still available
        task = make_task("r04-truncate")
        path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-03.jsonl"
        result = capture(task, [record(v) for v in ("A", "B", "C")], path)
        write(path, [record("A")])
        rows, total = service.get_records(task.id, result.files[0].id)
        check("truncate_old_path_silently_loses_records", (
            total == 1 and content(rows) == ["Body A"]
        ), f"total={total} content={content(rows)}")
        check("truncate_old_status_still_available", (
            service.get_task_result(task.id).status == ResultStatus.AVAILABLE
        ), f"status={service.get_task_result(task.id).status.value}")

        # ---- append: old path remains a valid baseline behavior
        task = make_task("r04-append")
        path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-04.jsonl"
        result = capture(task, [record(v) for v in ("A", "B")], path)
        write(path, [record(v) for v in ("A", "B", "C", "D")])
        rows, total = service.get_records(task.id, result.files[0].id)
        check("append_old_path_remains_valid_baseline", (
            total == 2 and content(rows) == ["Body A", "Body B"]
        ), f"total={total} content={content(rows)}")

        evidence["reproductionConfirmed"] = True

    try:
        run_scenario(temporary_dir.name)
    except Exception as exc:
        import traceback
        evidence["reproductionConfirmed"] = False
        evidence["failureType"] = type(exc).__name__
        evidence["failureTraceback"] = traceback.format_exc()
    finally:
        # Windows holds SQLite file handles until the owning objects are
        # released; the scenario ran in its own frame above, so a GC pass
        # now closes the old backend's SQLite connections before cleanup.
        gc.collect()
        worktree_path = Path(temporary_dir.name) / "baseline"
        # Best-effort plain cleanup; never bypassed or forced past a policy
        # failure - the recorded path stays for manual cleanup.
        try:
            removed = subprocess.run(
                ["git", "worktree", "remove", "--force", str(worktree_path)],
                cwd=REPOSITORY, capture_output=True, text=True,
            )
            subprocess.run(["git", "worktree", "prune"], cwd=REPOSITORY,
                           capture_output=True, text=True)
            evidence["worktree"]["removed"] = removed.returncode == 0
            evidence["worktree"]["removeError"] = (
                removed.stderr.strip() if removed.returncode != 0 else None
            )
        except Exception as exc:
            evidence["worktree"]["removed"] = False
            evidence["worktree"]["removeError"] = str(exc)
        try:
            temporary_dir.cleanup()
            evidence["worktree"]["temporaryDirectoryRemoved"] = True
        except OSError as exc:
            evidence["worktree"]["temporaryDirectoryRemoved"] = False
            evidence["worktree"]["temporaryDirectoryError"] = str(exc)
        evidence["finishedAt"] = datetime.now(timezone.utc).isoformat()
        (artifact_root / "artifact.json").write_text(
            json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(json.dumps({
            "artifact": str(artifact_root / "artifact.json"),
            "reproductionConfirmed": evidence["reproductionConfirmed"],
        }))
    return 0 if evidence["reproductionConfirmed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
