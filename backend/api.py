from __future__ import annotations

import asyncio
import os
import secrets
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Literal

import uvicorn
from fastapi import Depends, FastAPI, Query, Request, WebSocket
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field
from starlette.websockets import WebSocketDisconnect

from .account import (
    AccountOperationError,
    AccountService,
    PlatformSession,
    SQLiteAccountRepository,
)
from .agent_runtime import AgentRequest, AgentResponse, AgentRuntime
from .credential_store import CredentialStore, create_credential_store
from .contract import CrawlerRequest
from .engine import (
    CrawlerGateway,
    EngineLifecycleError,
    EngineLifecycleService,
    EngineSelectionError,
    MediaCrawlerAdapter,
    MediaCrawlerCliEngine,
    EngineRegistry,
    trusted_optional_packages,
)
from .events import TaskEvent, TaskEventBroker, TaskEventType
from .path_safety import ensure_directory
from .platforms import get_platform_adapter, list_platforms
from .runtime import ProcessManager, RuntimeResolver
from .web_crawl import Crawl4AIAdapter
from .result import ResultError
from .result_repository import SQLiteResultRepository
from .evidence import EvidenceError, EvidenceMetadataMissing, EvidenceUnavailable
from .evidence_repository import SQLiteEvidenceRepository
from .result_service import ResultService
from .schema_manager import migrate
from .model_adapter import ModelAdapter, ModelConfig
from .model_settings import (
    ConnectionCreateInput,
    ConnectionCredentialInput,
    ConnectionUpdateInput,
    ModelConnectionResult,
    ModelConnectionResponse,
    ModelProfileInput,
    ModelProfileResponse,
    ModelSettingsError,
    ModelSettingsService,
)
from .model_catalog import ProviderPresetResponse
from .research import (
    MAX_RESEARCH_QUESTION_CHARS,
    ResearchAttempt,
    ResearchError,
    ResearchPhase,
    ResearchRun,
    ResearchService,
    ResearchState,
    SQLiteResearchRepository,
)
from .settings import SettingsError, SettingsService, SettingsUpdate
from .task import CrawlerTask, TaskStateError
from .task_repository import SQLiteTaskRepository, TaskNotFoundError
from .task_service import TaskBusyError, TaskService
from .tool_registry import ToolRegistry


MAX_LOG_LINES = 1000
bearer = HTTPBearer(auto_error=False)


class APIError(Exception):
    def __init__(self, status_code: int, code: str, message: str):
        self.status_code = status_code
        self.code = code
        self.message = message


class TaskCreateRequest(CrawlerRequest):
    allowed_engine_ids: list[str] | None = Field(default=None, alias="allowedEngineIds", max_length=32)

    def crawler_request(self) -> CrawlerRequest:
        data = self.model_dump(by_alias=True, exclude_unset=True)
        data.pop("allowedEngineIds", None)
        return CrawlerRequest.model_validate(data)


class EmptyLifecycleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TaskResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str
    platform: str
    platform_name: str = Field(alias="platformName")
    crawler_type: str = Field(alias="crawlerType")
    input: str
    status: str
    created_at: datetime = Field(alias="createdAt")
    started_at: datetime | None = Field(alias="startedAt")
    finished_at: datetime | None = Field(alias="finishedAt")
    output_directory: str = Field(alias="outputDirectory")
    pid: int | None
    exit_code: int | None = Field(alias="exitCode")
    error_code: str | None = Field(alias="errorCode")
    error_message: str | None = Field(alias="errorMessage")
    engine_id: str | None = Field(alias="engineId")
    engine_version: str | None = Field(alias="engineVersion")

    @classmethod
    def from_task(cls, task: CrawlerTask):
        return cls(
            id=task.id,
            platform=task.platform,
            platform_name=get_platform_adapter(task.platform).definition.display_name,
            crawler_type=task.crawler_type,
            input=task.input,
            status=task.status.value,
            created_at=task.created_at,
            started_at=task.started_at,
            finished_at=task.finished_at,
            output_directory=str(task.output_directory),
            pid=task.pid,
            exit_code=task.exit_code,
            error_code=task.error_code,
            error_message=task.error_message,
            engineId=task.engine_id,
            engineVersion=task.engine_version,
        )


class LogResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    task_id: str = Field(alias="taskId")
    lines: list[str]


class ResultDatasetResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str
    type: str
    format: str
    record_count: int = Field(alias="recordCount")
    parse_errors: int = Field(alias="parseErrors")
    evidence_status: str | None = Field(default=None, alias="evidenceStatus")
    evidence_versions: int = Field(default=0, alias="evidenceVersions")
    # N09-RF: the irreversible classification authority (legacy/managed).
    evidence_mode: str | None = Field(default=None, alias="evidenceMode")
    # Safe error code when the evidence metadata is corrupt/unavailable -
    # never a silent raw fallback.
    evidence_error_code: str | None = Field(default=None, alias="evidenceErrorCode")


class TaskResultResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str
    task_id: str = Field(alias="taskId")
    platform: str
    platform_name: str = Field(alias="platformName")
    crawler_type: str = Field(alias="crawlerType")
    task_status: str = Field(alias="taskStatus")
    status: str
    discovered_at: datetime = Field(alias="discoveredAt")
    error_message: str | None = Field(alias="errorMessage")
    record_count: int = Field(alias="recordCount")
    datasets: list[ResultDatasetResponse]

    @classmethod
    def from_result(cls, result):
        return cls(
            id=result.id,
            task_id=result.task_id,
            platform=result.platform,
            platform_name=get_platform_adapter(result.platform).definition.display_name,
            crawler_type=result.crawler_type,
            task_status=result.task_status,
            status=result.status.value,
            discovered_at=result.discovered_at,
            error_message=result.error_message,
            record_count=result.record_count,
            datasets=[ResultDatasetResponse(**dataset.__dict__) for dataset in result.datasets],
        )


class RecordPageResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    dataset_id: str = Field(alias="datasetId")
    offset: int
    limit: int
    total: int
    items: list[dict[str, Any]]
    # N09-RF: explicit evidence state for managed corruption - the API never
    # silently falls back to raw content.
    evidence_status: str | None = Field(default=None, alias="evidenceStatus")
    evidence_error_code: str | None = Field(default=None, alias="evidenceErrorCode")


