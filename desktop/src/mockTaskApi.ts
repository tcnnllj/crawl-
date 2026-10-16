import { ApiError, aiCapabilities, engineLifecycleBusy, type AgentRunRequest, type AgentRunResponse, type AiCapability, type AiCapabilitySnapshot, type AiConnection, type AiConnectionInput, type AiConnectionUpdate, type AiModelConnectionResult, type AiModelCredentialStatus, type AiModelProfile, type AiModelProfileInput, type AiModelProvider, type AiProviderPreset, type AppSettings, type CreateTaskRequest, type DataClearSummary, type Diagnostics, type DiagnosticsReport, type EngineCatalogEntry, type EngineDefinition, type HealthResponse, type PlatformDefinition, type PlatformSession, type Research, type ResearchCreateRequest, type ResearchCreateResponse, type ResearchPage, type ResultExport, type ResultRecord, type ResultRecordPage, type SettingsUpdate, type Task, type TaskEvent, type TaskLog, type TaskResult, type TaskStatus } from "./task";
import type { TaskApiClient, Unsubscribe } from "./taskApi";
import type { ResearchKernelDetail, ResearchAction, ResearchActionInput } from "./task";

type Subscriber = (event: TaskEvent) => void;

const now = () => new Date().toISOString();
const copy = (task: Task): Task => ({ ...task });
const copyAiModel = (model: AiModelProfile): AiModelProfile => ({ ...model });
const copyResearch = (research: Research): Research => structuredClone(research);

/** Trusted optional-engine catalog: the same closed record shape as /api/engine-catalog. */
const mockEngineCatalog: EngineCatalogEntry[] = [
  {
    engineId: "yt-dlp",
    displayName: "yt-dlp",
    trustedSource: "https://pypi.org/project/yt-dlp/",
    channel: "stable",
    supportedOs: ["windows"],
    supportedArchitecture: ["x86_64"],
    licenseSpdx: "Unlicense",
    legalReviewRequired: false,
    currentVersion: "2026.08.19",
    versions: [
      {
        version: "2026.08.19",
        asset: "yt_dlp-2026.8.19-py3-none-any.whl",
        sha256: "1d57897e94c6665a0a6f9bc54b34e584284e32c034ffab3a7df25d8f7b24eedf",
        runtime: {
          version: "3.13.15",
          architecture: "x86_64",
          archive: "python-3.13.15-embed-amd64.zip",
          sha256: "d1f04d990aee1253d8569e8e5104e30fa9f5fa830899f14843448872d936a2cf",
          bytes: 11_009_825,
          licenseSpdx: "PSF-2.0",
        },
        wheel: {
          asset: "yt_dlp-2026.8.19-py3-none-any.whl",
          sha256: "1d57897e94c6665a0a6f9bc54b34e584284e32c034ffab3a7df25d8f7b24eedf",
          bytes: 3_185_533,
          licenseSpdx: "Unlicense",
          licensePath: "yt_dlp-2026.8.19.dist-info/licenses/LICENSE",
          licenseSha256: "7e12e5df4bae12cb21581ba157ced20e1986a0508dd10d0e8a4ab9a4cf94e85c",
        },
      },
      {
        version: "2026.07.04",
        asset: "yt_dlp-2026.7.4-py3-none-any.whl",
        sha256: "f11f2b11d5a8ac4059f9bdf29fa4407dc7c6bb00c5097e95ca22a7a9db518266",
        runtime: {
          version: "3.13.15",
          architecture: "x86_64",
          archive: "python-3.13.15-embed-amd64.zip",
          sha256: "d1f04d990aee1253d8569e8e5104e30fa9f5fa830899f14843448872d936a2cf",
          bytes: 11_009_825,
          licenseSpdx: "PSF-2.0",
        },
        wheel: {
          asset: "yt_dlp-2026.7.4-py3-none-any.whl",
          sha256: "f11f2b11d5a8ac4059f9bdf29fa4407dc7c6bb00c5097e95ca22a7a9db518266",
          bytes: 3_184_705,
          licenseSpdx: "Unlicense",
          licensePath: "yt_dlp-2026.7.4.dist-info/licenses/LICENSE",
          licenseSha256: "7e12e5df4bae12cb21581ba157ced20e1986a0508dd10d0e8a4ab9a4cf94e85c",
        },
      },
    ],
  },
];

function seedEngines(): EngineDefinition[] {
  return [
    {
      engineId: "mediacrawler",
      displayName: "MediaCrawler",
      description: "内置多平台采集引擎",
      trustedSource: "bundled",
      supportedOs: ["windows"],
      supportedArchitecture: ["x86_64"],
      channel: "stable",
      installationType: "bundled",
      installedVersion: "built-in",
      installationStatus: "installed",
      enabled: true,
      health: "healthy",
      adapterVersion: "1",
      licenseSpdx: null,
      legalReviewRequired: false,
      lastErrorCode: null,
      lastErrorMessage: null,
      capabilities: mockPlatforms.flatMap((platform) =>
        [...platform.crawlerTypes, "account" as const].map((operation) => ({
          platform: platform.id,
          operation,
          media: platform.capabilities.media,
          requiresAccount: false,
          supportsCancel: true,
        })),
      ),
    },
    {
      engineId: "yt-dlp",
      displayName: "yt-dlp",
      description: "Optional account-free Bilibili detail metadata engine.",
      trustedSource: "https://pypi.org/project/yt-dlp/",
      supportedOs: ["windows"],
      supportedArchitecture: ["x86_64"],
      channel: "stable",
      installationType: "optional",
      installedVersion: null,
      installationStatus: "not_installed",
      enabled: false,
      health: "unknown",
      adapterVersion: "2",
      licenseSpdx: "Unlicense",
      legalReviewRequired: false,
      lastErrorCode: null,
      lastErrorMessage: null,
      capabilities: [{ platform: "bili", operation: "detail", media: false, requiresAccount: false, supportsCancel: true }],
    },
  ];
}

