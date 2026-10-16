import { ApiError, type AgentRunRequest, type AgentRunResponse, type AiConnection, type AiConnectionInput, type AiConnectionUpdate, type AiModelConnectionResult, type AiModelCredentialStatus, type AiModelProfile, type AiModelProfileInput, type AiProviderPreset, type AppSettings, type CreateTaskRequest, type DataClearSummary, type Diagnostics, type DiagnosticsReport, type EngineCatalogEntry, type EngineDefinition, type HealthResponse, type PlatformDefinition, type PlatformSession, type Research, type ResearchCreateRequest, type ResearchCreateResponse, type ResearchPage, type ResultExport, type ResultRecordPage, type SettingsUpdate, type Task, type TaskEvent, type TaskEventType, type TaskLog, type TaskResult } from "./task";
import type { TaskApiClient, Unsubscribe } from "./taskApi";
import type { ResearchKernelDetail, ResearchAction, ResearchActionInput } from "./task";

type SocketLike = {
  onmessage: ((event: MessageEvent) => void) | null;
  onclose: ((event: CloseEvent) => void) | null;
  close(): void;
};

export type SocketFactory = (url: string, protocols: string[]) => SocketLike;

export interface HttpTaskApiConfig {
  baseUrl: string;
  token: string;
  requestTimeoutMs?: number;
  reconnectDelaysMs?: readonly number[];
}

const eventTypes = new Set<TaskEventType>(["TASK_SNAPSHOT", "STATUS_CHANGED", "LOG", "COMPLETED", "FAILED"]);
const aiRequestTimeoutMs = 615_000;
// Install/update/uninstall download and health-check the pinned runtime;
// they complete on the server before the response returns.
const engineLifecycleTimeoutMs = 615_000;

export class HttpTaskApiClient implements TaskApiClient {
  private readonly baseUrl: string;
  private readonly timeout: number;
  private readonly reconnectDelays: readonly number[];

  constructor(
    config: HttpTaskApiConfig,
    private readonly fetcher: typeof fetch = globalThis.fetch.bind(globalThis),
    private readonly socketFactory: SocketFactory = (url, protocols) => new WebSocket(url, protocols),
  ) {
    this.baseUrl = config.baseUrl.replace(/\/$/, "");
    this.timeout = config.requestTimeoutMs ?? 15_000;
    this.reconnectDelays = config.reconnectDelaysMs ?? [250, 500, 1_000, 2_000];
    this.token = config.token;
  }

  private readonly token: string;

  health(): Promise<HealthResponse> {
    return this.request("/api/health", {}, false);
  }

  listPlatforms(): Promise<PlatformDefinition[]> {
    return this.request("/api/platforms");
  }

  listEngines(): Promise<EngineDefinition[]> {
    return this.request("/api/engines");
  }

  getEngineCatalog(): Promise<EngineCatalogEntry[]> {
    return this.request("/api/engine-catalog");
  }

  installEngine(engineId: string): Promise<EngineDefinition> {
    return this.engineLifecycle(engineId, "install");
  }

  updateEngine(engineId: string): Promise<EngineDefinition> {
    return this.engineLifecycle(engineId, "update");
  }

  uninstallEngine(engineId: string): Promise<EngineDefinition> {
    return this.engineLifecycle(engineId, "uninstall");
  }

  enableEngine(engineId: string): Promise<EngineDefinition> {
    return this.request(`/api/engines/${encodeURIComponent(engineId)}/enable`, { method: "POST", body: JSON.stringify({}) });
  }

  disableEngine(engineId: string): Promise<EngineDefinition> {
    return this.request(`/api/engines/${encodeURIComponent(engineId)}/disable`, { method: "POST", body: JSON.stringify({}) });
  }

  getSettings(): Promise<AppSettings> {
    return this.request("/api/settings");
  }

  updateSettings(settings: SettingsUpdate): Promise<AppSettings> {
    return this.request("/api/settings", { method: "PUT", body: JSON.stringify(settings) });
  }

