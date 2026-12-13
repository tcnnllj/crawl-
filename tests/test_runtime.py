import asyncio
import os
import sys
from pathlib import Path

import psutil
import pytest

from backend.contract import CrawlerRequest, build_command
from backend.engine import CrawlerAlreadyRunningError, CrawlerGateway, MediaCrawlerCliEngine
from backend.path_safety import PathSafetyError
from backend.runtime import ProcessManager, ProcessSpec, ProcessStartError, RuntimeResolutionError, RuntimeResolver, RuntimeSpec
from tests.test_results import make_directory_link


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


def test_oversized_log_line_does_not_break_process_wait():
    async def scenario():
        manager = ProcessManager()
        handle = await manager.start(ProcessSpec(
            [
                sys.executable,
                "-c",
                "import sys; sys.stdout.write('x' * 65515 + 'https://alice:synthetic-secret@example.com/')",
            ],
            Path.cwd(),
        ))
        result = await manager.wait(handle)

        assert result.success
        assert len(handle.stdout_buffer) == 1
        assert handle.stdout_buffer[0].text == "[oversized log line omitted] ... [truncated]"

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

    assert runtime.engine_root == Path(__file__).parents[1] / "vendor" / "mediacrawler"
    assert process_spec.cwd == runtime.engine_root
    assert process_spec.argv[process_spec.argv.index("--keywords") + 1] == dangerous

    monkeypatch.setenv("MEDIACRAWLER_ENGINE_ROOT", str(tmp_path / "missing"))
    with pytest.raises(RuntimeResolutionError):
        resolver.resolve()

    monkeypatch.setenv("MEDIACRAWLER_ENGINE_ROOT", str(runtime.engine_root))
    monkeypatch.setattr("backend.runtime.shutil.which", lambda _: None)
    with pytest.raises(RuntimeResolutionError, match="uv launcher"):
        resolver.resolve()


def test_packaged_runtime_uses_sidecar_and_writable_roots(monkeypatch, tmp_path):
    engine_root = tmp_path / "resources" / "engine"
    (engine_root / "libs").mkdir(parents=True)
    (engine_root / "runtime-manifest.json").write_text("{}", encoding="utf-8")
    for name in ("douyin.js", "stealth.min.js", "zhihu.js"):
        (engine_root / "libs" / name).write_text(f"// {name}", encoding="utf-8")
    launcher = tmp_path / "backend.exe"
    launcher.write_bytes(b"prototype")
    data_root = tmp_path / "local" / "data"
    monkeypatch.setenv("MEDIACRAWLER_RUNTIME_MODE", "packaged")
    monkeypatch.setenv("MEDIACRAWLER_ENGINE_ROOT", str(engine_root))
    monkeypatch.setenv("MEDIACRAWLER_DATA_ROOT", str(data_root))
    monkeypatch.setenv("MEDIACRAWLER_CRAWLER_EXECUTABLE", str(launcher))

    resolver = RuntimeResolver(tmp_path)
    runtime = resolver.resolve()
    process_spec = CrawlerGateway(ProcessManager(), resolver)._spec(
        build_command(CrawlerRequest(platform="xhs", crawlerType="search", input="packaged"))
    )

    assert runtime.packaged
    assert runtime.result_root == data_root / "results"
    assert runtime.browser_data_root == data_root / "browser_profiles" / "browser_data"
    assert process_spec.cwd == data_root / "browser_profiles"
    assert process_spec.argv[:2] == [str(launcher), "crawler"]
    assert process_spec.argv[process_spec.argv.index("--save_data_path") + 1] == str(
        data_root / "results"
    )
    assert (process_spec.cwd / "libs" / "stealth.min.js").read_text(
        encoding="utf-8"
    ) == "// stealth.min.js"


def test_packaged_gateway_rejects_reparse_work_root_before_copying_assets(tmp_path):
    engine_root = tmp_path / "engine"
    source_root = engine_root / "libs"
    source_root.mkdir(parents=True)
    (source_root / "stealth.min.js").write_text("asset", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    work_root = tmp_path / "work-root"
    make_directory_link(work_root, outside)

    class Resolver:
        def resolve(self):
            return RuntimeSpec(
                engine_root=engine_root,
                launcher=str(tmp_path / "backend.exe"),
                env={},
                packaged=True,
                data_root=tmp_path / "data",
                result_root=tmp_path / "results",
                work_root=work_root,
                browser_data_root=work_root / "browser_data",
                stealth_script=source_root / "stealth.min.js",
            )

    with pytest.raises(PathSafetyError):
        CrawlerGateway(ProcessManager(), Resolver())._spec(
            build_command(CrawlerRequest(platform="xhs", crawlerType="search", input="safe"))
        )

    assert not (outside / "libs").exists()


def test_start_failure_is_stable(tmp_path):
    async def scenario():
        with pytest.raises(ProcessStartError, match="working directory not found"):
            await ProcessManager().start(ProcessSpec(["missing"], tmp_path / "missing"))
        with pytest.raises(ProcessStartError, match="process could not start"):
            await ProcessManager().start(ProcessSpec(["definitely-missing-executable"], tmp_path))

    asyncio.run(scenario())


def test_signal_tree_never_reopens_a_numeric_pid(monkeypatch):
    def reopen(_pid):
        raise AssertionError("numeric PID was resolved after process start")

    monkeypatch.setattr("backend.runtime.psutil.Process", reopen)

    assert ProcessManager._signal_tree(424242, True, []) == ([], False)