function seedTasks(): Task[] {
  const createdAt = new Date(Date.now() - 3_600_000).toISOString();
  return [
    {
      id: "task_mock_completed",
      platform: "xhs",
      platformName: "小红书",
      crawlerType: "search",
      input: "人工智能",
      status: "completed",
      createdAt,
      startedAt: createdAt,
      finishedAt: new Date(Date.now() - 3_300_000).toISOString(),
      outputDirectory: "mock/tasks/task_mock_completed",
      pid: null,
      exitCode: 0,
      errorCode: null,
      errorMessage: null,
    },
    {
      id: "task_mock_failed",
      platform: "bili",
      platformName: "哔哩哔哩",
      crawlerType: "search",
      input: "Python 教程",
      status: "failed",
      createdAt: new Date(Date.now() - 2_400_000).toISOString(),
      startedAt: new Date(Date.now() - 2_300_000).toISOString(),
      finishedAt: new Date(Date.now() - 2_200_000).toISOString(),
      outputDirectory: "mock/tasks/task_mock_failed",
      pid: null,
      exitCode: 2,
      errorCode: "PROCESS_CRASH",
      errorMessage: "Mock 采集进程异常退出。",
    },
    {
      id: "task_mock_login",
      platform: "xhs",
      platformName: "小红书",
      crawlerType: "creator",
      input: "创作者示例",
      status: "waiting_login",
      createdAt: new Date(Date.now() - 1_200_000).toISOString(),
      startedAt: new Date(Date.now() - 1_100_000).toISOString(),
      finishedAt: null,
      outputDirectory: "mock/tasks/task_mock_login",
      pid: 12001,
      exitCode: null,
      errorCode: null,
      errorMessage: null,
    },
  ];
}

export class MockTaskApiClient implements TaskApiClient {
  private readonly tasks = new Map<string, Task>();
  private readonly logs = new Map<string, TaskLog[]>();
  private readonly subscribers = new Map<string, Set<Subscriber>>();
  private readonly accounts = new Map<string, PlatformSession>();
  private readonly aiModels = new Map<string, AiModelProfile>();
  private readonly aiCredentialProfiles = new Set<string>();
  private readonly verifiedAiCapabilities = new Map<string, ReadonlyMap<AiCapability, string>>();
  private readonly timers = new Map<string, number[]>();
  private readonly research = new Map<string, Research>();
  private readonly researchIdempotency = new Map<string, { researchId: string; request: string }>();
  private readonly engines = new Map<string, EngineDefinition>();
  private settings = structuredClone(mockSettings);
  private sequence = 0;
  private aiModelSequence = mockAiModels.length;
  private researchSequence = 0;
  private failNext = false;
  private engineInstallFails = false;
  private engineUpdateFails = false;
  private engineUninstallRejected = false;
  private engineUpdateRejected = false;

  constructor(
    initialTasks: Task[] = seedTasks(),
    private readonly autoAdvance = true,
    private readonly transitionDelay = 250,
    initialEngines: EngineDefinition[] = seedEngines(),
  ) {
    for (const task of initialTasks) this.tasks.set(task.id, copy(task));
    for (const account of mockAccounts) this.accounts.set(account.platform, { ...account });
    for (const model of mockAiModels) {
      this.aiModels.set(model.id, copyAiModel(model));
      if (model.credentialPresent) this.aiCredentialProfiles.add(model.id);
    }
    for (const engine of initialEngines) this.engines.set(engine.engineId, structuredClone(engine));
    this.logs.set("task_mock_failed", [
      { timestamp: createdAtFor(initialTasks, "task_mock_failed"), source: "STDOUT", message: "采集进程已启动" },
      { timestamp: now(), source: "STDERR", message: "Mock 采集进程异常退出" },
    ]);
  }

  async health(): Promise<HealthResponse> {
    const active = [...this.tasks.values()].find((task) => ["starting", "waiting_login", "running", "stopping"].includes(task.status));
    return { status: "ok", service: "mediacrawler-desktop", apiVersion: "1", scheduler: "running", activeTaskId: active?.id ?? null };
  }

  async listPlatforms(): Promise<PlatformDefinition[]> {
    return structuredClone(mockPlatforms);
  }

  async listEngines(): Promise<EngineDefinition[]> {
    return [...this.engines.values()]
      .sort((a, b) => a.engineId.localeCompare(b.engineId))
      .map((engine) => structuredClone(engine));
  }

  async getEngineCatalog(): Promise<EngineCatalogEntry[]> {
    return structuredClone(mockEngineCatalog);
  }

  async installEngine(engineId: string): Promise<EngineDefinition> {
    const entry = this.requireCatalogEngine(engineId);
    const engine = this.requireEngine(engineId);
    if (engineLifecycleBusy(engine.installationStatus)) {
      throw new ApiError("ENGINE_LIFECYCLE_BUSY", "Engine lifecycle operation is already running.", 409);
    }
    if (engine.installationStatus === "installed") return structuredClone(engine);
    const fail = this.engineInstallFails;
    this.engineInstallFails = false;
    this.setEngine(engineId, { installationStatus: "installing", installedVersion: null, health: "unknown", enabled: false, lastErrorCode: null, lastErrorMessage: null });
    await this.engineDelay(3);
    if (fail) {
      this.setEngine(engineId, {
        installationStatus: "failed",
        installedVersion: null,
        health: "unhealthy",
        enabled: false,
        lastErrorCode: "ENGINE_DOWNLOAD_FAILED",
        lastErrorMessage: "Trusted engine download failed.",
      });
      throw new ApiError("ENGINE_DOWNLOAD_FAILED", "Trusted engine download failed.", 502);
    }
    // N07 contract: an optional engine is disabled after a first install.
    this.setEngine(engineId, {
      installationStatus: "installed",
      installedVersion: entry.currentVersion,
      health: "healthy",
      enabled: false,
      lastErrorCode: null,
      lastErrorMessage: null,
    });
    return this.getEngine(engineId);
  }

  async updateEngine(engineId: string): Promise<EngineDefinition> {
    const entry = this.requireCatalogEngine(engineId);
    const engine = this.requireEngine(engineId);
    if (engine.installationStatus !== "installed") {
      throw new ApiError("ENGINE_NOT_INSTALLED", "Engine is not installed.", 409);
    }
    if (engine.installedVersion === entry.currentVersion) return structuredClone(engine);
    if (this.engineUpdateRejected) {
      this.engineUpdateRejected = false;
      throw new ApiError("ENGINE_TASKS_ACTIVE", "Engine cannot change while it owns a nonterminal task.", 409);
    }
    const fail = this.engineUpdateFails;
    this.engineUpdateFails = false;
    this.setEngine(engineId, { installationStatus: "updating", health: "unknown", lastErrorCode: null, lastErrorMessage: null });
    await this.engineDelay(3);
    if (fail) {
      // Rollback: the previous working version stays installed and usable.
      this.setEngine(engineId, {
        installationStatus: "installed",
        health: "healthy",
        lastErrorCode: "ENGINE_INTEGRITY_FAILED",
        lastErrorMessage: "Engine integrity verification failed.",
      });
      throw new ApiError("ENGINE_INTEGRITY_FAILED", "Engine integrity verification failed.", 502);
    }
    this.setEngine(engineId, {
      installationStatus: "installed",
      installedVersion: entry.currentVersion,
      health: "healthy",
      lastErrorCode: null,
      lastErrorMessage: null,
    });
    return this.getEngine(engineId);
  }

