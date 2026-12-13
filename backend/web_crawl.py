from __future__ import annotations

import asyncio
import importlib.metadata
import sys
from pathlib import Path
from uuid import uuid4

from .crawl4ai_worker import ENGINE_VERSION, MAX_URLS, PAGE_TIMEOUT, WebCrawlError, parse_urls
from .engine import (
    CrawlerAlreadyRunningError, CrawlerRun, EngineCapability, EngineCatalogEntry,
    EngineHealth, EngineOutcome, EngineSelectionError, RunNotFoundError, RunStatus,
    _isolated_engine_environment,
)
from .path_safety import ensure_directory
from .platforms import CrawlerFailure
from .runtime import ProcessManager, ProcessSpec


WEB_ERRORS = {
    "WEB_URL_REJECTED": "仅支持不含凭据的公网 HTTP(S) 页面；目标地址或重定向被拒绝。",
    "WEB_URL_LIMIT": "每行一个网址，一次最多 10 个，且不能超过采集数量。",
    "WEB_NETWORK_ERROR": "公开网页连接失败，请检查网址和网络后创建新任务。",
    "WEB_TIMEOUT": "公开网页响应超时。",
    "WEB_REDIRECT_LIMIT": "网页重定向无效或次数过多。",
    "WEB_ACCESS_REQUIRED": "网页要求登录或访问验证，无法进行公开正文采集。",
    "WEB_HTTP_ERROR": "网页返回非成功状态。",
    "WEB_CONTENT_UNSUPPORTED": "页面不是支持的静态 HTML 文档。",
    "WEB_CONTENT_TOO_LARGE": "网页或正文超过本地采集上限，未保存截断内容。",
    "WEB_BODY_UNAVAILABLE": "没有可提取的静态正文；页面可能需要 JavaScript。",
    "WEB_EXTRACTION_FAILED": "Crawl4AI 未能提取该网页正文。",
    "WEB_ENGINE_FAILED": "Crawl4AI 进程未能完成采集。",
    "WEB_OUTPUT_EXISTS": "任务输出已存在，禁止自动覆盖或重复采集。",
    "ENGINE_PARTIAL_RESULT": "部分网页采集失败；已成功的正文保留在结果中。",
}


class WebRuntimeParser:
    def __init__(self):
        self.complete = False
        self.failure_code = None

    def feed(self, text: str) -> None:
        if text.startswith("WEB_FAILED "):
            code = text.split(" ", 1)[1]
            self.failure_code = code if code in WEB_ERRORS else "WEB_ENGINE_FAILED"
        if text.startswith("WEB_COMPLETE "):
            self.complete = True


