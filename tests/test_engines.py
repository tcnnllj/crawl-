from dataclasses import dataclass

import pytest

from backend.engine import (
    CrawlerGateway,
    EngineCatalogEntry,
    EngineHealth,
    EngineRegistry,
    EngineSelectionError,
)
from backend.contract import CrawlerRequest, build_command
from backend.runtime import RuntimeSpec


@dataclass
class FakeAdapter:
    engine_id: str
    supported: set[tuple[str, str]]
    health: EngineHealth = EngineHealth.HEALTHY
    engine_version: str = "test-build"
    adapter_version: str = "test"

    def __post_init__(self):
        self.catalog = EngineCatalogEntry(
            self.engine_id, self.engine_id, "test engine", f"test://{self.engine_id}"
        )

    def supports(self, platform: str, operation: str) -> bool:
        return (platform, operation) in self.supported

    def health_check(self) -> EngineHealth:
        return self.health

    async def start(self, config, log_sink=None):
        raise AssertionError("not used")

    async def wait(self, run_id):
        raise AssertionError("not used")

    async def stop(self, run_id):
        raise AssertionError("not used")


def test_registry_is_plural_deterministic_and_filters_health_capability_and_allowed_set(tmp_path):
    capability = {("xhs", "search")}
    registry = EngineRegistry([
        FakeAdapter("engine-b", capability),
        FakeAdapter("engine-a", capability),
        FakeAdapter("engine-bad", capability, EngineHealth.UNHEALTHY),
    ], state_path=tmp_path / "app.db")

    assert registry.select("xhs", "search").engine_id == "engine-a"
    assert registry.select("xhs", "search", ["engine-b"]).engine_id == "engine-b"
    with pytest.raises(EngineSelectionError):
        registry.select("xhs", "detail")

    registry.set_enabled("engine-a", False)
    restarted = EngineRegistry([FakeAdapter("engine-a", capability)], state_path=tmp_path / "app.db")
    assert not restarted.get("engine-a").enabled


def test_catalog_does_not_advertise_platform_operations_the_adapter_cannot_run():
    adapter = FakeAdapter("limited", {("xhs", "search")})
    registry = EngineRegistry([adapter])
    definition = registry.get("limited")
    assert definition.supports("xhs", "search")
    assert not definition.supports("xhs", "detail")


def test_development_gateway_uses_the_configured_result_root(tmp_path):
    engine_root = tmp_path / "engine"
    (engine_root / "libs").mkdir(parents=True)
    (engine_root / "main.py").write_text("# fake", encoding="utf-8")
    for name in ("douyin.js", "stealth.min.js", "zhihu.js"):
        (engine_root / "libs" / name).write_text("// fake", encoding="utf-8")
    result_root = tmp_path / "configured-results"

    class Resolver:
        def resolve(self):
            return RuntimeSpec(
                engine_root=engine_root, launcher="uv", env={}, packaged=False,
                data_root=tmp_path / "data", result_root=result_root,
                work_root=engine_root, browser_data_root=engine_root / "browser_data",
                stealth_script=engine_root / "libs" / "stealth.min.js",
            )

    spec = CrawlerGateway(None, Resolver())._spec(
        build_command(CrawlerRequest(platform="xhs", crawlerType="search", input="x"))
    )
    assert spec.argv[spec.argv.index("--save_data_path") + 1] == str(result_root)


def test_optional_engine_catalog_projects_the_current_release(tmp_path):
    from backend.engine import EngineLifecycleService, InstallationStatus, YT_DLP_PACKAGES
    from backend.runtime import ProcessManager

    registry = EngineRegistry(state_path=tmp_path / "registry.db")
    lifecycle = EngineLifecycleService(
        registry,
        tmp_path / "app.db",
        lambda: tmp_path / "engine-root",
        ProcessManager(),
        YT_DLP_PACKAGES,
    )

    catalog = lifecycle.catalog()
    assert [entry["engineId"] for entry in catalog] == ["yt-dlp"]
    entry = catalog[0]
    assert entry["currentVersion"] == "2026.08.19"
    assert [version["version"] for version in entry["versions"]] == ["2026.07.04", "2026.08.19"]

    definition = registry.get("yt-dlp")
    assert definition.installation_status is InstallationStatus.NOT_INSTALLED
    assert definition.enabled is False


def test_full_request_selection_prefers_public_engine_and_respects_required_features(tmp_path, monkeypatch):
    from backend.engine import YtDlpAdapter, YT_DLP_PACKAGES
    from backend.runtime import ProcessManager

    package = YT_DLP_PACKAGES[-1]
    public = YtDlpAdapter(ProcessManager(), package, tmp_path)
    monkeypatch.setattr(public, "health_check", lambda: EngineHealth.HEALTHY)
    registry = EngineRegistry([FakeAdapter("mediacrawler", {("bili", "detail")})])
    registry.register_catalog(package.catalog, package.capabilities, enabled=True)
    registry.register(public)
    request = CrawlerRequest(platform="bili", crawlerType="detail", input="BV1xx411c7mD")

    assert registry.select_for_request(request).engine_id == "yt-dlp"
    assert registry.select_for_request(request, ["mediacrawler"]).engine_id == "mediacrawler"
    comments = request.model_copy(update={"comments": True})
    assert registry.select_for_request(comments).engine_id == "mediacrawler"
    with pytest.raises(EngineSelectionError) as rejected:
        registry.select_for_request(comments, ["yt-dlp"])
    assert rejected.value.code == "ENGINE_CAPABILITY_UNSUPPORTED"


@pytest.mark.parametrize("options", [
    {"comments": True}, {"proxyMode": "system"}, {"saveOption": "csv"},
    {"browserMode": "existing"}, {"cookies": "session=private"},
])
def test_public_video_adapter_rejects_unsupported_request_before_start(tmp_path, options):
    from backend.engine import YtDlpAdapter, YT_DLP_PACKAGES
    from backend.runtime import ProcessManager

    adapter = YtDlpAdapter(ProcessManager(), YT_DLP_PACKAGES[-1], tmp_path)
    request = CrawlerRequest(platform="bili", crawlerType="detail", input="BV1xx411c7mD", **options)
    with pytest.raises(EngineSelectionError) as rejected:
        adapter.validate_request(request)
    assert rejected.value.code == "ENGINE_CAPABILITY_UNSUPPORTED"


def test_public_web_rejects_excess_urls_before_selection(tmp_path):
    from backend.runtime import ProcessManager
    from backend.web_crawl import Crawl4AIAdapter

    adapter = Crawl4AIAdapter(ProcessManager(), tmp_path)
    registry = EngineRegistry([adapter])
    registry.set_health(adapter.engine_id, EngineHealth.HEALTHY)
    request = CrawlerRequest(platform="web", crawlerType="detail", input="https://example.com", maxItems=1)
    request = request.model_copy(update={"input": "https://example.com\nhttps://www.python.org"})
    with pytest.raises(EngineSelectionError) as rejected:
        registry.select_for_request(request)
    assert rejected.value.code == "WEB_URL_LIMIT"