  async uninstallEngine(engineId: string): Promise<EngineDefinition> {
    this.requireCatalogEngine(engineId);
    const engine = this.requireEngine(engineId);
    if (engine.installationStatus !== "installed") {
      throw new ApiError("ENGINE_NOT_INSTALLED", "Engine is not installed.", 409);
    }
    if (this.engineUninstallRejected) {
      this.engineUninstallRejected = false;
      throw new ApiError("ENGINE_TASKS_ACTIVE", "Engine cannot change while it owns a nonterminal task.", 409);
    }
    this.setEngine(engineId, { installationStatus: "uninstalling", health: "unknown", lastErrorCode: null, lastErrorMessage: null });
    await this.engineDelay(3);
    this.setEngine(engineId, {
      installationStatus: "not_installed",
      installedVersion: null,
      health: "unknown",
      enabled: false,
      lastErrorCode: null,
      lastErrorMessage: null,
    });
    return this.getEngine(engineId);
  }

  async enableEngine(engineId: string): Promise<EngineDefinition> {
    this.requireCatalogEngine(engineId);
    return this.setEngineEnabled(engineId, true);
  }

  async disableEngine(engineId: string): Promise<EngineDefinition> {
    this.requireCatalogEngine(engineId);
    return this.setEngineEnabled(engineId, false);
  }

  async getSettings(): Promise<AppSettings> {
    return structuredClone(this.settings);
  }

  async updateSettings(settings: SettingsUpdate): Promise<AppSettings> {
    this.settings = {
      general: settings.general,
      browser: { ...this.settings.browser, ...settings.browser },
      data: { ...this.settings.data, ...settings.data },
      proxy: settings.proxy,
      advanced: { ...settings.advanced, backendPort: this.settings.advanced.backendPort },
    };
    return this.getSettings();
  }

  async listAiProviders(): Promise<AiProviderPreset[]> {
    return structuredClone(mockAiProviders);
  }

  async listAiConnections(): Promise<AiConnection[]> {
    return [...this.aiModels.values()]
      .sort((a, b) => a.createdAt.localeCompare(b.createdAt) || a.id.localeCompare(b.id))
      .map((model) => this.aiConnectionResponse(model));
  }

  async createAiConnection(input: AiConnectionInput): Promise<AiConnection> {
    const provider = mockAiProviders.find((item) => item.providerPresetId === input.providerPresetId);
    if (!provider) throw new ApiError("MODEL_PROFILE_INVALID", "Model profile is invalid.", 400);
    const model = await this.createAiModel({
      name: provider.displayName,
      provider: provider.provider,
      model: provider.provider === "openai" ? "gpt-4.1-mini" : provider.provider === "deepseek" ? "deepseek-chat" : provider.provider === "qwen" ? "qwen-plus" : provider.provider === "claude" ? "claude-sonnet-4-5-20250929" : "gemini-2.5-flash",
      baseUrl: null,
      timeoutSeconds: 60,
      enabled: input.enabled ?? true,
      isDefault: input.isDefault ?? true,
    });
    await this.setAiModelCredential(model.id, input.credential);
    return this.aiConnectionResponse(this.requireAiModel(model.id));
  }

  async updateAiConnection(id: string, input: AiConnectionUpdate): Promise<AiConnection> {
    const current = this.requireAiModel(id);
    const updated = await this.updateAiModel(id, {
      name: current.name,
      provider: current.provider,
      model: current.model,
      baseUrl: current.baseUrl,
      timeoutSeconds: current.timeoutSeconds,
      enabled: input.enabled ?? current.enabled,
      isDefault: input.isDefault ?? current.isDefault,
    });
    return this.aiConnectionResponse(this.requireAiModel(updated.id));
  }

  async deleteAiConnection(id: string): Promise<void> {
    await this.deleteAiModel(id);
  }

  async setAiConnectionCredential(id: string, credential: string): Promise<AiModelCredentialStatus> {
    return this.setAiModelCredential(id, credential);
  }

  async deleteAiConnectionCredential(id: string): Promise<AiModelCredentialStatus> {
    return this.deleteAiModelCredential(id);
  }

  async testAiConnection(id: string): Promise<AiModelConnectionResult> {
    return this.testAiModel(id);
  }

  async listAiModels(): Promise<AiModelProfile[]> {
    return [...this.aiModels.values()]
      .sort((a, b) => a.createdAt.localeCompare(b.createdAt) || a.id.localeCompare(b.id))
      .map((model) => this.aiModelResponse(model));
  }

  async getAiModel(id: string): Promise<AiModelProfile> {
    return this.aiModelResponse(this.requireAiModel(id));
  }

  async createAiModel(input: AiModelProfileInput): Promise<AiModelProfile> {
    const enabled = input.enabled ?? true;
    this.validateAiModelInput(input, enabled);
    const sequence = ++this.aiModelSequence;
    const timestamp = aiModelTimestamp(sequence);
    const model: AiModelProfile = {
      id: sequence.toString(16).padStart(32, "0"),
      name: input.name.trim(),
      provider: input.provider,
      model: input.model.trim(),
      baseUrl: input.baseUrl ?? null,
      timeoutSeconds: input.timeoutSeconds ?? 60,
      enabled,
      credentialPresent: false,
      isDefault: false,
      createdAt: timestamp,
      updatedAt: timestamp,
    };
    this.aiModels.set(model.id, model);
    if (input.isDefault) this.setAiDefault(model.id);
    return this.aiModelResponse(model);
  }