  listAiProviders(): Promise<AiProviderPreset[]> {
    return this.request("/api/ai/providers");
  }

  listAiConnections(): Promise<AiConnection[]> {
    return this.request("/api/ai/connections");
  }

  createAiConnection(input: AiConnectionInput): Promise<AiConnection> {
    return this.request("/api/ai/connections", { method: "POST", body: JSON.stringify(input) });
  }

  updateAiConnection(id: string, input: AiConnectionUpdate): Promise<AiConnection> {
    return this.request(`/api/ai/connections/${encodeURIComponent(id)}`, { method: "PUT", body: JSON.stringify(input) });
  }

  deleteAiConnection(id: string): Promise<void> {
    return this.request(`/api/ai/connections/${encodeURIComponent(id)}`, { method: "DELETE" });
  }

  setAiConnectionCredential(id: string, credential: string): Promise<AiModelCredentialStatus> {
    return this.request(`/api/ai/connections/${encodeURIComponent(id)}/credential`, {
      method: "PUT",
      body: JSON.stringify({ credential }),
    });
  }

  deleteAiConnectionCredential(id: string): Promise<AiModelCredentialStatus> {
    return this.request(`/api/ai/connections/${encodeURIComponent(id)}/credential`, { method: "DELETE" });
  }

  testAiConnection(id: string): Promise<AiModelConnectionResult> {
    return this.request(`/api/ai/connections/${encodeURIComponent(id)}/test`, { method: "POST" }, true, aiRequestTimeoutMs);
  }

  listAiModels(): Promise<AiModelProfile[]> {
    return this.request("/api/ai/models");
  }

  getAiModel(id: string): Promise<AiModelProfile> {
    return this.request(`/api/ai/models/${encodeURIComponent(id)}`);
  }

  createAiModel(input: AiModelProfileInput): Promise<AiModelProfile> {
    return this.request("/api/ai/models", { method: "POST", body: JSON.stringify(input) });
  }

  updateAiModel(id: string, input: AiModelProfileInput): Promise<AiModelProfile> {
    return this.request(`/api/ai/models/${encodeURIComponent(id)}`, { method: "PUT", body: JSON.stringify(input) });
  }

  deleteAiModel(id: string): Promise<void> {
    return this.request(`/api/ai/models/${encodeURIComponent(id)}`, { method: "DELETE" });
  }

  setAiModelCredential(id: string, credential: string): Promise<AiModelCredentialStatus> {
    return this.request(`/api/ai/models/${encodeURIComponent(id)}/credential`, {
      method: "PUT",
      body: JSON.stringify({ credential }),
    });
  }

  deleteAiModelCredential(id: string): Promise<AiModelCredentialStatus> {
    return this.request(`/api/ai/models/${encodeURIComponent(id)}/credential`, { method: "DELETE" });
  }

  testAiModel(id: string): Promise<AiModelConnectionResult> {
    return this.request(`/api/ai/models/${encodeURIComponent(id)}/test`, { method: "POST" }, true, aiRequestTimeoutMs);
  }

  runAiAgent(request: AgentRunRequest): Promise<AgentRunResponse> {
    const timeout = Math.min((request.timeoutSeconds ?? 300) * 1_000 + 15_000, aiRequestTimeoutMs);
    return this.request("/api/ai/agent/run", { method: "POST", body: JSON.stringify(request) }, true, timeout);
  }

  createResearch(request: ResearchCreateRequest): Promise<ResearchCreateResponse> {
    return this.request("/api/research", { method: "POST", body: JSON.stringify(request) });
  }

  listResearch(limit = 20, offset = 0): Promise<ResearchPage> {
    const search = new URLSearchParams({ limit: String(limit), offset: String(offset) });
    return this.request(`/api/research?${search}`);
  }