class ExportRequest(BaseModel):
    format: Literal["json", "jsonl", "csv"] = "jsonl"


class CredentialRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    credential: str = Field(min_length=1, max_length=16_384, repr=False)


class AgentRunRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid", hide_input_in_errors=True)

    prompt: str = Field(min_length=1, max_length=1_000_000, repr=False)
    model_profile_id: str | None = Field(default=None, alias="modelProfileId", pattern=r"^[0-9a-f]{32}$")
    connection_id: str | None = Field(default=None, alias="connectionId", pattern=r"^[0-9a-f]{32}$")
    max_steps: int | None = Field(default=None, alias="maxSteps", ge=1, le=20, strict=True)
    timeout_seconds: float | None = Field(default=None, alias="timeoutSeconds", gt=0, le=600)


class AgentRunResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True, frozen=True)

    text: str
    status: str
    steps: int
    tool_calls_count: int = Field(alias="toolCallsCount")
    error_code: str | None = Field(alias="errorCode")
    model_error_code: str | None = Field(alias="modelErrorCode")

    @classmethod
    def from_agent_response(cls, response: AgentResponse) -> AgentRunResponse:
        return cls(
            text=response.text,
            status=response.status,
            steps=response.steps,
            toolCallsCount=response.tool_calls_count,
            errorCode=response.error_code,
            modelErrorCode=response.model_error_code,
        )


class ResearchCreateRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid", hide_input_in_errors=True)

    question: str = Field(min_length=1, max_length=MAX_RESEARCH_QUESTION_CHARS, repr=False)
    depth: Literal["standard", "deep"] = "standard"
    mode: Literal["legacy", "explicit"] = "legacy"
    connection_id: str | None = Field(default=None, alias="connectionId", pattern=r"^[0-9a-f]{32}$")
    idempotency_key: str = Field(alias="idempotencyKey", min_length=1, max_length=200, repr=False)
    allowed_engine_ids: list[str] | None = Field(default=None, alias="allowedEngineIds", max_length=32)


class ResearchCreateResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    research_id: str = Field(alias="researchId")
    state: str
    created_at: datetime = Field(alias="createdAt")


class ResearchActionRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid", hide_input_in_errors=True)

    idempotency_key: str | None = Field(default=None, alias="idempotencyKey", min_length=1, max_length=200)