  async updateAiModel(id: string, input: AiModelProfileInput): Promise<AiModelProfile> {
    const current = this.requireAiModel(id);
    const enabled = input.enabled ?? true;
    this.validateAiModelInput(input, enabled);
    const baseUrl = input.baseUrl ?? null;
    if (this.aiCredentialProfiles.has(id) && (current.provider !== input.provider || current.baseUrl !== baseUrl)) {
      throw new ApiError("MODEL_PROFILE_CREDENTIAL_REQUIRES_RESET", "Delete and set a new credential after changing provider or endpoint.", 409);
    }
    const wasDefault = current.isDefault;
    const updated: AiModelProfile = {
      ...current,
      name: input.name.trim(),
      provider: input.provider,
      model: input.model.trim(),
      baseUrl,
      timeoutSeconds: input.timeoutSeconds ?? 60,
      enabled,
      updatedAt: aiModelTimestamp(++this.aiModelSequence),
    };
    this.aiModels.set(id, updated);
    this.verifiedAiCapabilities.delete(id);
    if (input.isDefault === true) this.setAiDefault(id);
    else if (wasDefault && (input.isDefault === false || !enabled)) this.setAiDefault(null);
    return this.aiModelResponse(this.requireAiModel(id));
  }

  async deleteAiModel(id: string): Promise<void> {
    const model = this.requireAiModel(id);
    this.aiCredentialProfiles.delete(id);
    this.verifiedAiCapabilities.delete(id);
    this.aiModels.delete(id);
    if (model.isDefault) this.setAiDefault(null);
  }

  async setAiModelCredential(id: string, credential: string): Promise<AiModelCredentialStatus> {
    this.requireAiModel(id);
    if (!credential.trim()) throw new ApiError("MODEL_CREDENTIAL_INVALID", "Model credential is invalid.", 400);
    // Only presence is modeled; the credential argument is never retained.
    this.aiCredentialProfiles.add(id);
    this.verifiedAiCapabilities.delete(id);
    return { credentialPresent: true };
  }

  async deleteAiModelCredential(id: string): Promise<AiModelCredentialStatus> {
    this.requireAiModel(id);
    this.aiCredentialProfiles.delete(id);
    this.verifiedAiCapabilities.delete(id);
    return { credentialPresent: false };
  }

  async testAiModel(id: string): Promise<AiModelConnectionResult> {
    const model = this.requireReadyAiModel(id);
    this.verifiedAiCapabilities.set(id, new Map([["TEXT", now()]]));
    return { provider: model.provider, model: model.model, success: true, latencyMs: 12, errorCode: null };
  }

  async runAiAgent(request: AgentRunRequest): Promise<AgentRunResponse> {
    this.requireReadyAiModel(request.connectionId ?? request.modelProfileId ?? this.defaultAiModelId());
    if (!request.prompt.trim()) throw new ApiError("AGENT_REQUEST_INVALID", "Agent request or runtime limit is invalid.", 400);
    return {
      text: "Mock agent completed.",
      status: "completed",
      steps: 1,
      toolCallsCount: 0,
      errorCode: null,
      modelErrorCode: null,
    };
  }

  async createResearch(request: ResearchCreateRequest): Promise<ResearchCreateResponse> {
    if (!request.question || !request.idempotencyKey) {
      throw new ApiError("INVALID_INPUT", "Research request is invalid.", 400);
    }
    if (request.allowedEngineIds?.length === 0) {
      throw new ApiError("RESEARCH_ALLOWED_ENGINES_EMPTY", "At least one engine must be allowed.", 400);
    }
    if (request.allowedEngineIds?.some((id) => !this.engines.has(id))) {
      throw new ApiError("RESEARCH_ENGINE_UNKNOWN", "Unknown allowed engine.", 400);
    }
    // Fingerprint the user's request, never a mutable resolved default.
    const requestedIds = request.allowedEngineIds ? [...new Set(request.allowedEngineIds)].sort() : null;
    const canonicalRequest = JSON.stringify({
      mode: request.mode ?? "legacy",
      question: request.question, depth: request.depth, connectionId: request.connectionId ?? null,
      allowedEngineIds: requestedIds ?? [],
    });
    const prior = this.researchIdempotency.get(request.idempotencyKey);
    if (prior) {
      if (prior.request !== canonicalRequest) {
        throw new ApiError("RESEARCH_IDEMPOTENCY_CONFLICT", "Idempotency key conflicts with an existing Research.", 409);
      }
      const existing = this.requireResearch(prior.researchId);
      return { researchId: existing.researchId, state: existing.state, createdAt: existing.createdAt };
    }
    // Mock is the backend substitute; pages do not compute eligibility.
    const allowedEngineIds = requestedIds ?? [...this.engines.values()]
      .filter((engine) => engine.installationStatus === "installed" && engine.enabled && engine.health === "healthy"
        && engine.capabilities.some((capability) => capability.operation !== "account"))
      .map((engine) => engine.engineId).sort();
    if (!allowedEngineIds.length) {
      throw new ApiError("RESEARCH_ENGINES_UNAVAILABLE", "No eligible Research engines.", 409);
    }
    const timestamp = now();
    const researchId = `research_mock_${String(++this.researchSequence).padStart(4, "0")}`;
    const research: Research = {
      mode: request.mode ?? "legacy",
      researchId,
      question: request.question,
      depth: request.depth,
      state: request.mode === "explicit" ? "paused" : "queued",
      phase: "planning",
      createdAt: timestamp,
      updatedAt: timestamp,
      startedAt: null,
      finishedAt: null,
      budget: request.depth === "deep"
        ? { maxModelCalls: 8, maxToolCalls: 24, maxCollectionTasks: 8, deadlineSeconds: 300 }
        : { maxModelCalls: 4, maxToolCalls: 12, maxCollectionTasks: 4, deadlineSeconds: 180 },
      usage: { modelCalls: 0, toolCalls: 0, collectionTasks: 0 },
      taskSummary: { tasksCreated: 0, tasksQueued: 0, tasksRunning: 0, tasksCompleted: 0, tasksFailed: 0 },
      ownedTasks: [],
      currentAttempt: 0,
      resumable: false,
      cancellable: true,
      stopReason: null,
      errorCode: null,
      resultText: null,
      provider: null,
      actualModel: null,
      catalogVersion: null,
      routeRole: null,
      attempts: [],
      allowedEngineIds,
    };
    this.research.set(researchId, research);
    this.researchIdempotency.set(request.idempotencyKey, { researchId, request: canonicalRequest });
    return { researchId: research.researchId, state: research.state, createdAt: research.createdAt };
  }

