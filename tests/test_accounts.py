import asyncio

import pytest
from fastapi.testclient import TestClient

from backend.account import AccountOperationError, AccountService, AccountStatus, SQLiteAccountRepository
from backend.api import create_app, create_default_account_service
from backend.engine import AccountProfileInUseError, CrawlerGateway
from backend.path_safety import PathSafetyError
from backend.runtime import LogLine, ProcessResult, RuntimeSpec
from backend.task_repository import SQLiteTaskRepository
from backend.task_service import TaskService
from tests.test_results import make_directory_link
from tests.test_tasks import FakeEngine, FakeRun


TOKEN = "account-test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


class FakeAccountEngine(FakeEngine):
    def __init__(self):
        super().__init__()
        self.resets = []
        self.cleared = []

    async def start_account(self, platform, log_sink=None, reset=False, *, mode="login"):
        run_id = f"run-{len(self.started)}"
        self.started.append(platform)
        self.resets.append(reset)
        self.active += 1
        loop = asyncio.get_running_loop()
        self.loops[run_id] = loop
        self.runs[run_id] = loop.create_future()
        self.logs[run_id] = []
        self.log_sinks[run_id] = log_sink
        return FakeRun(run_id, 2000 + len(self.started))

    async def clear_account_profile(self, platform):
        self.cleared.append(platform)
        return True


async def wait_account(service, platform, status, idle=True):
    for _ in range(200):
        session = service.get_session(platform)
        if session.status == status and (not idle or not service.is_busy):
            return session
        await asyncio.sleep(0.01)
    raise AssertionError(f"account stayed {service.get_session(platform).status}")


def make_account_service(tmp_path):
    task_repository = SQLiteTaskRepository(tmp_path / "app.db")
    engine = FakeAccountEngine()
    service = AccountService(SQLiteAccountRepository(task_repository.path), engine)
    service.LOGIN_SETTLE_SECONDS = 0.01
    return service, engine, task_repository


def test_real_markers_drive_session_state_and_persist_no_secrets(tmp_path):
    service, engine, repository = make_account_service(tmp_path)

    async def scenario():
        await service.verify("xhs")
        engine.emit(0, "ACCOUNT_LOGIN_REQUIRED")
        engine.finish(0)
        assert (await wait_account(service, "xhs", AccountStatus.LOGGED_OUT)).last_verified_at

        await service.login("xhs")
        engine.emit(1, "waiting for scan code login")
        await wait_account(service, "xhs", AccountStatus.WAITING_LOGIN, idle=False)
        engine.emit(1, "Login successful then wait")
        engine.emit(1, "MEDIACRAWLER_SESSION_SAVED")
        engine.finish(1)
        await wait_account(service, "xhs", AccountStatus.LOGGED_IN)

        await service.verify("xhs")
        engine.emit(2, "Cookie: super-secret")
        engine.emit(2, "ACCOUNT_LOGIN_REQUIRED")
        engine.finish(2)
        await wait_account(service, "xhs", AccountStatus.EXPIRED)
        await service.shutdown()

    asyncio.run(scenario())
    with repository._connect() as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == SQLiteTaskRepository.SCHEMA_VERSION
    assert b"super-secret" not in repository.path.read_bytes()
    restarted = AccountService(SQLiteAccountRepository(repository.path), FakeAccountEngine())
    assert restarted.get_session("xhs").status == AccountStatus.UNKNOWN
    assert restarted.get_session("xhs").last_verified_at is not None


def test_relogin_resets_profile_logout_clears_it_and_operations_are_global(tmp_path):
    service, engine, _ = make_account_service(tmp_path)

    async def scenario():
        await service.relogin("bili")
        assert engine.resets == [True]
        with pytest.raises(AccountOperationError, match="busy"):
            await service.verify("xhs")
        engine.emit(0, "Use cache login state get web interface successfull!")
        engine.emit(0, "MEDIACRAWLER_SESSION_SAVED")
        engine.finish(0)
        await wait_account(service, "bili", AccountStatus.LOGGED_IN)
        session = await service.logout("bili")
        assert session.status == AccountStatus.LOGGED_OUT
        assert engine.cleared == ["bili"]
        await service.shutdown()

    asyncio.run(scenario())


def test_login_waits_for_saved_session_and_successful_exit(tmp_path):
    service, engine, _ = make_account_service(tmp_path)
    service.LOGIN_SETTLE_SECONDS = 0.05

    async def scenario():
        await service.login("bili")
        engine.emit(0, "Use cache login state get web interface successfull!")
        await asyncio.sleep(0.01)
        assert service.is_busy and engine.active == 1
        engine.emit(0, "MEDIACRAWLER_SESSION_SAVED")
        engine.finish(0)
        await wait_account(service, "bili", AccountStatus.LOGGED_IN)
        assert engine.active == 0
        await service.shutdown()

    asyncio.run(scenario())