class Crawl4AIAdapter:
    engine_id = "crawl4ai"
    engine_version = ENGINE_VERSION
    adapter_version = "1"
    capabilities = (EngineCapability("web", "detail", requires_account=False),)
    catalog = EngineCatalogEntry(
        engine_id=engine_id,
        display_name="Crawl4AI",
        description="公开静态网页正文；无需登录，不运行页面脚本。",
        trusted_source="https://github.com/unclecode/crawl4ai",
        installation_type="bundled", adapter_type="Crawl4AIAdapter",
        adapter_version=adapter_version, license_spdx="Apache-2.0",
    )

    def __init__(self, manager: ProcessManager, product_root: Path):
        self.manager = manager
        self.product_root = product_root
        self._runs: dict[str, CrawlerRun] = {}
        self._timeouts: dict[str, int] = {}
        self._timed_out: set[str] = set()
        self._start_lock = asyncio.Lock()

    def supports(self, platform: str, operation: str) -> bool:
        return platform == "web" and operation == "detail"

    def health_check(self) -> EngineHealth:
        try:
            return EngineHealth.HEALTHY if importlib.metadata.version("crawl4ai") == ENGINE_VERSION else EngineHealth.UNHEALTHY
        except importlib.metadata.PackageNotFoundError:
            return EngineHealth.UNHEALTHY

    def runtime_parser(self, config) -> WebRuntimeParser:
        return WebRuntimeParser()

    def validate_request(self, config) -> list[str]:
        if (
            not self.supports(config.platform, config.crawler_type)
            or config.cookies or config.comments or config.sub_comments
            or config.proxy_mode != "none" or config.browser_mode != "managed"
            or config.save_option != "jsonl"
        ):
            raise EngineSelectionError("公开网页只支持无代理、无需登录的静态正文。", "ENGINE_CAPABILITY_UNSUPPORTED")
        try:
            return parse_urls(config.input, config.max_items)
        except WebCrawlError as exc:
            raise EngineSelectionError(WEB_ERRORS[exc.code], exc.code) from None

    def _spec(self, config, output_directory: Path, log_sink=None) -> ProcessSpec:
        urls = self.validate_request(config)
        task_root = ensure_directory(output_directory, output_directory)
        output = ensure_directory(task_root, task_root / "engine-output", create=True)
        work = ensure_directory(output, output / "work", create=True)
        command = [sys.executable, "web-crawl"] if getattr(sys, "frozen", False) else [
            sys.executable, "-B", "-m", "backend.crawl4ai_worker",
        ]
        command.extend(["--task-directory", str(task_root), "--max-items", str(config.max_items)])
        for url in urls:
            command.extend(["--url", url])
        env = _isolated_engine_environment(work)
        env.update({
            "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
            "USERPROFILE": str(work), "HOME": str(work),
            "LOCALAPPDATA": str(work), "APPDATA": str(work),
            "CRAWL4_AI_BASE_DIRECTORY": str(work),
            "PYTHONUNBUFFERED": "1",
        })
        return ProcessSpec(command, self.product_root, env=env, inherit_env=False, log_sink=log_sink)

    async def start(self, config, log_sink=None, *, output_directory: Path | None = None):
        if output_directory is None:
            raise EngineSelectionError("任务输出目录不可用。", "ENGINE_OUTPUT_UNAVAILABLE")
        async with self._start_lock:
            if any(self.manager.is_running(run.process) for run in self._runs.values()):
                raise CrawlerAlreadyRunningError("a public web task is already running")
            process = await self.manager.start(self._spec(config, output_directory, log_sink))
            run = CrawlerRun(uuid4().hex, process, RunStatus.RUNNING)
            self._runs[run.id] = run
            self._timeouts[run.id] = 30 + min(config.max_items, MAX_URLS) * (PAGE_TIMEOUT + 15)
            return run

    def _run(self, run_id: str) -> CrawlerRun:
        try:
            return self._runs[run_id]
        except KeyError:
            raise RunNotFoundError(run_id) from None

    async def wait(self, run_id: str):
        run = self._run(run_id)
        try:
            result = await asyncio.wait_for(asyncio.shield(self.manager.wait(run.process)), self._timeouts[run_id])
        except TimeoutError:
            self._timed_out.add(run_id)
            await self.manager.kill(run.process)
            result = await self.manager.wait(run.process)
        run.status = RunStatus.EXITED if result.success else RunStatus.FAILED
        return result

    async def stop(self, run_id: str):
        run = self._run(run_id)
        run.status = RunStatus.STOPPING
        await self.manager.terminate(run.process)
        try:
            await asyncio.wait_for(run.process.process.wait(), 5)
        except TimeoutError:
            await self.manager.kill(run.process)
        return await self.manager.wait(run.process)

    def forget_run(self, run_id: str) -> None:
        self._runs.pop(run_id, None)
        self._timeouts.pop(run_id, None)
        self._timed_out.discard(run_id)

    def map_outcome(self, run_id, config, parser, result) -> EngineOutcome:
        try:
            code = "WEB_TIMEOUT" if run_id in self._timed_out else parser.failure_code
            if code is None and (not result.success or not parser.complete):
                code = "WEB_ENGINE_FAILED"
            return EngineOutcome(CrawlerFailure(code, WEB_ERRORS[code]) if code else None)
        finally:
            self.forget_run(run_id)