  async listResearch(limit = 20, offset = 0): Promise<ResearchPage> {
    const items = [...this.research.values()]
      .sort((a, b) => b.createdAt.localeCompare(a.createdAt) || b.researchId.localeCompare(a.researchId));
    return { items: items.slice(offset, offset + limit).map(copyResearch), offset, limit, total: items.length };
  }

  async getResearch(id: string): Promise<Research> {
    return copyResearch(this.requireResearch(id));
  }

  async getResearchKernel(id: string): Promise<ResearchKernelDetail> {
    this.requireResearch(id);
    return { plan: null, bindings: [], modelRuns: [], report: null };
  }

  async researchAction(id: string, _action: ResearchAction, _input?: ResearchActionInput): Promise<unknown> {
    this.requireResearch(id);
    throw new ApiError("RESEARCH_REAL_BACKEND_REQUIRED", "请在桌面应用连接真实后端执行研究。", 409);
  }

  async cancelResearch(id: string): Promise<Research> {
    const research = this.requireResearch(id);
    if (!research.cancellable) throw new ApiError("RESEARCH_INVALID_STATE", "Research cannot be cancelled.", 409);
    const timestamp = now();
    Object.assign(research, {
      state: "cancelled",
      updatedAt: timestamp,
      finishedAt: timestamp,
      resumable: false,
      cancellable: false,
      stopReason: "CANCELLED_BY_USER",
    });
    return copyResearch(research);
  }

  async resumeResearch(id: string): Promise<Research> {
    const research = this.requireResearch(id);
    if (research.allowedEngineIds === null) {
      throw new ApiError("RESEARCH_ENGINE_SNAPSHOT_MISSING", "Historical engine snapshot is unavailable.", 409);
    }
    if (!research.resumable || !["paused", "partial"].includes(research.state)) {
      throw new ApiError("RESEARCH_INVALID_STATE", "Research cannot be resumed.", 409);
    }
    Object.assign(research, {
      state: "queued",
      phase: "planning",
      updatedAt: now(),
      finishedAt: null,
      currentAttempt: research.currentAttempt + 1,
      resumable: false,
      cancellable: true,
      stopReason: null,
      errorCode: null,
    });
    return copyResearch(research);
  }

  async clearData(): Promise<DataClearSummary> {
    const tasks = this.tasks.size;
    for (const timers of this.timers.values()) timers.forEach(window.clearTimeout);
    this.tasks.clear();
    this.logs.clear();
    this.timers.clear();
    this.research.clear();
    this.researchIdempotency.clear();
    return { tasks, paths: tasks };
  }

  async getDiagnostics(): Promise<Diagnostics> {
    return structuredClone(mockDiagnostics);
  }

  async createDiagnosticsReport(): Promise<DiagnosticsReport> {
    return {
      fileName: "mediacrawler-diagnostics-mock.json",
      content: JSON.stringify({
        generatedAt: mockDiagnostics.generatedAt,
        desktopVersion: "1.0.0",
        overallStatus: mockDiagnostics.overallStatus,
        configuration: { browserMode: this.settings.browser.mode, proxyMode: this.settings.proxy.mode },
        checks: mockDiagnostics.checks,
      }, null, 2),
    };
  }

  async listAccounts(): Promise<PlatformSession[]> {
    return [...this.accounts.values()].map((account) => ({ ...account }));
  }

  async getAccount(platform: string): Promise<PlatformSession> {
    const account = this.accounts.get(platform);
    if (!account) throw new ApiError("ACCOUNT_NOT_FOUND", "平台账号不存在。");
    return { ...account };
  }

  verifyAccount(platform: string): Promise<PlatformSession> {
    return this.setAccount(platform, "logged_in");
  }

  loginAccount(platform: string): Promise<PlatformSession> {
    return this.setAccount(platform, "logged_in");
  }

  reloginAccount(platform: string): Promise<PlatformSession> {
    return this.setAccount(platform, "logged_in");
  }

  logoutAccount(platform: string): Promise<PlatformSession> {
    return this.setAccount(platform, "logged_out");
  }

  async createTask(request: CreateTaskRequest): Promise<Task> {
    const createdAt = now();
    const id = `task_mock_${String(++this.sequence).padStart(4, "0")}`;
    const task: Task = {
      id,
      platform: request.platform,
      platformName: mockPlatforms.find((platform) => platform.id === request.platform)?.name ?? request.platform,
      crawlerType: request.crawlerType,
      input: request.input.trim(),
      status: "pending",
      createdAt,
      startedAt: null,
      finishedAt: null,
      outputDirectory: `mock/tasks/${id}`,
      pid: null,
      exitCode: null,
      errorCode: null,
      errorMessage: null,
    };
    this.tasks.set(id, task);
    this.logs.set(id, []);
    this.emit(task, "STATUS_CHANGED", { status: task.status });
    return copy(task);
  }

  async listTasks(): Promise<Task[]> {
    return [...this.tasks.values()]
      .sort((a, b) => b.createdAt.localeCompare(a.createdAt))
      .map(copy);
  }

  async getTask(id: string): Promise<Task> {
    return copy(this.requireTask(id));
  }

  async startTask(id: string): Promise<Task> {
    const task = this.requireTask(id);
    if (task.status !== "pending") {
      if (["queued", "starting", "waiting_login", "running", "stopping"].includes(task.status)) return copy(task);
      throw new ApiError("INVALID_TASK_STATE", `不能启动 ${task.status} 任务。`);
    }
    this.setStatus(id, "queued");
    this.addLog(id, "STDOUT", "任务已进入队列");
    const shouldFail = this.failNext;
    this.failNext = false;
    if (this.autoAdvance) {
      this.later(id, () => this.setStatus(id, "starting"), 1);
      this.later(id, () => {
        this.setStatus(id, "running");
        this.addLog(id, "STDOUT", "采集进程已启动");
        this.addLog(id, "STDOUT", "正在采集...");
      }, 2);
      this.later(id, () => {
        if (shouldFail) {
          const current = this.requireTask(id);
          current.errorCode = "PROCESS_CRASH";
          current.errorMessage = "Mock 采集进程异常退出。";
          current.exitCode = 2;
          this.addLog(id, "STDERR", current.errorMessage);
          this.setStatus(id, "failed");
        } else {
          this.requireTask(id).exitCode = 0;
          this.addLog(id, "STDOUT", "采集完成");
          this.setStatus(id, "completed");
        }
      }, 5);
    }
    return this.getTask(id);
  }