  getResearch(id: string): Promise<Research> {
    return this.request(`/api/research/${encodeURIComponent(id)}`);
  }

  cancelResearch(id: string): Promise<Research> {
    return this.request(`/api/research/${encodeURIComponent(id)}/cancel`, { method: "POST" });
  }

  resumeResearch(id: string): Promise<Research> {
    return this.request(`/api/research/${encodeURIComponent(id)}/resume`, { method: "POST" });
  }

  getResearchKernel(id: string): Promise<ResearchKernelDetail> {
    return this.request(`/api/research/${encodeURIComponent(id)}/kernel`);
  }

  researchAction(id: string, action: ResearchAction, input: ResearchActionInput = {}): Promise<unknown> {
    return this.request(`/api/research/${encodeURIComponent(id)}/${action}`, {
      method: "POST", body: JSON.stringify(input),
    }, true, aiRequestTimeoutMs);
  }

  clearData(): Promise<DataClearSummary> {
    return this.request("/api/data/clear", { method: "POST" });
  }

  getDiagnostics(): Promise<Diagnostics> {
    return this.request("/api/diagnostics");
  }

  createDiagnosticsReport(): Promise<DiagnosticsReport> {
    return this.request("/api/diagnostics/report", { method: "POST" });
  }

  listAccounts(): Promise<PlatformSession[]> {
    return this.request("/api/accounts");
  }

  getAccount(platform: string): Promise<PlatformSession> {
    return this.request(`/api/accounts/${encodeURIComponent(platform)}`);
  }

  verifyAccount(platform: string): Promise<PlatformSession> {
    return this.accountAction(platform, "verify");
  }

  loginAccount(platform: string): Promise<PlatformSession> {
    return this.accountAction(platform, "login");
  }

  reloginAccount(platform: string): Promise<PlatformSession> {
    return this.accountAction(platform, "relogin");
  }

  logoutAccount(platform: string): Promise<PlatformSession> {
    return this.accountAction(platform, "logout");
  }

  createTask(request: CreateTaskRequest): Promise<Task> {
    return this.request("/api/tasks", { method: "POST", body: JSON.stringify(request) });
  }

  listTasks(): Promise<Task[]> {
    return this.request("/api/tasks");
  }

  getTask(id: string): Promise<Task> {
    return this.request(`/api/tasks/${encodeURIComponent(id)}`);
  }

  startTask(id: string): Promise<Task> {
    return this.request(`/api/tasks/${encodeURIComponent(id)}/start`, { method: "POST" });
  }

  stopTask(id: string): Promise<Task> {
    return this.request(`/api/tasks/${encodeURIComponent(id)}/stop`, { method: "POST" });
  }

  async getLogs(id: string, limit = 200): Promise<TaskLog[]> {
    const response = await this.request<{ lines: string[] }>(`/api/tasks/${encodeURIComponent(id)}/logs?limit=${limit}`);
    return response.lines.map(parseLogLine);
  }

  listResults(): Promise<TaskResult[]> {
    return this.request("/api/results");
  }

  getTaskResult(id: string): Promise<TaskResult> {
    return this.request(`/api/tasks/${encodeURIComponent(id)}/results`);
  }

  getResultRecords(taskId: string, datasetId: string, offset = 0, limit = 50, query = ""): Promise<ResultRecordPage> {
    const search = new URLSearchParams({ offset: String(offset), limit: String(limit) });
    if (query) search.set("q", query);
    return this.request(`/api/tasks/${encodeURIComponent(taskId)}/results/${encodeURIComponent(datasetId)}/records?${search}`);
  }

  exportResult(taskId: string, datasetId: string, format: "json" | "jsonl" | "csv"): Promise<ResultExport> {
    return this.request(`/api/tasks/${encodeURIComponent(taskId)}/results/${encodeURIComponent(datasetId)}/export`, {
      method: "POST",
      body: JSON.stringify({ format }),
    });
  }

