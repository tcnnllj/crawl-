"""Process/site fixtures for collection_e2e; never imported by product code."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import sys
import types

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def control() -> dict:
    return json.loads(Path(os.environ["COLLECTION_E2E_CONTROL"]).read_text(encoding="utf-8"))


def backend(port: int) -> None:
    import uvicorn
    from backend.api import create_app, create_default_task_service
    from backend.runtime import ProcessSpec

    service = create_default_task_service()
    gateway = service.engine.gateway

    async def account(self, platform, log_sink=None, *, mode="login", **_kwargs):
        scenario = control().get("accountScenario", "normal") if os.environ.get("COLLECTION_E2E_CONTROL") else "failed-login"
        runtime = self.resolver.resolve()
        return await self.manager.start(ProcessSpec(
            argv=[sys.executable, str(Path(__file__).resolve()), scenario if scenario != "normal" else "session", "--platform", platform],
            cwd=ROOT, log_sink=log_sink, env={**runtime.env, "MEDIACRAWLER_ACCOUNT_MODE": mode},
        ))

    gateway.start_account = types.MethodType(account, gateway)
    if os.environ.get("COLLECTION_E2E_CONTROL"):
        adapter = service.engine_registry.adapter("mediacrawler")
        original_start = adapter.start

        async def media_start(self, config, log_sink=None, *, output_directory=None):
            gateway.fixture_output = output_directory
            return await original_start(config, log_sink, output_directory=output_directory)

        async def gateway_start(self, config, log_sink=None):
            runtime = self.resolver.resolve()
            return await self.manager.start(ProcessSpec(
                argv=[sys.executable, str(Path(__file__).resolve()), "session", "--platform", config.platform,
                      "--output", str(self.fixture_output)], cwd=ROOT, log_sink=log_sink,
                env={**runtime.env, "MEDIACRAWLER_ACCOUNT_MODE": "crawl"},
            ))

        adapter.start = types.MethodType(media_start, adapter)
        gateway.start = types.MethodType(gateway_start, gateway)
        # Keep the real web adapter, ProcessManager and worker CLI. Only the
        # worker entrypoint adds the exact controlled origin to URL policy.
        original_process_start = gateway.manager.start

        async def fixture_process_start(spec):
            from dataclasses import replace
            command = list(spec.argv)
            if "backend.crawl4ai_worker" in command and not control().get("productionPolicy", False):
                index = command.index("backend.crawl4ai_worker")
                command = [sys.executable, str(Path(__file__).resolve()), "web-worker", *command[index + 1:]]
                spec = replace(spec, argv=command, env={**(spec.env or {}), "COLLECTION_E2E_SITE": os.environ["COLLECTION_E2E_SITE"]})
            return await original_process_start(spec)

        gateway.manager.start = fixture_process_start
    app = create_app(task_service=service)
    from fastapi.middleware.cors import CORSMiddleware
    if os.environ.get("COLLECTION_E2E_UI"):
        app.add_middleware(CORSMiddleware, allow_origins=[os.environ["COLLECTION_E2E_UI"]],
                           allow_methods=["*"], allow_headers=["*"])
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, access_log=False))
    # Shutdown endpoint exits the isolated backend gracefully on Windows too.
    @app.post("/_fixture_shutdown")
    async def fixture_shutdown():
        server.should_exit = True
        return {"stopping": True}
    server.run()


def web_worker() -> None:
    from urllib.parse import urlsplit
    from backend import crawl4ai_worker as worker
    allowed = urlsplit(os.environ["COLLECTION_E2E_SITE"])
    original = worker.validate_address
    def narrow_fixture_address(address, host, port):
        if address == "127.0.0.1" and host == allowed.hostname and port == allowed.port:
            return
        original(address, host, port)
    worker.validate_address = narrow_fixture_address
    raise SystemExit(worker.main(sys.argv[2:]))


async def session(platform: str, output: str | None, fail_close=False) -> None:
    from playwright.async_api import async_playwright
    from backend.platforms import get_platform_adapter
    # Load only the managed-session helper. Importing the vendor `tools`
    # package otherwise pulls all platform-specific optional dependencies.
    import importlib.util
    source = ROOT / "vendor" / "mediacrawler" / "tools" / "managed_session.py"
    sys.path.insert(0, str(ROOT / "vendor" / "mediacrawler"))
    spec = importlib.util.spec_from_file_location("fixture_managed_session", source)
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    helper.config.PLATFORM = platform
    # Match product-managed CLI configuration; the fixture never attaches to
    # an existing browser, although that is an upstream config default.
    helper.config.CDP_CONNECT_EXISTING = False
    origin = os.environ["COLLECTION_E2E_SITE"]
    expected = os.environ["COLLECTION_E2E_CANARY"]
    mode = os.environ["MEDIACRAWLER_ACCOUNT_MODE"]
    profile = Path(helper.profile_directory(platform))
    profile.parent.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as playwright:
        context = await playwright.chromium.launch_persistent_context(str(profile), headless=True)
        if fail_close:
            normal_close = context.close
            async def failed_close():
                await normal_close()
                raise RuntimeError("fixture browser close failed")
            context.close = failed_close
        crawler = types.SimpleNamespace(browser_context=context, cdp_manager=None)
        async with helper.managed_session(crawler):
            await helper.restore_session(crawler)
            page = context.pages[0] if context.pages else await context.new_page()
            await page.goto(origin + "/account/" + platform)
            async def probe():
                cookies = await context.cookies(origin)
                cookie_ok = all(any(c["name"] == name and c["value"] == expected for c in cookies)
                                for name in ("session", "persistent_session"))
                storage_ok = await page.evaluate("localStorage.getItem('session')") == expected
                response = await page.request.get(origin + "/account-status/" + platform)
                return cookie_ok and storage_ok and (await response.json())["valid"]
            logged_in = await probe()
            if not logged_in:
                helper.require_interactive_login()
                await context.add_cookies([{"name": "session", "value": expected, "url": origin},
                                          {"name": "persistent_session", "value": expected, "url": origin,
                                           "expires": __import__("time").time() + 86400}])
                await page.evaluate("value => localStorage.setItem('session', value)", expected)
                await page.request.post(origin + "/login/" + platform)
            print(get_platform_adapter(platform).account_logged_in_markers[0], flush=True)
            if await helper.account_ready(crawler, probe):
                return
            if not await probe():
                helper.require_interactive_login()
            print("SESSION_REUSED persistent_and_session_state_verified profile=" + hashlib.sha256(str(profile).encode()).hexdigest(), flush=True)
            await asyncio.sleep(float(control().get("taskDelay", 0.1)))
            if output:
                destination = Path(output) / "engine-output"
                destination.mkdir(parents=True, exist_ok=True)
                row = {"note_id": Path(output).name, "title": "Persistent session collection",
                       "desc": "Controlled authenticated page collected using persisted browser state.",
                       "note_url": origin + "/account/" + platform, "task_id": Path(output).name}
                (destination / "records.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
                print(get_platform_adapter(platform).output_markers[0], flush=True)


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "web-worker":
        web_worker()
        return
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["backend", "failed-login", "unsaved-login", "close-failure", "session"])
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--platform", default="xhs")
    parser.add_argument("--output")
    args = parser.parse_args()
    if args.mode in {"failed-login", "unsaved-login"}:
        from backend.platforms import get_platform_adapter
        print(get_platform_adapter(args.platform).account_logged_in_markers[0], flush=True)
        # The process exits unsuccessfully after an optimistic upstream marker.
        # The old AccountService accepted this as saved authentication.
        raise SystemExit(17 if args.mode == "failed-login" else 0)
    if args.mode in {"session", "close-failure"}:
        asyncio.run(session(args.platform, args.output, fail_close=args.mode == "close-failure"))
        return
    backend(args.port)


if __name__ == "__main__":
    main()