  async stopTask(id: string): Promise<Task> {
    const task = this.requireTask(id);
    if (["completed", "failed", "cancelled"].includes(task.status)) return copy(task);
    this.clearTimers(id);
    if (["pending", "queued"].includes(task.status)) {
      this.setStatus(id, "cancelled");
      return this.getTask(id);
    }
    this.setStatus(id, "stopping");
    this.addLog(id, "STDOUT", "正在停止任务");
    if (this.autoAdvance) this.later(id, () => this.setStatus(id, "cancelled"), 1);
    return this.getTask(id);
  }

  async getLogs(id: string, limit = 200): Promise<TaskLog[]> {
    this.requireTask(id);
    return (this.logs.get(id) ?? []).slice(-limit).map((line) => ({ ...line }));
  }

  async listResults(): Promise<TaskResult[]> {
    return this.resultSeed();
  }

  async getTaskResult(id: string): Promise<TaskResult> {
    const result = this.resultSeed().find((item) => item.taskId === id);
    if (!result) throw new ApiError("RESULT_NOT_FOUND", "任务结果不存在。");
    return structuredClone(result);
  }

  async getResultRecords(taskId: string, datasetId: string, offset = 0, limit = 50, query = ""): Promise<ResultRecordPage> {
    await this.getTaskResult(taskId);
    if (datasetId !== "dataset_mock_contents") throw new ApiError("RESULT_NOT_FOUND", "结果数据集不存在。");
    const records = mockRecords.filter((item) => JSON.stringify(item.normalized).toLowerCase().includes(query.toLowerCase()));
    return {
      datasetId,
      offset,
      limit,
      total: records.length,
      items: structuredClone(records.slice(offset, offset + limit)),
      evidenceStatus: "verified",
      evidenceErrorCode: null,
    };
  }

  async exportResult(taskId: string, datasetId: string, format: "json" | "jsonl" | "csv"): Promise<ResultExport> {
    await this.getResultRecords(taskId, datasetId);
    return { fileName: `xhs_contents_mock.${format}`, path: `mock/exports/xhs_contents_mock.${format}`, recordCount: mockRecords.length };
  }

  async openResultFolder(taskId: string): Promise<{ path: string }> {
    await this.getTaskResult(taskId);
    return { path: "mock/results" };
  }

  subscribeTask(id: string, handler: Subscriber): Unsubscribe {
    const subscribers = this.subscribers.get(id) ?? new Set<Subscriber>();
    subscribers.add(handler);
    this.subscribers.set(id, subscribers);
    const task = this.requireTask(id);
    let subscribed = true;
    queueMicrotask(() => subscribed && handler(this.event(task, "TASK_SNAPSHOT", { ...copy(task) })));
    return () => {
      subscribed = false;
      subscribers.delete(handler);
      if (!subscribers.size) this.subscribers.delete(id);
    };
  }

  failNextTask(): void {
    this.failNext = true;
  }

  advanceTask(id: string, status: TaskStatus): Task {
    return copy(this.setStatus(id, status));
  }

  subscriberCount(id: string): number {
    return this.subscribers.get(id)?.size ?? 0;
  }

  /** Deterministic lifecycle injections for frontend tests. */
  failNextEngineInstall(): void {
    this.engineInstallFails = true;
  }

  failNextEngineUpdate(): void {
    this.engineUpdateFails = true;
  }

  rejectNextEngineUninstall(): void {
    this.engineUninstallRejected = true;
  }

  rejectNextEngineUpdate(): void {
    this.engineUpdateRejected = true;
  }

  /** Seeds a deterministic engine projection (e.g. unhealthy, outdated, failed). */
  setEngineState(engineId: string, patch: Partial<EngineDefinition>): EngineDefinition {
    this.requireEngine(engineId);
    const updated = { ...this.engines.get(engineId)!, ...patch };
    this.engines.set(engineId, updated);
    return structuredClone(updated);
  }

  private async setAccount(platform: string, status: PlatformSession["status"]): Promise<PlatformSession> {
    const account = await this.getAccount(platform);
    const updated = { ...account, status, lastVerifiedAt: now(), updatedAt: now(), errorCode: null, errorMessage: null };
    this.accounts.set(platform, updated);
    return { ...updated };
  }

  private requireAiModel(id: string): AiModelProfile {
    const model = this.aiModels.get(id);
    if (!model) throw new ApiError("MODEL_PROFILE_NOT_FOUND", "Model profile was not found.", 404);
    return model;
  }

  private requireReadyAiModel(id: string): AiModelProfile {
    const model = this.requireAiModel(id);
    if (!model.enabled) throw new ApiError("MODEL_PROFILE_DISABLED", "Model profile is disabled.", 409);
    if (model.provider !== "custom" && !this.aiCredentialProfiles.has(id)) {
      throw new ApiError("CREDENTIAL_NOT_FOUND", "Model credential is not configured.", 409);
    }
    return model;
  }

  private validateAiModelInput(input: AiModelProfileInput, enabled: boolean): void {
    if (!input.name.trim() || !input.model.trim() || (input.provider === "custom" && !input.baseUrl?.trim()) || (input.isDefault && !enabled)) {
      throw new ApiError("MODEL_PROFILE_INVALID", "Model profile is invalid.", 400);
    }
  }

  private aiModelResponse(model: AiModelProfile): AiModelProfile {
    return { ...copyAiModel(model), credentialPresent: this.aiCredentialProfiles.has(model.id) };
  }

  private aiConnectionResponse(model: AiModelProfile): AiConnection {
    const provider = mockAiProviders.find((item) => item.provider === model.provider);
    const legacy = !provider;
    const verified = this.verifiedAiCapabilities.get(model.id);
    const candidates = mockAiCapabilityCandidates[model.provider];
    const capabilities: AiCapabilitySnapshot[] = aiCapabilities.map((capability) => {
      const catalogDeclared = candidates.includes(capability);
      const status = !model.enabled
        ? "unavailable"
        : !catalogDeclared && model.provider !== "custom"
          ? "unavailable"
        : catalogDeclared && verified?.get(capability)
            ? "available"
            : "unknown";
      return {
        capability,
        status,
        catalogDeclared,
        verifiedAt: status === "available" ? verified?.get(capability) ?? null : null,
        errorCode: null,
      };
    });
    return {
      connectionId: model.id,
      providerPresetId: provider?.providerPresetId ?? "legacy-custom",
      displayName: legacy ? `Legacy / Compatibility Connection: ${model.name}` : provider.displayName,
      enabled: model.enabled,
      isDefault: model.isDefault,
      credentialPresent: this.aiCredentialProfiles.has(model.id),
      connectionStatus: legacy ? "legacy" : !model.enabled ? "disabled" : this.aiCredentialProfiles.has(model.id) ? "configured" : "missing_credential",
      textCapabilityStatus: capabilities.find((item) => item.capability === "TEXT")?.status ?? "unknown",
      capabilities,
      catalogVersion: provider?.catalogVersion ?? null,
      actualModel: model.model,
      legacy,
    };
  }