class ResearchDatasetInput(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    task_id: str = Field(alias="taskId", min_length=1, max_length=128)
    dataset_id: str = Field(alias="datasetId", min_length=1, max_length=128)


class ResearchAnalysisRequest(ResearchActionRequest):
    datasets: list[ResearchDatasetInput] | None = Field(default=None, min_length=1, max_length=20)


class ResearchBindRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid", hide_input_in_errors=True)

    evidence_version_ids: list[str] = Field(alias="evidenceVersionIds", min_length=1, max_length=100)


class ResearchEmptyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class ResearchTaskSummaryResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    tasks_created: int = Field(alias="tasksCreated")
    tasks_queued: int = Field(alias="tasksQueued")
    tasks_running: int = Field(alias="tasksRunning")
    tasks_completed: int = Field(alias="tasksCompleted")
    tasks_failed: int = Field(alias="tasksFailed")


class ResearchOwnedTaskResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    task_id: str = Field(alias="taskId")
    platform: str
    crawler_type: str = Field(alias="crawlerType")
    status: str
    error_code: str | None = Field(alias="errorCode")


class ResearchAttemptResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    attempt_id: str = Field(alias="attemptId")
    ordinal: int
    status: str
    started_at: datetime | None = Field(alias="startedAt")
    finished_at: datetime | None = Field(alias="finishedAt")
    provider: str | None
    actual_model: str | None = Field(alias="actualModel")
    catalog_version: str | None = Field(alias="catalogVersion")
    route_role: str | None = Field(alias="routeRole")
    model_calls: int = Field(alias="modelCalls")
    tool_calls: int = Field(alias="toolCalls")
    collection_tasks: int = Field(alias="collectionTasks")
    completion_watermark: str | None = Field(alias="completionWatermark")
    error_code: str | None = Field(alias="errorCode")
    outcome_unknown: bool = Field(alias="outcomeUnknown")
    engine_id: str | None = Field(alias="engineId")
    engine_version: str | None = Field(alias="engineVersion")

    @classmethod
    def from_attempt(cls, attempt: ResearchAttempt):
        return cls(
            attemptId=attempt.id, ordinal=attempt.ordinal, status=attempt.status,
            startedAt=attempt.started_at, finishedAt=attempt.finished_at,
            provider=attempt.provider, actualModel=attempt.actual_model,
            catalogVersion=attempt.catalog_version, routeRole=attempt.route_role,
            modelCalls=attempt.model_calls, toolCalls=attempt.tool_calls,
            collectionTasks=attempt.collection_tasks,
            completionWatermark=attempt.completion_watermark, errorCode=attempt.error_code,
            outcomeUnknown=attempt.outcome_unknown,
            engineId=attempt.engine_id,
            engineVersion=attempt.engine_version,
        )


class ResearchResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    research_id: str = Field(alias="researchId")
    question: str
    depth: str
    mode: str = "legacy"
    state: str
    phase: str
    created_at: datetime = Field(alias="createdAt")
    updated_at: datetime = Field(alias="updatedAt")
    started_at: datetime | None = Field(alias="startedAt")
    finished_at: datetime | None = Field(alias="finishedAt")
    budget: dict[str, int]
    usage: dict[str, int]
    task_summary: ResearchTaskSummaryResponse = Field(alias="taskSummary")
    owned_tasks: list[ResearchOwnedTaskResponse] = Field(alias="ownedTasks")
    current_attempt: int = Field(alias="currentAttempt")
    resumable: bool
    cancellable: bool
    stop_reason: str | None = Field(alias="stopReason")
    error_code: str | None = Field(alias="errorCode")
    result_text: str | None = Field(alias="resultText")
    provider: str | None
    actual_model: str | None = Field(alias="actualModel")
    catalog_version: str | None = Field(alias="catalogVersion")
    route_role: str | None = Field(alias="routeRole")
    allowed_engine_ids: tuple[str, ...] | None = Field(alias="allowedEngineIds")
    attempts: list[ResearchAttemptResponse]


class ResearchListResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    items: list[ResearchResponse]
    limit: int
    offset: int
    total: int


class PlatformCapabilitiesResponse(BaseModel):
    search: bool
    detail: bool
    creator: bool
    comments: bool
    sub_comments: bool = Field(alias="subComments")
    media: bool


class PlatformDefaultsResponse(BaseModel):
    max_items: int = Field(alias="maxItems")
    comments: bool
    sub_comments: bool = Field(alias="subComments")
    headless: bool


class PlatformLimitsResponse(BaseModel):
    min_items: int = Field(alias="minItems")
    max_items: int = Field(alias="maxItems")


class PlatformResultResponse(BaseModel):
    datasets: list[str]
    formats: list[str]


class PlatformResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str
    name: str
    crawler_types: list[str] = Field(alias="crawlerTypes")
    login_methods: list[str] = Field(alias="loginMethods")
    browser_modes: list[str] = Field(alias="browserModes")
    inputs: dict[str, str]
    capabilities: PlatformCapabilitiesResponse
    defaults: PlatformDefaultsResponse
    limits: PlatformLimitsResponse
    result: PlatformResultResponse


class AccountResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    platform: str
    platform_name: str = Field(alias="platformName")
    profile_id: str = Field(alias="profileId")
    status: str
    last_verified_at: datetime | None = Field(alias="lastVerifiedAt")
    updated_at: datetime = Field(alias="updatedAt")
    error_code: str | None = Field(alias="errorCode")
    error_message: str | None = Field(alias="errorMessage")
    supports_logout: bool = Field(True, alias="supportsLogout")

    @classmethod
    def from_session(cls, session: PlatformSession):
        return cls(
            platform=session.platform,
            platform_name=get_platform_adapter(session.platform).definition.display_name,
            profile_id=session.profile_id,
            status=session.status.value,
            last_verified_at=session.last_verified_at,
            updated_at=session.updated_at,
            error_code=session.error_code,
            error_message=session.error_message,
        )


def create_default_task_service() -> TaskService:
    product_root = Path(__file__).resolve().parents[1]
    configured_data_root = Path(
        os.environ.get("MEDIACRAWLER_DATA_ROOT", product_root / "data")
    )
    data_root = ensure_directory(configured_data_root, configured_data_root, create=True)
    manager = ProcessManager()
    resolver = RuntimeResolver(product_root)
    result_root = ensure_directory(resolver.result_root, resolver.result_root, create=True)
    gateway = CrawlerGateway(manager, resolver)
    engine = MediaCrawlerCliEngine(gateway)
    # Single schema authority runs BEFORE any repository is constructed
    # (repositories are pure CRUD and never execute DDL).
    migrate(data_root / "app.db")
    task_repository = SQLiteTaskRepository(data_root / "app.db")
    registry = EngineRegistry(
        (MediaCrawlerAdapter(gateway, engine), Crawl4AIAdapter(manager, product_root)),
        state_path=task_repository.path,
    )
    # Optional executables stay beside the authoritative application database,
    # not inside the user-changeable task/result storage preference.
    engine_data_root = task_repository.path.parent
    lifecycle = EngineLifecycleService(
        registry,
        task_repository.path,
        lambda: engine_data_root,
        manager,
        trusted_optional_packages(),
    )
    result_service = ResultService(
        SQLiteResultRepository(task_repository.path),
        task_repository,
        resolver.engine_root,
        data_root,
        result_root=result_root,
        evidence_repository=SQLiteEvidenceRepository(task_repository.path),
    )
    service = TaskService(
        task_repository, engine, data_root, result_service=result_service, registry=registry
    )
    lifecycle.bind_task_service(service)
    lifecycle.restore()
    service.engine_lifecycle = lifecycle
    return service


def create_default_account_service(task_service: TaskService) -> AccountService:
    return AccountService(
        SQLiteAccountRepository(task_service.repository.path),
        task_service.dispatcher,
        lambda: bool(
            task_service.scheduler.active_task_id
            or task_service.repository.oldest_queued()
        ),
    )


def create_app(
    task_service: TaskService | None = None,
    token: str | None = None,
    shutdown_callback: Callable[[], None] | None = None,
    account_service: AccountService | None = None,
    settings_service: SettingsService | None = None,
    model_settings_service: ModelSettingsService | None = None,
    credential_store: CredentialStore | None = None,
    model_adapter_factory: Callable[[ModelConfig], Any] | None = None,
) -> FastAPI:
    service = task_service or create_default_task_service()
    accounts = account_service or create_default_account_service(service)
    store = (
        model_settings_service.credential_store
        if model_settings_service is not None
        else credential_store or create_credential_store()
    )
    settings = settings_service or SettingsService(
        service.repository.path,
        service,
        accounts,
        getattr(getattr(service.engine, "gateway", None), "resolver", None),
    )
    service.set_busy_check(lambda: bool(accounts.is_busy))
    service.set_defaults_resolver(settings.apply_task_defaults)
    model_settings = model_settings_service or ModelSettingsService(
        service.repository.path,
        store,
        settings,
        model_adapter_factory or ModelAdapter,
    )
    api_token = token or os.environ.get("MEDIACRAWLER_API_TOKEN") or secrets.token_urlsafe(32)
    broker = TaskEventBroker()
    agent_run_lock = asyncio.Lock()
    research = ResearchService(
        SQLiteResearchRepository(service.repository.path), service, model_settings, agent_run_lock
    )
    settings.set_research_service(research)

    def publish(event_type: str, task_id: str, timestamp: datetime, data: dict) -> None:
        if event_type == "FAILED" and data.get("errorCode") in {"ACCOUNT_LOGIN_REQUIRED", "AUTH_REQUIRED", "AUTH_EXPIRED"}:
            accounts.observe_login_required(service.repository.get(task_id).platform)
        broker.publish(TaskEvent(TaskEventType(event_type), task_id, timestamp, data))

    service.set_event_sink(publish)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await service.startup()
        await research.startup()
        yield
        await research.shutdown()
        await accounts.shutdown()
        await service.shutdown()

    app = FastAPI(title="MediaCrawler Desktop API", version="1.0.0", lifespan=lifespan)
    app.state.task_service = service
    app.state.account_service = accounts
    app.state.settings_service = settings
    app.state.model_settings_service = model_settings
    app.state.research_service = research
    app.state.credential_store = store
    app.state.event_broker = broker
    app.state.api_token = api_token
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:1420",
            "http://127.0.0.1:1420",
            "http://tauri.localhost",
            "tauri://localhost",
        ],
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
    )

    @app.exception_handler(APIError)
    async def api_error_handler(_request: Request, exc: APIError):
        return JSONResponse(
            {"error": {"code": exc.code, "message": exc.message}},
            status_code=exc.status_code,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(_request: Request, exc: RequestValidationError):
        unsupported = any(error.get("type") == "unsupported_capability" for error in exc.errors())
        return JSONResponse(
            {"error": {
                "code": "UNSUPPORTED_CAPABILITY" if unsupported else "INVALID_INPUT",
                "message": "Requested capability is not supported." if unsupported else "Invalid request.",
            }},
            status_code=400,
        )

    @app.exception_handler(TaskNotFoundError)
    async def not_found_handler(_request: Request, _exc: TaskNotFoundError):
        return JSONResponse(
            {"error": {"code": "TASK_NOT_FOUND", "message": "Task not found."}},
            status_code=404,
        )

    @app.exception_handler(TaskStateError)
    async def state_error_handler(_request: Request, _exc: TaskStateError):
        return JSONResponse(
            {"error": {"code": "INVALID_TASK_STATE", "message": "Invalid task state."}},
            status_code=409,
        )

    @app.exception_handler(TaskBusyError)
    async def task_busy_handler(_request: Request, exc: TaskBusyError):
        return JSONResponse(
            {"error": {"code": exc.code, "message": str(exc)}},
            status_code=409,
        )

    @app.exception_handler(EngineSelectionError)
    async def engine_selection_handler(_request: Request, exc: EngineSelectionError):
        return JSONResponse(
            {"error": {"code": exc.code, "message": str(exc)}}, status_code=409
        )

    @app.exception_handler(EngineLifecycleError)
    async def engine_lifecycle_handler(_request: Request, exc: EngineLifecycleError):
        return JSONResponse(
            {"error": {"code": exc.code, "message": str(exc)}}, status_code=exc.status_code
        )

    @app.exception_handler(ResultError)
    async def result_error_handler(_request: Request, exc: ResultError):
        status = {
            "RESULT_NOT_FOUND": 404,
            "RESULT_FILE_MISSING": 410,
            "RESULT_PARSE_ERROR": 422,
            "RESULT_EXPORT_FAILED": 500,
            "RESULT_DISCOVERY_FAILED": 500,
        }.get(exc.code, 500)
        return JSONResponse({"error": {"code": exc.code, "message": str(exc)}}, status_code=status)

    @app.exception_handler(EvidenceError)
    async def evidence_error_handler(_request: Request, exc: EvidenceError):
        return JSONResponse({"error": {"code": exc.code, "message": "Managed evidence is unavailable or inconsistent."}}, status_code=409)

    @app.exception_handler(AccountOperationError)
    async def account_error_handler(_request: Request, exc: AccountOperationError):
        return JSONResponse(
            {"error": {"code": exc.code, "message": str(exc)}},
            status_code=exc.status_code,
        )

    @app.exception_handler(SettingsError)
    async def settings_error_handler(_request: Request, exc: SettingsError):
        return JSONResponse(
            {"error": {"code": exc.code, "message": str(exc)}},
            status_code=exc.status_code,
        )

    @app.exception_handler(ModelSettingsError)
    async def model_settings_error_handler(_request: Request, exc: ModelSettingsError):
        return JSONResponse(
            {"error": {"code": exc.code, "message": str(exc)}},
            status_code=exc.status_code,
        )

    @app.exception_handler(ResearchError)
    async def research_error_handler(_request: Request, exc: ResearchError):
        status = {
            "RESEARCH_NOT_FOUND": 404,
            "RESEARCH_ALLOWED_ENGINES_EMPTY": 400,
            "RESEARCH_ENGINE_UNKNOWN": 400,
            "RESEARCH_ENGINES_UNAVAILABLE": 409,
            "RESEARCH_ENGINE_SNAPSHOT_MISSING": 409,
            "RESEARCH_IDEMPOTENCY_CONFLICT": 409,
            "RESEARCH_INVALID_STATE": 409,
            "RESEARCH_BUDGET_REACHED": 409,
            "RESEARCH_CONNECTION_UNAVAILABLE": 409,
            "RESEARCH_WORKER_DEGRADED": 503,
            "RESEARCH_ACTIVE": 409,
            "RESEARCH_MODE_INVALID": 409,
            "RESEARCH_MODE_MISMATCH": 409,
            "RESEARCH_COLLECTION_ACTIVE": 409,
            "RESEARCH_DATASET_INVALID": 400,
            "RESEARCH_DATASET_EMPTY": 409,
            "RESEARCH_EVIDENCE_INVALID": 400,
            "RESEARCH_EVIDENCE_OWNERSHIP": 409,
            "RESEARCH_EVIDENCE_REQUIRED": 409,
            "RESEARCH_INPUT_FROZEN": 409,
            "RESEARCH_INVALID_REQUEST": 400,
            "RESEARCH_MODEL_RUN_NOT_FOUND": 404,
            "RESEARCH_PLAN_EXISTS": 409,
            "RESEARCH_PLAN_REQUIRED": 409,
        }.get(exc.code, 500)
        messages = {
            "RESEARCH_NOT_FOUND": "Research not found.",
            "RESEARCH_ALLOWED_ENGINES_EMPTY": "Allowed engine selection cannot be empty.",
            "RESEARCH_ENGINE_UNKNOWN": "Selected engine is not in the trusted registry.",
            "RESEARCH_ENGINES_UNAVAILABLE": "No eligible engines are available for a new Research.",
            "RESEARCH_ENGINE_SNAPSHOT_MISSING": "Historical Research has no frozen engine snapshot; create a new Research.",
            "RESEARCH_IDEMPOTENCY_CONFLICT": "Idempotency key was used for a different request.",
            "RESEARCH_INVALID_STATE": "Research cannot perform that action in its current state.",
            "RESEARCH_BUDGET_REACHED": "Research budget was reached.",
            "RESEARCH_CONNECTION_UNAVAILABLE": "Research connection is unavailable; update it and resume again.",
            "RESEARCH_WORKER_DEGRADED": "Research worker is unavailable.",
        }
        return JSONResponse(
            {"error": {"code": exc.code, "message": messages.get(exc.code, "Research request failed.")}},
            status_code=status,
        )

    @app.exception_handler(Exception)
    async def internal_error_handler(_request: Request, _exc: Exception):
        return JSONResponse(
            {"error": {"code": "INTERNAL_ERROR", "message": "Internal server error."}},
            status_code=500,
        )

    def require_token(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)) -> None:
        if not credentials or not secrets.compare_digest(credentials.credentials, api_token):
            raise APIError(401, "UNAUTHORIZED", "Authentication required.")

    @app.get("/api/health")
    async def health():
        return {
            "status": "ok",
            "service": "mediacrawler-desktop",
            "apiVersion": "1",
            "scheduler": "running" if service.scheduler.is_running else "stopped",
            "schedulerHealth": service.scheduler.health,
            "researchWorkerHealth": research.health,
            "activeTaskId": service.scheduler.active_task_id,
        }

    @app.get(
        "/api/platforms",
        response_model=list[PlatformResponse],
        dependencies=[Depends(require_token)],
    )
    async def platforms():
        return [definition.as_dict() for definition in list_platforms()]

    @app.get("/api/engines", dependencies=[Depends(require_token)])
    async def engines():
        definitions = sorted(
            service.engine_registry.definitions(), key=lambda item: item.engine_id
        )
        for item in definitions:
            if item.installation_status.value == "installed" and (
                item.health.value == "unknown" or item.catalog.installation_type == "optional"
            ):
                service.engine_registry.refresh_health(item.engine_id)
        return [item.as_dict() for item in definitions]

    def engine_lifecycle() -> EngineLifecycleService:
        lifecycle = getattr(service, "engine_lifecycle", None)
        if lifecycle is None:
            raise APIError(503, "ENGINE_LIFECYCLE_UNAVAILABLE", "Engine lifecycle is unavailable.")
        return lifecycle

    @app.get("/api/engine-catalog", dependencies=[Depends(require_token)])
    async def engine_catalog():
        return engine_lifecycle().catalog()

    @app.post("/api/engines/{engine_id}/install", dependencies=[Depends(require_token)])
    async def install_engine(engine_id: str, _request: EmptyLifecycleRequest):
        return (await engine_lifecycle().install(engine_id)).as_dict()

    @app.post("/api/engines/{engine_id}/update", dependencies=[Depends(require_token)])
    async def update_engine(engine_id: str, _request: EmptyLifecycleRequest):
        return (await engine_lifecycle().update(engine_id)).as_dict()

    @app.post("/api/engines/{engine_id}/uninstall", dependencies=[Depends(require_token)])
    async def uninstall_engine(engine_id: str, _request: EmptyLifecycleRequest):
        return (await engine_lifecycle().uninstall(engine_id)).as_dict()

    @app.post("/api/engines/{engine_id}/enable", dependencies=[Depends(require_token)])
    async def enable_engine(engine_id: str, _request: EmptyLifecycleRequest):
        return (await engine_lifecycle().set_enabled(engine_id, True)).as_dict()

    @app.post("/api/engines/{engine_id}/disable", dependencies=[Depends(require_token)])
    async def disable_engine(engine_id: str, _request: EmptyLifecycleRequest):
        return (await engine_lifecycle().set_enabled(engine_id, False)).as_dict()

    @app.get("/api/settings", dependencies=[Depends(require_token)])
    async def get_settings():
        return settings.response()

    @app.put("/api/settings", dependencies=[Depends(require_token)])
    async def update_settings(request: SettingsUpdate):
        return settings.response(settings.update(request))

    @app.get(
        "/api/ai/providers",
        response_model=list[ProviderPresetResponse],
        dependencies=[Depends(require_token)],
    )
    async def list_ai_providers():
        return model_settings.list_provider_presets()

    @app.get(
        "/api/ai/connections",
        response_model=list[ModelConnectionResponse],
        dependencies=[Depends(require_token)],
    )
    async def list_ai_connections():
        return model_settings.list_connections()

    @app.post(
        "/api/ai/connections",
        response_model=ModelConnectionResponse,
        dependencies=[Depends(require_token)],
    )
    async def create_ai_connection(request: ConnectionCreateInput):
        return model_settings.create_connection(request)

    @app.put(
        "/api/ai/connections/{connection_id}",
        response_model=ModelConnectionResponse,
        dependencies=[Depends(require_token)],
    )
    async def update_ai_connection(connection_id: str, request: ConnectionUpdateInput):
        return model_settings.update_connection(connection_id, request)

    @app.delete("/api/ai/connections/{connection_id}", dependencies=[Depends(require_token)], status_code=204)
    async def delete_ai_connection(connection_id: str):
        model_settings.delete_profile(connection_id)

    @app.put(
        "/api/ai/connections/{connection_id}/credential",
        dependencies=[Depends(require_token)],
    )
    async def set_ai_connection_credential(connection_id: str, request: ConnectionCredentialInput):
        model_settings.set_credential(connection_id, request.credential)
        return {"credentialPresent": True}

    @app.delete(
        "/api/ai/connections/{connection_id}/credential",
        dependencies=[Depends(require_token)],
    )
    async def delete_ai_connection_credential(connection_id: str):
        model_settings.delete_credential(connection_id)
        return {"credentialPresent": False}

    @app.post(
        "/api/ai/connections/{connection_id}/test",
        response_model=ModelConnectionResult,
        dependencies=[Depends(require_token)],
    )
    async def test_ai_connection(connection_id: str):
        return await model_settings.test_connection(connection_id)

    @app.get(
        "/api/ai/models",
        response_model=list[ModelProfileResponse],
        dependencies=[Depends(require_token)],
    )
    async def list_model_profiles():
        return model_settings.list_profiles()

    @app.get(
        "/api/ai/models/{profile_id}",
        response_model=ModelProfileResponse,
        dependencies=[Depends(require_token)],
    )
    async def get_model_profile(profile_id: str):
        return model_settings.get_profile_response(profile_id)

    @app.post(
        "/api/ai/models",
        response_model=ModelProfileResponse,
        dependencies=[Depends(require_token)],
    )
    async def create_model_profile(request: ModelProfileInput):
        return model_settings.create_profile(request)

    @app.put(
        "/api/ai/models/{profile_id}",
        response_model=ModelProfileResponse,
        dependencies=[Depends(require_token)],
    )
    async def update_model_profile(profile_id: str, request: ModelProfileInput):
        return model_settings.update_profile(profile_id, request)

    @app.delete("/api/ai/models/{profile_id}", dependencies=[Depends(require_token)], status_code=204)
    async def delete_model_profile(profile_id: str):
        model_settings.delete_profile(profile_id)

    @app.put("/api/ai/models/{profile_id}/credential", dependencies=[Depends(require_token)])
    async def set_model_credential(profile_id: str, request: CredentialRequest):
        model_settings.set_credential(profile_id, request.credential)
        return {"credentialPresent": True}

    @app.delete("/api/ai/models/{profile_id}/credential", dependencies=[Depends(require_token)])
    async def delete_model_credential(profile_id: str):
        model_settings.delete_credential(profile_id)
        return {"credentialPresent": False}

    @app.post(
        "/api/ai/models/{profile_id}/test",
        response_model=ModelConnectionResult,
        dependencies=[Depends(require_token)],
    )
    async def test_model_profile(profile_id: str):
        return await model_settings.test_connection(profile_id)

    async def research_response(run: ResearchRun) -> ResearchResponse:
        tasks = await research.owned_tasks(run.id)
        statuses = [task.status.value for task in tasks]
        summary = ResearchTaskSummaryResponse(
            tasksCreated=len(tasks),
            tasksQueued=sum(status in {"pending", "queued", "starting", "waiting_login"} for status in statuses),
            tasksRunning=sum(status in {"running", "stopping"} for status in statuses),
            tasksCompleted=sum(status == "completed" for status in statuses),
            tasksFailed=sum(status in {"failed", "cancelled"} for status in statuses),
        )
        return ResearchResponse(
            researchId=run.id, question=run.question, depth=run.depth, state=run.state.value,
            mode=run.mode,
            phase=run.phase.value, createdAt=run.created_at, updatedAt=run.updated_at,
            startedAt=run.started_at, finishedAt=run.finished_at,
            budget=run.budget.model_dump(by_alias=True), usage=run.usage.model_dump(by_alias=True),
            taskSummary=summary,
            ownedTasks=[ResearchOwnedTaskResponse(
                taskId=task.id, platform=task.platform, crawlerType=task.crawler_type,
                status=task.status.value, errorCode=task.error_code,
            ) for task in tasks],
            currentAttempt=run.current_attempt,
            resumable=run.resumable and run.allowed_engine_ids is not None,
            cancellable=run.state not in {
                ResearchState.COMPLETED, ResearchState.PARTIAL, ResearchState.FAILED,
                ResearchState.CANCELLED,
            },
            stopReason=run.stop_reason, errorCode=run.error_code, resultText=run.result_text,
            provider=run.provider, actualModel=run.actual_model, catalogVersion=run.catalog_version,
            routeRole=run.route_role,
            allowedEngineIds=run.allowed_engine_ids,
            attempts=[ResearchAttemptResponse.from_attempt(item) for item in research.attempts(run.id)],
        )

    @app.post(
        "/api/research",
        response_model=ResearchCreateResponse,
        status_code=202,
        dependencies=[Depends(require_token)],
    )
    async def create_research(request: ResearchCreateRequest):
        connection_id = request.connection_id or model_settings.default_profile_id()
        if not connection_id:
            raise ModelSettingsError("AI_CONNECTION_REQUIRED")
        run, _created = research.create(
            request.question, request.depth, connection_id, request.idempotency_key,
            request.allowed_engine_ids, mode=request.mode,
        )
        return ResearchCreateResponse(
            researchId=run.id, state=run.state.value, createdAt=run.created_at
        )

    @app.get(
        "/api/research",
        response_model=ResearchListResponse,
        dependencies=[Depends(require_token)],
    )
    async def list_research(
        limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0)
    ):
        runs = research.list(limit, offset)
        return ResearchListResponse(
            items=[await research_response(run) for run in runs],
            limit=limit, offset=offset, total=research.repository.count(),
        )

    @app.get(
        "/api/research/{research_id}",
        response_model=ResearchResponse,
        dependencies=[Depends(require_token)],
    )
    async def get_research(research_id: str):
        return await research_response(research.get(research_id))

    @app.post(
        "/api/research/{research_id}/cancel",
        response_model=ResearchResponse,
        dependencies=[Depends(require_token)],
    )
    async def cancel_research(research_id: str):
        return await research_response(await research.cancel(research_id))

    @app.post(
        "/api/research/{research_id}/resume",
        response_model=ResearchResponse,
        dependencies=[Depends(require_token)],
    )
    async def resume_research(research_id: str):
        return await research_response(research.resume(research_id))

    @app.get("/api/research/{research_id}/kernel", dependencies=[Depends(require_token)])
    async def get_research_kernel(research_id: str):
        return research.kernel_detail(research_id)

    @app.post("/api/research/{research_id}/plan", dependencies=[Depends(require_token)])
    async def plan_research(research_id: str, request: ResearchActionRequest):
        return await research.plan_explicit(research_id, request.idempotency_key)

    @app.post("/api/research/{research_id}/collect", dependencies=[Depends(require_token)])
    async def collect_research(research_id: str, request: ResearchEmptyRequest):
        return await research.collect_explicit(research_id)

    @app.post("/api/research/{research_id}/bind", dependencies=[Depends(require_token)])
    async def bind_research(research_id: str, request: ResearchBindRequest):
        return research.bind_explicit(research_id, request.evidence_version_ids)

    @app.post("/api/research/{research_id}/analyze", dependencies=[Depends(require_token)])
    async def analyze_research(research_id: str, request: ResearchAnalysisRequest):
        datasets = [item.model_dump(by_alias=True) for item in request.datasets] if request.datasets else None
        return await research.analyze_explicit(research_id, request.idempotency_key, datasets=datasets)

    @app.post(
        "/api/ai/agent/run",
        response_model=AgentRunResponse,
        dependencies=[Depends(require_token)],
    )
    async def run_agent(request: AgentRunRequest):
        if agent_run_lock.locked():
            raise APIError(409, "AGENT_BUSY", "Another AI request is already running.")
        async with agent_run_lock:
            connection_id = request.connection_id or request.model_profile_id
            config = (
                model_settings.resolve_model_config(connection_id)
                if connection_id
                else model_settings.resolve_default_model_config()
            )
            runtime_request: dict[str, Any] = {"prompt": request.prompt}
            if request.max_steps is not None:
                runtime_request["max_steps"] = request.max_steps
            if request.timeout_seconds is not None:
                runtime_request["timeout_seconds"] = request.timeout_seconds
            # A per-run registry prevents one profile's adapter binding from crossing into another run.
            runtime = AgentRuntime(
                model_settings.make_model_adapter(config),
                ToolRegistry(service, service.result_service),
            )
            return AgentRunResponse.from_agent_response(await runtime.run(AgentRequest(**runtime_request)))

    @app.post("/api/data/clear", dependencies=[Depends(require_token)])
    async def clear_data():
        return settings.clear_data()

    def credential_store_available() -> bool:
        try:
            return model_settings.credential_store.is_available()
        except Exception:
            return False

    @app.get("/api/diagnostics", dependencies=[Depends(require_token)])
    async def diagnostics():
        return settings.diagnostics(credential_store_available())

    @app.post("/api/diagnostics/report", dependencies=[Depends(require_token)])
    async def diagnostics_report():
        return settings.report(credential_store_available())

    @app.get(
        "/api/accounts",
        response_model=list[AccountResponse],
        dependencies=[Depends(require_token)],
    )
    async def list_accounts():
        return [AccountResponse.from_session(session) for session in accounts.list_sessions()]

    @app.get(
        "/api/accounts/{platform}",
        response_model=AccountResponse,
        dependencies=[Depends(require_token)],
    )
    async def get_account(platform: str):
        return AccountResponse.from_session(accounts.get_session(platform))

    @app.post(
        "/api/accounts/{platform}/verify",
        response_model=AccountResponse,
        dependencies=[Depends(require_token)],
    )
    async def verify_account(platform: str):
        return AccountResponse.from_session(await accounts.verify(platform))

    @app.post(
        "/api/accounts/{platform}/login",
        response_model=AccountResponse,
        dependencies=[Depends(require_token)],
    )
    async def login_account(platform: str):
        return AccountResponse.from_session(await accounts.login(platform))

    @app.post(
        "/api/accounts/{platform}/relogin",
        response_model=AccountResponse,
        dependencies=[Depends(require_token)],
    )
    async def relogin_account(platform: str):
        return AccountResponse.from_session(await accounts.relogin(platform))

    @app.post(
        "/api/accounts/{platform}/logout",
        response_model=AccountResponse,
        dependencies=[Depends(require_token)],
    )
    async def logout_account(platform: str):
        return AccountResponse.from_session(await accounts.logout(platform))

    @app.post("/api/shutdown", dependencies=[Depends(require_token)], status_code=202)
    async def shutdown_backend():
        if shutdown_callback is None:
            raise APIError(503, "SHUTDOWN_UNAVAILABLE", "Shutdown is managed by the host process.")
        asyncio.get_running_loop().call_soon(shutdown_callback)
        return {"status": "stopping"}

    @app.post("/api/tasks", response_model=TaskResponse, dependencies=[Depends(require_token)])
    async def create_task(request: TaskCreateRequest):
        return TaskResponse.from_task(await service.create_task(
            request.crawler_request(), allowed_engine_ids=request.allowed_engine_ids
        ))

    @app.get("/api/tasks", response_model=list[TaskResponse], dependencies=[Depends(require_token)])
    async def list_tasks():
        return [TaskResponse.from_task(task) for task in reversed(await service.list_tasks())]

    @app.get("/api/tasks/{task_id}", response_model=TaskResponse, dependencies=[Depends(require_token)])
    async def get_task(task_id: str):
        return TaskResponse.from_task(await service.get_task(task_id))

    @app.post("/api/tasks/{task_id}/start", response_model=TaskResponse, dependencies=[Depends(require_token)])
    async def start_task(task_id: str):
        try:
            return TaskResponse.from_task(await service.start_task(task_id))
        except (TaskNotFoundError, TaskStateError, TaskBusyError):
            raise
        except Exception as exc:
            raise APIError(500, "TASK_START_FAILED", "Task could not start.") from exc

    @app.post("/api/tasks/{task_id}/stop", response_model=TaskResponse, dependencies=[Depends(require_token)])
    async def stop_task(task_id: str):
        try:
            return TaskResponse.from_task(await service.stop_task(task_id))
        except TaskNotFoundError:
            raise
        except Exception as exc:
            raise APIError(500, "TASK_STOP_FAILED", "Task could not stop.") from exc

    @app.get("/api/tasks/{task_id}/logs", response_model=LogResponse, dependencies=[Depends(require_token)])
    async def task_logs(task_id: str, limit: int = Query(200, ge=1, le=MAX_LOG_LINES)):
        return LogResponse(task_id=task_id, lines=await service.get_logs(task_id, limit))

    def result_service() -> ResultService:
        if not service.result_service:
            raise APIError(503, "RESULT_DISCOVERY_FAILED", "Result service is unavailable.")
        return service.result_service

    def with_evidence(result: TaskResult, response: TaskResultResponse) -> TaskResultResponse:
        for dataset in response.datasets:
            file = next(
                (candidate for candidate in result.files if candidate.id == dataset.id), None
            )
            dataset.evidence_mode = file.evidence_mode if file else None
            if file is None:
                dataset.evidence_status = "legacy_unverifiable"
                continue
            try:
                status, versions = result_service().evidence_dataset_summary(result.task_id, file)
                marker = result_service().evidence_repository.get_dataset_marker(file.id)
            except EvidenceUnavailable:
                dataset.evidence_status = "unverifiable"
                dataset.evidence_error_code = "EVIDENCE_UNAVAILABLE"
                continue
            except EvidenceMetadataMissing as exc:
                dataset.evidence_status = "unverifiable"
                dataset.evidence_error_code = exc.code
                continue
            except Exception:
                # A managed metadata failure must be explicit.  Leaving a
                # previous/default state here could make an ambiguous v15
                # migration appear healthy in the Result list.
                dataset.evidence_status = "unverifiable"
                dataset.evidence_error_code = "EVIDENCE_UNAVAILABLE"
                continue
            dataset.evidence_status = status
            dataset.evidence_versions = versions
            dataset.evidence_error_code = marker.get("error_code") if marker else None
        return response

    @app.get("/api/results", response_model=list[TaskResultResponse], dependencies=[Depends(require_token)])
    async def list_results():
        return [
            with_evidence(result, TaskResultResponse.from_result(result))
            for result in result_service().list_results()
        ]

    @app.get(
        "/api/tasks/{task_id}/results",
        response_model=TaskResultResponse,
        dependencies=[Depends(require_token)],
    )
    async def task_results(task_id: str):
        result = result_service().get_task_result(task_id)
        return with_evidence(result, TaskResultResponse.from_result(result))

    @app.get(
        "/api/tasks/{task_id}/results/{dataset_id}/records",
        response_model=RecordPageResponse,
        dependencies=[Depends(require_token)],
    )
    async def result_records(
        task_id: str,
        dataset_id: str,
        offset: int = Query(0, ge=0),
        limit: int = Query(50, ge=1, le=200),
        q: str = Query("", max_length=200),
    ):
        records, total, evidence_status, evidence_error_code = result_service().get_records_page(
            task_id, dataset_id, offset, limit, q
        )
        return RecordPageResponse(
            dataset_id=dataset_id,
            offset=offset,
            limit=limit,
            total=total,
            items=[{
                "normalized": record.normalized,
                "raw": record.raw,
                "evidence": record.evidence.as_dict() if record.evidence else None,
            } for record in records],
            evidence_status=evidence_status,
            evidence_error_code=evidence_error_code,
        )

    @app.post(
        "/api/tasks/{task_id}/results/{dataset_id}/export",
        dependencies=[Depends(require_token)],
    )
    async def export_result(task_id: str, dataset_id: str, request: ExportRequest):
        path, count = result_service().export(task_id, dataset_id, request.format)
        return {"fileName": path.name, "path": str(path), "recordCount": count}

    @app.post("/api/tasks/{task_id}/results/open-folder", dependencies=[Depends(require_token)])
    async def open_result_folder(task_id: str):
        return {"path": str(result_service().open_result_folder(task_id))}

    def valid_websocket_token(websocket: WebSocket) -> bool:
        protocols = [item.strip() for item in websocket.headers.get("sec-websocket-protocol", "").split(",")]
        return "mediacrawler" in protocols and any(
            secrets.compare_digest(item, api_token) for item in protocols if item != "mediacrawler"
        )

    @app.websocket("/api/tasks/{task_id}/events")
    async def task_events(websocket: WebSocket, task_id: str):
        if not valid_websocket_token(websocket):
            await websocket.close(code=4401, reason="Authentication required")
            return
        try:
            await service.get_task(task_id)
        except TaskNotFoundError:
            await websocket.close(code=4404, reason="Task not found")
            return
        queue = broker.subscribe(task_id)
        await websocket.accept(subprotocol="mediacrawler")
        try:
            task = await service.get_task(task_id)
            await websocket.send_json(
                TaskEvent(
                    TaskEventType.TASK_SNAPSHOT,
                    task.id,
                    task.updated_at,
                    TaskResponse.from_task(task).model_dump(by_alias=True, mode="json"),
                ).as_dict()
            )
            while True:
                event_task = asyncio.create_task(queue.get())
                receive_task = asyncio.create_task(websocket.receive())
                done, pending = await asyncio.wait(
                    {event_task, receive_task}, return_when=asyncio.FIRST_COMPLETED
                )
                for pending_task in pending:
                    pending_task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                if receive_task in done:
                    if receive_task.result().get("type") == "websocket.disconnect":
                        break
                    continue
                event = event_task.result()
                if event is None:
                    await websocket.close(code=1013, reason="Client too slow")
                    break
                await websocket.send_json(event.as_dict())
        except (WebSocketDisconnect, asyncio.CancelledError):
            pass
        finally:
            broker.unsubscribe(task_id, queue)

    return app


async def _serve_with_readiness(server: uvicorn.Server, readiness_token: str | None) -> None:
    serve_task = asyncio.create_task(server.serve())
    while not server.started and not serve_task.done():
        await asyncio.sleep(0.01)
    if server.started and readiness_token:
        print(f"MEDIACRAWLER_READY:{readiness_token}", flush=True)
    await serve_task


def main() -> None:
    host = os.environ.get("MEDIACRAWLER_API_HOST", "127.0.0.1")
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise RuntimeError("MEDIACRAWLER_API_HOST must be loopback")
    port = int(os.environ.get("MEDIACRAWLER_API_PORT", "8765"))
    server: uvicorn.Server

    def request_shutdown() -> None:
        server.should_exit = True

    app = create_app(shutdown_callback=request_shutdown)
    server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, access_log=False))
    asyncio.run(_serve_with_readiness(server, os.environ.get("MEDIACRAWLER_READY_TOKEN")))


if __name__ == "__main__":
    main()