  openResultFolder(taskId: string): Promise<{ path: string }> {
    return this.request(`/api/tasks/${encodeURIComponent(taskId)}/results/open-folder`, { method: "POST" });
  }

  subscribeTask(id: string, handler: (event: TaskEvent) => void): Unsubscribe {
    let active = true;
    let socket: SocketLike | null = null;
    let retryTimer: number | undefined;
    const url = new URL(`/api/tasks/${encodeURIComponent(id)}/events`, this.baseUrl);
    url.protocol = url.protocol === "https:" ? "wss:" : "ws:";

    const connect = (attempt = 0) => {
      if (!active) return;
      socket = this.socketFactory(url.toString(), ["mediacrawler", this.token]);
      socket.onmessage = ({ data }) => {
        const event = parseEvent(data);
        if (event) handler(event);
      };
      socket.onclose = () => {
        if (!active || attempt >= this.reconnectDelays.length) return;
        void this.getTask(id).then(
          (task) => handler({ type: "TASK_SNAPSHOT", taskId: id, timestamp: new Date().toISOString(), data: { ...task } }),
          () => undefined,
        ).finally(() => {
          if (active) retryTimer = window.setTimeout(() => connect(attempt + 1), this.reconnectDelays[attempt]);
        });
      };
    };

    connect();
    return () => {
      active = false;
      if (retryTimer !== undefined) window.clearTimeout(retryTimer);
      socket?.close();
    };
  }

  private accountAction(platform: string, action: string): Promise<PlatformSession> {
    return this.request(`/api/accounts/${encodeURIComponent(platform)}/${action}`, { method: "POST" });
  }

  // Catalog-only mutation: the body is a fixed empty object; the client
  // never submits a URL, version, path, or command for a lifecycle action.
  private engineLifecycle(engineId: string, action: "install" | "update" | "uninstall"): Promise<EngineDefinition> {
    return this.request(
      `/api/engines/${encodeURIComponent(engineId)}/${action}`,
      { method: "POST", body: JSON.stringify({}) },
      true,
      engineLifecycleTimeoutMs,
    );
  }

  private async request<T>(path: string, init: RequestInit = {}, authenticated = true, timeoutMs = this.timeout): Promise<T> {
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), timeoutMs);
    const headers = new Headers(init.headers);
    if (authenticated) headers.set("Authorization", `Bearer ${this.token}`);
    if (init.body) headers.set("Content-Type", "application/json");
    try {
      const response = await this.fetcher(`${this.baseUrl}${path}`, { ...init, headers, signal: controller.signal });
      const body = await response.json().catch(() => null);
      if (!response.ok) {
        const error = body?.error;
        throw new ApiError(error?.code ?? `HTTP_${response.status}`, error?.message ?? "本地服务请求失败。", response.status);
      }
      return body as T;
    } catch (error) {
      if (error instanceof ApiError) throw error;
      if (error instanceof DOMException && error.name === "AbortError") {
        throw new ApiError("BACKEND_TIMEOUT", "本地服务响应超时。");
      }
      throw new ApiError("BACKEND_UNAVAILABLE", "无法连接本地服务。");
    } finally {
      window.clearTimeout(timeout);
    }
  }
}

function parseLogLine(line: string): TaskLog {
  const match = /^(\S+)\s+(STDOUT|STDERR)\s?(.*)$/.exec(line);
  return match
    ? { timestamp: match[1], source: match[2] as TaskLog["source"], message: match[3] }
    : { timestamp: new Date().toISOString(), source: "STDOUT", message: line };
}

function parseEvent(data: unknown): TaskEvent | null {
  try {
    const event = JSON.parse(String(data)) as Partial<TaskEvent>;
    return eventTypes.has(event.type as TaskEventType)
      && typeof event.taskId === "string"
      && typeof event.timestamp === "string"
      && typeof event.data === "object"
      && event.data !== null
      ? event as TaskEvent
      : null;
  } catch {
    return null;
  }
}