  private setAiDefault(id: string | null): void {
    for (const model of this.aiModels.values()) model.isDefault = model.id === id;
  }

  private defaultAiModelId(): string {
    const value = [...this.aiModels.values()].find((model) => model.isDefault)?.id;
    if (!value) throw new ApiError("AI_CONNECTION_REQUIRED", "AI connection is required.", 409);
    return value;
  }

  private resultSeed(): TaskResult[] {
    const task = this.tasks.get("task_mock_completed");
    if (!task) return [];
    return [{
      id: "result_mock_completed",
      taskId: task.id,
      platform: task.platform,
      platformName: task.platformName,
      crawlerType: task.crawlerType,
      taskStatus: task.status,
      status: "available",
      discoveredAt: task.finishedAt ?? task.createdAt,
      errorMessage: null,
      recordCount: mockRecords.length,
      datasets: [{
        id: "dataset_mock_contents",
        type: "contents",
        format: "jsonl",
        recordCount: mockRecords.length,
        parseErrors: 0,
        evidenceMode: "managed",
        evidenceStatus: "verified",
        evidenceVersions: mockRecords.length,
        evidenceErrorCode: null,
      }],
    }];
  }

  private requireTask(id: string): Task {
    const task = this.tasks.get(id);
    if (!task) throw new ApiError("TASK_NOT_FOUND", "任务不存在。");
    return task;
  }

  private requireEngine(engineId: string): EngineDefinition {
    const engine = this.engines.get(engineId);
    if (!engine) throw new ApiError("ENGINE_UNKNOWN", "Unknown engine.", 404);
    return engine;
  }

  private getEngine(engineId: string): EngineDefinition {
    return structuredClone(this.requireEngine(engineId));
  }

  private requireCatalogEngine(engineId: string): EngineCatalogEntry {
    const entry = mockEngineCatalog.find((item) => item.engineId === engineId);
    if (!entry) throw new ApiError("ENGINE_UNKNOWN", "Engine is not in the trusted catalog.", 404);
    return entry;
  }

  private setEngine(engineId: string, patch: Partial<EngineDefinition>): void {
    const current = this.requireEngine(engineId);
    this.engines.set(engineId, { ...current, ...patch });
  }

  private setEngineEnabled(engineId: string, enabled: boolean): EngineDefinition {
    const engine = this.requireEngine(engineId);
    if (engine.installationStatus !== "installed") {
      throw new ApiError("ENGINE_NOT_INSTALLED", "Engine is not installed.", 409);
    }
    this.setEngine(engineId, { enabled });
    return this.getEngine(engineId);
  }

  private engineDelay(steps: number): Promise<void> {
    return new Promise((resolve) => window.setTimeout(resolve, this.transitionDelay * steps));
  }

  private requireResearch(id: string): Research {
    const research = this.research.get(id);
    if (!research) throw new ApiError("RESEARCH_NOT_FOUND", "Research was not found.", 404);
    return research;
  }

  private setStatus(id: string, status: TaskStatus): Task {
    const task = this.requireTask(id);
    task.status = status;
    if (status === "starting" && !task.startedAt) task.startedAt = now();
    if (["completed", "failed", "cancelled"].includes(status)) task.finishedAt = now();
    this.emit(task, "STATUS_CHANGED", {
      status,
      errorCode: task.errorCode,
      errorMessage: task.errorMessage,
    });
    if (status === "completed") this.emit(task, "COMPLETED", { status });
    if (status === "failed") this.emit(task, "FAILED", { status, errorCode: task.errorCode, errorMessage: task.errorMessage });
    if (["completed", "failed", "cancelled"].includes(status)) this.clearTimers(id);
    return task;
  }

  private addLog(id: string, source: TaskLog["source"], message: string): void {
    const line = { timestamp: now(), source, message };
    this.logs.set(id, [...(this.logs.get(id) ?? []), line]);
    this.emit(this.requireTask(id), "LOG", line);
  }

  private emit(task: Task, type: TaskEvent["type"], data: Record<string, unknown>): void {
    const event = this.event(task, type, data);
    for (const subscriber of this.subscribers.get(task.id) ?? []) subscriber(event);
  }

  private event(task: Task, type: TaskEvent["type"], data: Record<string, unknown>): TaskEvent {
    return { type, taskId: task.id, timestamp: now(), data };
  }

  private later(id: string, action: () => void, step: number): void {
    const timer = window.setTimeout(action, this.transitionDelay * step);
    this.timers.set(id, [...(this.timers.get(id) ?? []), timer]);
  }

  private clearTimers(id: string): void {
    for (const timer of this.timers.get(id) ?? []) window.clearTimeout(timer);
    this.timers.delete(id);
  }
}

const mockRecords: ResultRecord[] = [
  {
    normalized: { id: "note_mock_1", title: "人工智能入门", content: "Mock 采集结果", author: "示例作者", likes: 12, comments: 3 },
    raw: { note_id: "note_mock_1", title: "人工智能入门", desc: "Mock 采集结果", nickname: "示例作者", xsec_token: "***" },
  },
];

function mockPlatform(
  id: string,
  name: string,
  minItems: number,
  crawlerTypes: PlatformDefinition["crawlerTypes"],
  inputs: PlatformDefinition["inputs"],
  defaultMaxItems = minItems,
): PlatformDefinition {
  return {
    id, name, crawlerTypes, inputs,
    loginMethods: ["qrcode"],
    browserModes: ["managed", "existing"],
    capabilities: {
      search: crawlerTypes.includes("search"), detail: crawlerTypes.includes("detail"),
      creator: crawlerTypes.includes("creator"), comments: true, subComments: true, media: false,
    },
    defaults: { maxItems: defaultMaxItems, comments: false, subComments: false, headless: false },
    limits: { minItems, maxItems: 10_000 },
    result: { datasets: ["contents", "comments"], formats: ["jsonl", "json", "csv", "excel"] },
  };
}