def test_authenticated_probe_rejects_nonzero_exit(tmp_path):
    service, engine, _ = make_account_service(tmp_path)

    async def scenario():
        await service.verify("ks")
        engine.emit(0, "[KuaiShouCrawler.get_creators_and_videos] Begin get kuaishou creators")
        engine.finish(0, exit_code=1)
        session = await wait_account(service, "ks", AccountStatus.ERROR)
        assert session.error_code == "ACCOUNT_PROCESS_FAILED"
        await service.shutdown()

    asyncio.run(scenario())


def test_account_api_is_authenticated_and_uses_stable_contract(tmp_path):
    accounts, account_engine, repository = make_account_service(tmp_path)
    task_service = TaskService(repository, FakeEngine(), tmp_path / "data")
    client = TestClient(create_app(task_service, TOKEN, account_service=accounts))

    with client:
        assert client.get("/api/accounts").status_code == 401
        sessions = client.get("/api/accounts", headers=AUTH).json()
        assert {item["platform"] for item in sessions} == {
            "xhs", "bili", "dy", "ks", "wb", "tieba", "zhihu"
        }
        assert "cookies" not in str(sessions).lower()
        assert client.get("/api/accounts/missing", headers=AUTH).status_code == 404
        started = client.post("/api/accounts/xhs/verify", headers=AUTH)
        assert started.status_code == 200 and started.json()["status"] == "verifying"
        busy = client.post("/api/accounts/bili/login", headers=AUTH)
        assert busy.status_code == 409 and busy.json()["error"]["code"] == "ACCOUNT_BUSY"
        task = client.post(
            "/api/tasks",
            headers=AUTH,
            json={"platform": "xhs", "crawlerType": "search", "input": "queued later"},
        ).json()
        task_busy = client.post(f"/api/tasks/{task['id']}/start", headers=AUTH)
        assert task_busy.status_code == 409
        assert task_busy.json()["error"]["code"] == "ACCOUNT_BUSY"

    assert account_engine.active == 0


def test_default_account_service_uses_the_registry_dispatcher(tmp_path):
    repository = SQLiteTaskRepository(tmp_path / "app.db")
    engine = FakeAccountEngine()
    task_service = TaskService(repository, engine, tmp_path / "data")
    service = create_default_account_service(task_service)

    async def scenario():
        assert service.engine is task_service.dispatcher
        await service.verify("xhs")
        engine.emit(0, "ACCOUNT_LOGIN_REQUIRED")
        engine.finish(0)
        await wait_account(service, "xhs", AccountStatus.LOGGED_OUT)
        await service.shutdown()

    asyncio.run(scenario())


def test_managed_profile_cleanup_is_exact_and_refuses_in_use(monkeypatch, tmp_path):
    engine_root = tmp_path / "engine"
    profile = engine_root / "browser_data" / "cdp_xhs_user_data_dir"
    profile.mkdir(parents=True)
    (profile / "session").write_text("local", encoding="utf-8")

    class Resolver:
        def resolve(self):
            return RuntimeSpec(
                engine_root=engine_root,
                launcher="uv",
                env={},
                packaged=False,
                data_root=tmp_path,
                result_root=engine_root / "data",
                work_root=engine_root,
                browser_data_root=engine_root / "browser_data",
                stealth_script=engine_root / "libs" / "stealth.min.js",
            )

    gateway = CrawlerGateway(None, Resolver())
    monkeypatch.setattr("backend.engine._profile_in_use", lambda _: False)
    assert gateway.clear_account_profile("xhs") is True
    assert not profile.exists() and engine_root.exists()

    profile.mkdir()
    monkeypatch.setattr("backend.engine._profile_in_use", lambda _: True)
    with pytest.raises(AccountProfileInUseError):
        gateway.clear_account_profile("xhs")
    assert profile.exists()


def test_managed_profile_cleanup_rejects_reparse_work_root(tmp_path):
    work_root = tmp_path / "work-root"
    outside = tmp_path / "outside"
    profile = outside / "browser_data" / "cdp_xhs_user_data_dir"
    profile.mkdir(parents=True)
    sentinel = profile / "keep.txt"
    sentinel.write_text("keep", encoding="utf-8")
    make_directory_link(work_root, outside)

    class Resolver:
        def resolve(self):
            return RuntimeSpec(
                engine_root=tmp_path / "engine",
                launcher="uv",
                env={},
                packaged=False,
                data_root=tmp_path / "data",
                result_root=tmp_path / "results",
                work_root=work_root,
                browser_data_root=work_root / "browser_data",
                stealth_script=tmp_path / "engine" / "libs" / "stealth.min.js",
            )

    with pytest.raises(PathSafetyError):
        CrawlerGateway(None, Resolver()).clear_account_profile("xhs")

    assert sentinel.is_file()
