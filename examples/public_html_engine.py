"""Run a small engine extension against real public HTML through TaskService.

From the repository root: .venv/Scripts/python.exe -m examples.public_html_engine
Pass --engine crawl4ai to run the bundled engine through the same entry point.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
import tempfile
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from bs4 import BeautifulSoup

from backend.contract import CrawlerRequest
from backend.crawl4ai_worker import WebCrawlError, fetch_public_html, parse_urls
from backend.engine import EngineCatalogEntry, EngineHealth, EngineRegistry
from backend.path_safety import ensure_directory, ensure_file_target
from backend.result_repository import SQLiteResultRepository
from backend.result_service import ResultService
from backend.runtime import ProcessManager
from backend.safe_serializer import SafePolicy, project
from backend.task import TERMINAL_STATUSES, TaskStatus
from backend.task_repository import SQLiteTaskRepository
from backend.task_service import TaskService
from backend.web_crawl import Crawl4AIAdapter


class PublicHtmlExampleAdapter(Crawl4AIAdapter):
    """Reuse the public task lifecycle, replacing only the extraction worker."""

    engine_id = "public-html-example"
    engine_version = "1"
    catalog = EngineCatalogEntry(
        engine_id, "Public HTML example", "Small text extraction extension.",
        "local://examples/public_html_engine.py", installation_type="external",
        adapter_type="PublicHtmlExampleAdapter",
    )

    def health_check(self):
        return EngineHealth.HEALTHY if not getattr(sys, "frozen", False) else EngineHealth.UNHEALTHY

    def _spec(self, config, output_directory, log_sink=None):
        spec = super()._spec(config, output_directory, log_sink)
        command = spec.argv.copy()
        command[command.index("backend.crawl4ai_worker")] = "examples.public_html_engine"
        return replace(spec, argv=[*command, "--worker"])


def create_example_app():
    """Uvicorn factory; MEDIACRAWLER_DATA_ROOT selects isolated application data."""
    from backend.api import create_app, create_default_task_service

    service = create_default_task_service()
    service.engine_registry.register(PublicHtmlExampleAdapter(
        service.engine.gateway.manager, Path(__file__).resolve().parents[1],
    ))
    return create_app(task_service=service)


def collect(task_directory: Path, urls: list[str], max_items: int) -> int:
    task_root = ensure_directory(task_directory, task_directory)
    output = ensure_directory(task_root, task_root / "engine-output", create=True)
    target = ensure_file_target(output, output / "records.jsonl")
    if target.exists():
        raise WebCrawlError("WEB_OUTPUT_EXISTS")
    urls = parse_urls("\n".join(urls), max_items)
    with target.open("x", encoding="utf-8") as stream:
        for index, url in enumerate(urls, 1):
            final_url, html = fetch_public_html(url)
            soup = BeautifulSoup(html, "html.parser")
            if soup.select_one('input[type="password"]'):
                raise WebCrawlError("WEB_ACCESS_REQUIRED")
            title = soup.title.get_text(" ", strip=True) if soup.title else ""
            for element in soup(["script", "style", "noscript", "template", "nav", "header", "footer"]):
                element.decompose()
            body = soup.find("main") or soup.find("article") or soup.body or soup
            content = body.get_text(" ", strip=True)
            if len(content) < 80:
                raise WebCrawlError("WEB_BODY_UNAVAILABLE")
            record = project({
                "task_id": task_root.name, "engine_id": PublicHtmlExampleAdapter.engine_id,
                "engine_version": PublicHtmlExampleAdapter.engine_version,
                "platform": "web", "operation": "detail",
                "id": hashlib.sha256(final_url.encode()).hexdigest(),
                "title": title, "content": content, "url": final_url,
                "collected_at": datetime.now(timezone.utc).isoformat(),
                "collection_method": "public_static_html_example",
            }, policy=SafePolicy(max_string_bytes=28 * 1024, max_total_bytes=30 * 1024))
            if record.truncated:
                raise WebCrawlError("WEB_CONTENT_TOO_LARGE")
            stream.write(json.dumps(record.value, ensure_ascii=False) + "\n")
            stream.flush()
            print(f"WEB_RECORD {index}", flush=True)
    print(f"WEB_COMPLETE {len(urls)}", flush=True)
    return 0


async def run_example(engine_id: str, urls: list[str], directory: Path) -> dict:
    directory = ensure_directory(directory, directory, create=True)
    repository = SQLiteTaskRepository(directory / "app.db")
    product_root = Path(__file__).resolve().parents[1]
    results = ResultService(SQLiteResultRepository(directory / "app.db"), repository, product_root, directory / "data")
    manager = ProcessManager()
    adapters = [PublicHtmlExampleAdapter(manager, product_root), Crawl4AIAdapter(manager, product_root)]
    service = TaskService(repository, adapters[0], directory / "data", result_service=results, registry=EngineRegistry(adapters))
    try:
        task = await service.create_task(
            CrawlerRequest(platform="web", crawlerType="detail", input="\n".join(urls), maxItems=len(urls)),
            allowed_engine_ids=[engine_id],
        )
        assert task.status is TaskStatus.PENDING and task.engine_id == engine_id
        await service.start_task(task.id)
        async with asyncio.timeout(60 + len(urls) * 65):
            while (task := await service.get_task(task.id)).status not in TERMINAL_STATUSES:
                await asyncio.sleep(0.2)
        if task.status is not TaskStatus.COMPLETED:
            raise RuntimeError(f"{task.error_code}: {task.error_message}; files: {task.output_directory}")
        result = results.get_task_result(task.id)
        records = []
        for dataset in result.files:
            page, total = results.get_records(task.id, dataset.id)
            assert total == len(page)
            for record in page:
                assert record.evidence.integrity_status == "verified"
                assert record.evidence.provenance.engine_id == engine_id
                records.append({"title": record.normalized["title"], "url": record.normalized["url"],
                                "content": record.normalized["content"]})
        assert len(records) == len(set(urls))
        report = {"engine": engine_id, "status": task.status.value,
                  "taskDirectory": str(task.output_directory), "records": records}
        report_path = ensure_file_target(directory, directory / f"{task.id}-report.json")
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        return {**report, "reportPath": str(report_path)}
    finally:
        await service.shutdown()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--task-directory", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--max-items", type=int, default=10, help=argparse.SUPPRESS)
    parser.add_argument("--url", action="append")
    parser.add_argument("--engine", choices=["public-html-example", "crawl4ai"], default="public-html-example")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    urls = args.url or ["https://example.com"]
    if args.worker:
        try:
            return collect(args.task_directory, urls, args.max_items)
        except WebCrawlError as exc:
            print(f"WEB_FAILED {exc.code}", flush=True)
            return 2
    directory = args.output or Path(tempfile.mkdtemp(prefix=f"{args.engine}-"))
    print(json.dumps(asyncio.run(run_example(args.engine, urls, directory.resolve())), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