const mockPlatforms: PlatformDefinition[] = [
  mockPlatform("xhs", "小红书", 1, ["search", "detail", "creator"], { search: "关键词", detail: "内容 ID / 内容链接", creator: "作者 ID / 作者主页链接" }, 3),
  mockPlatform("bili", "哔哩哔哩", 20, ["search", "detail"], { search: "关键词", detail: "视频 BV 号 / 视频链接" }),
  mockPlatform("dy", "抖音", 10, ["search", "detail"], { search: "关键词", detail: "视频 ID / 视频链接" }),
  mockPlatform("ks", "快手", 20, ["search", "detail"], { search: "关键词", detail: "视频 ID / 视频链接" }),
  mockPlatform("wb", "微博", 10, ["search", "detail"], { search: "关键词", detail: "微博 ID" }),
  mockPlatform("tieba", "百度贴吧", 10, ["search", "detail", "creator"], { search: "关键词", detail: "帖子 ID / 帖子链接", creator: "作者 portrait ID / 主页链接" }),
  mockPlatform("zhihu", "知乎", 20, ["search", "detail"], { search: "关键词", detail: "回答 / 文章 / 视频链接" }),
  {
    ...mockPlatform("web", "公开网页", 1, ["detail"], { detail: "公开网页 URL（每行一个）" }, 3),
    loginMethods: [], browserModes: ["managed"],
    capabilities: { search: false, detail: true, creator: false, comments: false, subComments: false, media: false },
    limits: { minItems: 1, maxItems: 10 },
    result: { datasets: ["contents"], formats: ["jsonl"] },
  },
];

const mockAccounts: PlatformSession[] = mockPlatforms.filter((platform) => platform.loginMethods.length).map((platform, index) => ({
  platform: platform.id,
  platformName: platform.name,
  profileId: `cdp_${platform.id}_user_data_dir`,
  status: index === 0 ? "logged_in" : "logged_out",
  lastVerifiedAt: index === 0 ? now() : null,
  updatedAt: now(),
  errorCode: null,
  errorMessage: null,
  supportsLogout: true,
}));

const mockAiModels: AiModelProfile[] = [
  {
    id: "00000000000000000000000000000001",
    name: "Mock OpenAI",
    provider: "openai",
    model: "gpt-4o-mini",
    baseUrl: null,
    timeoutSeconds: 60,
    enabled: true,
    credentialPresent: true,
    isDefault: true,
    createdAt: "2026-01-01T00:00:00.000Z",
    updatedAt: "2026-01-01T00:00:00.000Z",
  },
];

const mockAiProviders: AiProviderPreset[] = [
  {
    providerPresetId: "openai",
    provider: "openai",
    displayName: "OpenAI",
    regionPreset: null,
    knownCapabilities: ["text_research", "tool_agent"],
    capabilities: ["TEXT", "TOOL_CALLING"],
    catalogVersion: "2026-09-16",
    verifiedAt: "2026-09-16",
  },
  {
    providerPresetId: "qwen",
    provider: "qwen",
    displayName: "通义千问",
    regionPreset: null,
    knownCapabilities: ["text_research", "tool_agent"],
    capabilities: ["TEXT", "TOOL_CALLING"],
    catalogVersion: "2026-09-16",
    verifiedAt: "2026-09-16",
  },
  {
    providerPresetId: "deepseek",
    provider: "deepseek",
    displayName: "DeepSeek",
    regionPreset: null,
    knownCapabilities: ["text_research", "tool_agent"],
    capabilities: ["TEXT", "TOOL_CALLING"],
    catalogVersion: "2026-09-16",
    verifiedAt: "2026-09-16",
  },
];

const mockAiCapabilityCandidates: Record<AiModelProvider, readonly AiCapability[]> = {
  openai: ["TEXT", "TOOL_CALLING"],
  qwen: ["TEXT", "TOOL_CALLING"],
  deepseek: ["TEXT", "TOOL_CALLING"],
  claude: ["TEXT", "TOOL_CALLING"],
  gemini: ["TEXT", "TOOL_CALLING", "STRUCTURED_OUTPUT", "VISION", "AUDIO_INPUT"],
  custom: [],
};

function aiModelTimestamp(sequence: number): string {
  return new Date(Date.UTC(2026, 0, 1, 0, 0, sequence)).toISOString();
}

const mockSettings: AppSettings = {
  general: { language: "zh-CN", theme: "light", startBehavior: "dashboard" },
  browser: {
    mode: "managed",
    currentBrowser: "chrome",
    detectedBrowsers: [
      { id: "chrome", name: "Google Chrome", installed: true },
      { id: "edge", name: "Microsoft Edge", installed: true },
    ],
    managedProfiles: mockAccounts.map((account) => ({
      platform: account.platform,
      platformName: account.platformName,
      profileId: account.profileId,
      exists: account.status === "logged_in",
    })),
  },
  data: {
    dataDirectory: "C:\\MediaCrawler\\data",
    resultsDirectory: "C:\\MediaCrawler-engine\\data",
    exportDirectory: "C:\\MediaCrawler\\data\\tasks\\<task-id>\\exports",
  },
  proxy: { mode: "none", url: "" },
  advanced: { defaultMaxItems: 3, commentsDefault: false, debugLogLevel: "info", backendPort: 8765 },
};

const mockDiagnostics: Diagnostics = {
  generatedAt: now(),
  overallStatus: "warning",
  checks: [
    { id: "desktop", label: "Desktop version", status: "ok", code: "DESKTOP_OK", message: "1.0.0" },
    { id: "backend", label: "Backend health", status: "ok", code: "BACKEND_OK", message: "Local FastAPI service is responding." },
    { id: "sqlite", label: "SQLite", status: "ok", code: "SQLITE_OK", message: "quick_check=ok; schema=6" },
    { id: "browser", label: "Browser", status: "ok", code: "BROWSER_OK", message: "Google Chrome, Microsoft Edge" },
    { id: "sidecar", label: "Packaged sidecar", status: "warning", code: "SIDECAR_PLACEHOLDER", message: "Not used in development mode." },
  ],
};

function createdAtFor(tasks: Task[], id: string): string {
  return tasks.find((task) => task.id === id)?.createdAt ?? now();
}
