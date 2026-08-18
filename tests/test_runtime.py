import asyncio
import os
import sys
from pathlib import Path

import psutil
import pytest

from backend.contract import CrawlerRequest, build_command
from backend.engine import CrawlerAlreadyRunningError, CrawlerGateway, MediaCrawlerCliEngine
from backend.runtime import ProcessManager, ProcessSpec, ProcessStartError, RuntimeResolutionError, RuntimeResolver


FIXTURE = Path(__file__).parent / "fixtures" / "fake_process.py"


def spec(mode, *args):
    return ProcessSpec([sys.executable, str(FIXTURE), mode, *args], Path.cwd())


def test_normal_and_nonzero_exit_capture_separate_streams():
    async def scenario():
        manager = ProcessManager()
        ok = await manager.start(spec("ok"))
        ok_result = await manager.wait(ok)
        failed = await manager.start(spec("fail"))
        failed_result = await manager.wait(failed)

        assert ok_result.success and ok_result.exit_code == 0
        assert [line.text for line in ok.stdout_buffer] == ["hello"]
        assert [line.text for line in ok.stderr_buffer] == ["warning"]
        assert not failed_result.success and failed_result.exit_code == 2
        assert [line.text for line in failed.stderr_buffer] == ["fatal error"]

    asyncio.run(scenario())


def test_graceful_stop_and_forced_kill():
    async def scenario():
        manager = ProcessManager()
        gateway = CrawlerGateway(manager, RuntimeResolver())
        engine = MediaCrawlerCliEngine(gateway, graceful_timeout=0.1)
        gateway.start = lambda *_: manager.start(spec("sleep"))
        run = await engine.start(CrawlerRequest(platform="xhs", crawlerType="search", input="x"))
        result = await engine.stop(run.id)
        assert result.was_terminated and not result.was_killed

        run = await engine.start(CrawlerRequest(platform="xhs", crawlerType="search", input="x"))
        manager.terminate = lambda _: asyncio.sleep(0)
        result = await engine.stop(run.id)
        assert result.was_killed

    asyncio.run(scenario())


@pytest.mark.skipif(os.name != "nt", reason="Windows process-tree behavior")
def test_child_process_tree_is_cleaned_up():
    async def scenario():
        manager = ProcessManager()
        handle = await manager.start(spec("child"))
        while not handle.stdout_buffer:
            await asyncio.sleep(0.01)
        child_pid = int(handle.stdout_buffer[0].text)
        await manager.terminate(handle)
        await manager.wait(handle)
        assert not psutil.pid_exists(child_pid)

    asyncio.run(scenario())


def test_single_instance_ring_buffer_and_redaction():
    async def scenario():
        manager = ProcessManager(buffer_size=3)
        gateway = CrawlerGateway(manager, RuntimeResolver())
        engine = MediaCrawlerCliEngine(gateway)
        gateway.start = lambda *_: manager.start(spec("sleep"))
        run = await engine.start(CrawlerRequest(platform="xhs", crawlerType="search", input="x"))
        with pytest.raises(CrawlerAlreadyRunningError):
            await engine.start(CrawlerRequest(platform="xhs", crawlerType="search", input="y"))
        await engine.stop(run.id)

        handle = await manager.start(spec("spam", "--count", "5"))
        await manager.wait(handle)
        logs = [line.text for line in handle.logs]
        assert logs == ["line-3", "line-4", "Cookie: ***"]

    asyncio.run(scenario())


def test_runtime_resolution_working_directory_and_shell_safety(monkeypatch, tmp_path):
    resolver = RuntimeResolver()
    runtime = resolver.resolve()
    gateway = CrawlerGateway(ProcessManager(), resolver)
    dangerous = "abc & whoami"
    command = build_command(CrawlerRequest(platform="xhs", crawlerType="search", input=dangerous))
    process_spec = gateway._spec(command)

    assert runtime.engine_root == Path(__file__).parents[2] / "MediaCrawler-main"
    assert process_spec.cwd == runtime.engine_root
    assert process_spec.argv[process_spec.argv.index("--keywords") + 1] == dangerous

    monkeypatch.setenv("MEDIACRAWLER_ENGINE_ROOT", str(tmp_path / "missing"))
    with pytest.raises(RuntimeResolutionError):
        resolver.resolve()

    monkeypatch.setenv("MEDIACRAWLER_ENGINE_ROOT", str(runtime.engine_root))
    monkeypatch.setattr("backend.runtime.shutil.which", lambda _: None)
    with pytest.raises(RuntimeResolutionError, match="uv launcher"):
        resolver.resolve()


def test_start_failure_is_stable(tmp_path):
    async def scenario():
        with pytest.raises(ProcessStartError, match="working directory not found"):
            await ProcessManager().start(ProcessSpec(["missing"], tmp_path / "missing"))
        with pytest.raises(ProcessStartError, match="process could not start"):
            await ProcessManager().start(ProcessSpec(["definitely-missing-executable"], tmp_path))

    asyncio.run(scenario())
