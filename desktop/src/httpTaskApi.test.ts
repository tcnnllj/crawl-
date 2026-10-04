import { describe, expect, it, vi } from "vitest";
import { resolveApiMode } from "./desktopRuntime";
import { HttpTaskApiClient, type SocketFactory } from "./httpTaskApi";
import { ApiError, type Task } from "./task";

const task: Task = {
  id: "task_real",
  platform: "xhs",
  platformName: "小红书",
  crawlerType: "search",
  input: "真实接口",
  status: "pending",
  createdAt: "2026-08-20T00:00:00+00:00",
  startedAt: null,
  finishedAt: null,
  outputDirectory: "data/tasks/task_real",
  pid: null,
  exitCode: null,
  errorCode: null,
  errorMessage: null,
};

const response = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), {
  status,
  headers: { "Content-Type": "application/json" },
}));

const emptyResponse = (status = 204) => Promise.resolve(new Response(null, { status }));

const aiProfile = {
  id: "0123456789abcdef0123456789abcdef",
  name: "本地 OpenAI",
  provider: "openai",
  model: "gpt-4o-mini",
  baseUrl: null,
  timeoutSeconds: 60,
  enabled: true,
  credentialPresent: true,
  isDefault: true,
  createdAt: "2026-08-20T00:00:00+00:00",
  updatedAt: "2026-08-20T00:00:00+00:00",
} as const;

const aiProfileInput = {
  name: aiProfile.name,
  provider: aiProfile.provider,
  model: aiProfile.model,
  baseUrl: aiProfile.baseUrl,
  timeoutSeconds: aiProfile.timeoutSeconds,
  enabled: aiProfile.enabled,
  isDefault: aiProfile.isDefault,
} as const;

const aiSecret = "ai6-desktop-secret-DO-NOT-LEAK";

describe("HttpTaskApiClient", () => {
  it("maps HTTP tasks, authentication, and persisted logs", async () => {
    const fetcher = vi.fn<typeof fetch>()
      .mockImplementationOnce(() => response({ status: "ok", service: "mediacrawler-desktop", apiVersion: "1", scheduler: "running", activeTaskId: null }))
      .mockImplementationOnce(() => response([task]))
      .mockImplementationOnce(() => response({ taskId: task.id, lines: ["2026-08-20T00:00:00+00:00 STDERR redacted"] }));
    const client = new HttpTaskApiClient({ baseUrl: "http://127.0.0.1:8765", token: "session-secret" }, fetcher);

    expect((await client.health()).service).toBe("mediacrawler-desktop");
    expect((await client.listTasks())[0]).toEqual(task);
    expect(await client.getLogs(task.id)).toEqual([{ timestamp: "2026-08-20T00:00:00+00:00", source: "STDERR", message: "redacted" }]);

    const healthHeaders = new Headers(fetcher.mock.calls[0][1]?.headers);
    const taskHeaders = new Headers(fetcher.mock.calls[1][1]?.headers);
    expect(healthHeaders.has("Authorization")).toBe(false);
    expect(taskHeaders.get("Authorization")).toBe("Bearer session-secret");
    expect(String(fetcher.mock.calls[1][0])).not.toContain("session-secret");
  });

  it("maps API and network failures to stable errors", async () => {
    const unauthorized = new HttpTaskApiClient(
      { baseUrl: "http://127.0.0.1:8765", token: "wrong" },
      vi.fn<typeof fetch>().mockImplementation(() => response({ error: { code: "UNAUTHORIZED", message: "Authentication required." } }, 401)),
    );
    await expect(unauthorized.listTasks()).rejects.toMatchObject({ code: "UNAUTHORIZED", status: 401 });

    const offline = new HttpTaskApiClient(
      { baseUrl: "http://127.0.0.1:8765", token: "token" },
      vi.fn<typeof fetch>().mockRejectedValue(new TypeError("Failed to fetch")),
    );
    await expect(offline.listTasks()).rejects.toEqual(new ApiError("BACKEND_UNAVAILABLE", "无法连接本地服务。"));
  });

  it("uses authenticated result list, preview, export, and folder routes", async () => {
    const result = {
      id: "result_real", taskId: task.id, platform: "xhs", platformName: "小红书", crawlerType: "search", taskStatus: "completed",
      status: "available", discoveredAt: task.createdAt, errorMessage: null, recordCount: 1,
      datasets: [{ id: "dataset_real", type: "contents", format: "jsonl", recordCount: 1, parseErrors: 0 }],
    };
    const fetcher = vi.fn<typeof fetch>()
      .mockImplementationOnce(() => response([result]))
      .mockImplementationOnce(() => response({ datasetId: "dataset_real", offset: 0, limit: 50, total: 1, items: [] }))
      .mockImplementationOnce(() => response({ fileName: "result.jsonl", path: "data/result.jsonl", recordCount: 1 }))
      .mockImplementationOnce(() => response({ path: "data/xhs/jsonl" }));
    const client = new HttpTaskApiClient({ baseUrl: "http://127.0.0.1:8765", token: "session-secret" }, fetcher);

    expect((await client.listResults())[0].id).toBe("result_real");
    expect((await client.getResultRecords(task.id, "dataset_real")).total).toBe(1);
    expect((await client.exportResult(task.id, "dataset_real", "jsonl")).fileName).toBe("result.jsonl");
    expect((await client.openResultFolder(task.id)).path).toBe("data/xhs/jsonl");
    expect(fetcher.mock.calls.every((call) => new Headers(call[1]?.headers).get("Authorization") === "Bearer session-secret")).toBe(true);
  });

  it("uses authenticated account status and action routes", async () => {
    const account = {
      platform: "xhs", platformName: "小红书", profileId: "cdp_xhs_user_data_dir",
      status: "unknown", lastVerifiedAt: null, updatedAt: task.createdAt,
      errorCode: null, errorMessage: null, supportsLogout: true,
    };
    const fetcher = vi.fn<typeof fetch>()
      .mockImplementationOnce(() => response([account]))
      .mockImplementationOnce(() => response(account))
      .mockImplementationOnce(() => response({ ...account, status: "verifying" }))
      .mockImplementationOnce(() => response({ ...account, status: "waiting_login" }))
      .mockImplementationOnce(() => response({ ...account, status: "waiting_login" }))
      .mockImplementationOnce(() => response({ ...account, status: "logged_out" }));
    const client = new HttpTaskApiClient({ baseUrl: "http://127.0.0.1:8765", token: "session-secret" }, fetcher);

    expect((await client.listAccounts())[0].platform).toBe("xhs");
    await client.getAccount("xhs");
    await client.verifyAccount("xhs");
    await client.loginAccount("xhs");
    await client.reloginAccount("xhs");
    await client.logoutAccount("xhs");

    expect(fetcher.mock.calls.map((call) => String(call[0]))).toEqual([
      "http://127.0.0.1:8765/api/accounts",
      "http://127.0.0.1:8765/api/accounts/xhs",
      "http://127.0.0.1:8765/api/accounts/xhs/verify",
      "http://127.0.0.1:8765/api/accounts/xhs/login",
      "http://127.0.0.1:8765/api/accounts/xhs/relogin",
      "http://127.0.0.1:8765/api/accounts/xhs/logout",
    ]);
  });

  it("uses authenticated settings and diagnostics routes", async () => {
    const settings = {
      general: { language: "zh-CN", theme: "light", startBehavior: "dashboard" },
      browser: { mode: "managed", currentBrowser: "chrome", detectedBrowsers: [], managedProfiles: [] },
      data: { dataDirectory: "C:\\data", resultsDirectory: "C:\\engine\\data", exportDirectory: "C:\\data\\tasks\\<task-id>\\exports" },
      proxy: { mode: "none", url: "" },
      advanced: { defaultMaxItems: 3, commentsDefault: false, debugLogLevel: "info", backendPort: 8765 },
    } as const;
    const update = {
      general: settings.general,
      browser: { mode: settings.browser.mode },
      data: { dataDirectory: settings.data.dataDirectory, resultsDirectory: settings.data.resultsDirectory },
      proxy: settings.proxy,
      advanced: { defaultMaxItems: 3, commentsDefault: false, debugLogLevel: "info" as const },
    };
    const fetcher = vi.fn<typeof fetch>()
      .mockImplementationOnce(() => response(settings))
      .mockImplementationOnce(() => response(settings))
      .mockImplementationOnce(() => response({ tasks: 2, paths: 4 }))
      .mockImplementationOnce(() => response({ generatedAt: task.createdAt, overallStatus: "ok", checks: [] }))
      .mockImplementationOnce(() => response({ fileName: "diagnostics.json", content: "{}" }));
    const client = new HttpTaskApiClient({ baseUrl: "http://127.0.0.1:8765", token: "session-secret" }, fetcher);

    expect((await client.getSettings()).advanced.backendPort).toBe(8765);
    await client.updateSettings(update);
    expect((await client.clearData()).tasks).toBe(2);
    expect((await client.getDiagnostics()).overallStatus).toBe("ok");
    expect((await client.createDiagnosticsReport()).fileName).toBe("diagnostics.json");
    expect(fetcher.mock.calls.map((call) => [String(call[0]), call[1]?.method ?? "GET"])).toEqual([
      ["http://127.0.0.1:8765/api/settings", "GET"],
      ["http://127.0.0.1:8765/api/settings", "PUT"],
      ["http://127.0.0.1:8765/api/data/clear", "POST"],
      ["http://127.0.0.1:8765/api/diagnostics", "GET"],
      ["http://127.0.0.1:8765/api/diagnostics/report", "POST"],
    ]);
    expect(fetcher.mock.calls.every((call) => new Headers(call[1]?.headers).get("Authorization") === "Bearer session-secret")).toBe(true);
  });

  it("uses authenticated AI profile, credential, connection, and agent routes without leaking a credential", async () => {
    const connection = { provider: "openai", model: aiProfile.model, success: true, latencyMs: 18, errorCode: null };
    const agent = { text: "安全的最终答复", status: "completed", steps: 2, toolCallsCount: 1, errorCode: null, modelErrorCode: null };
    const fetcher = vi.fn<typeof fetch>()
      .mockImplementationOnce(() => response([aiProfile]))
      .mockImplementationOnce(() => response(aiProfile))
      .mockImplementationOnce(() => response(aiProfile))
      .mockImplementationOnce(() => response({ ...aiProfile, name: "更新后的模型" }))
      .mockImplementationOnce(() => emptyResponse())
      .mockImplementationOnce(() => response({ credentialPresent: true }))
      .mockImplementationOnce(() => response({ credentialPresent: false }))
      .mockImplementationOnce(() => response(connection))
      .mockImplementationOnce(() => response(agent));
    const client = new HttpTaskApiClient({ baseUrl: "http://127.0.0.1:8765", token: "session-secret" }, fetcher);

    const models = await client.listAiModels();
    expect(models).toEqual([aiProfile]);
    expect(await client.getAiModel(aiProfile.id)).toEqual(aiProfile);
    await client.createAiModel(aiProfileInput);
    await client.updateAiModel(aiProfile.id, { ...aiProfileInput, name: "更新后的模型" });
    await client.deleteAiModel(aiProfile.id);
    expect(await client.setAiModelCredential(aiProfile.id, aiSecret)).toEqual({ credentialPresent: true });
    expect(await client.deleteAiModelCredential(aiProfile.id)).toEqual({ credentialPresent: false });
    expect(await client.testAiModel(aiProfile.id)).toEqual(connection);
    expect(await client.runAiAgent({ prompt: "分析公开讨论趋势", modelProfileId: aiProfile.id })).toEqual(agent);

    expect(fetcher.mock.calls.map((call) => [String(call[0]), call[1]?.method ?? "GET"])).toEqual([
      ["http://127.0.0.1:8765/api/ai/models", "GET"],
      [`http://127.0.0.1:8765/api/ai/models/${aiProfile.id}`, "GET"],
      ["http://127.0.0.1:8765/api/ai/models", "POST"],
      [`http://127.0.0.1:8765/api/ai/models/${aiProfile.id}`, "PUT"],
      [`http://127.0.0.1:8765/api/ai/models/${aiProfile.id}`, "DELETE"],
      [`http://127.0.0.1:8765/api/ai/models/${aiProfile.id}/credential`, "PUT"],
      [`http://127.0.0.1:8765/api/ai/models/${aiProfile.id}/credential`, "DELETE"],
      [`http://127.0.0.1:8765/api/ai/models/${aiProfile.id}/test`, "POST"],
      ["http://127.0.0.1:8765/api/ai/agent/run", "POST"],
    ]);
    expect(JSON.parse(String(fetcher.mock.calls[2][1]?.body))).toEqual(aiProfileInput);
    expect(JSON.parse(String(fetcher.mock.calls[3][1]?.body))).toEqual({ ...aiProfileInput, name: "更新后的模型" });
    expect(JSON.parse(String(fetcher.mock.calls[5][1]?.body))).toEqual({ credential: aiSecret });
    expect(JSON.parse(String(fetcher.mock.calls[8][1]?.body))).toEqual({ prompt: "分析公开讨论趋势", modelProfileId: aiProfile.id });
    expect(fetcher.mock.calls.every((call) => new Headers(call[1]?.headers).get("Authorization") === "Bearer session-secret")).toBe(true);

    const outsideCredentialRequest = fetcher.mock.calls
      .filter((_, index) => index !== 5)
      .map((call) => JSON.stringify(call))
      .join("\n");
    expect(outsideCredentialRequest).not.toContain(aiSecret);
    expect(JSON.stringify(models)).not.toContain(aiSecret);
  });

  it("keeps AI API failures safe and stable", async () => {
    const fetcher = vi.fn<typeof fetch>().mockImplementation(() => response({
      error: { code: "MODEL_PROFILE_CREDENTIAL_REQUIRES_RESET", message: "请先删除已保存的 API Key，再修改提供商或 Endpoint。" },
    }, 409));
    const client = new HttpTaskApiClient({ baseUrl: "http://127.0.0.1:8765", token: "session-secret" }, fetcher);

    await expect(client.updateAiModel(aiProfile.id, aiProfileInput)).rejects.toMatchObject({
      code: "MODEL_PROFILE_CREDENTIAL_REQUIRES_RESET",
      status: 409,
    });
    expect(JSON.stringify(fetcher.mock.calls)).not.toContain(aiSecret);
  });

  it("uses authenticated Research routes", async () => {
    const research = {
      researchId: "research_real",
      question: "分析公开讨论趋势",
      depth: "standard",
      state: "queued",
      phase: "planning",
      createdAt: task.createdAt,
      updatedAt: task.createdAt,
      startedAt: null,
      finishedAt: null,
      allowedEngineIds: ["mediacrawler", "yt-dlp"],
      attempts: [{ engineId: "yt-dlp", engineVersion: "2026.08.19" }],
    };
    const resumable = { ...research, researchId: "research_paused", state: "paused", resumable: true, cancellable: false };
    const fetcher = vi.fn<typeof fetch>()
      .mockImplementationOnce(() => response(research, 202))
      .mockImplementationOnce(() => response({ items: [research], offset: 5, limit: 25, total: 1 }))
      .mockImplementationOnce(() => response(research))
      .mockImplementationOnce(() => response({ ...research, state: "cancelled", resumable: false, cancellable: false }))
      .mockImplementationOnce(() => response({ ...resumable, state: "queued", currentAttempt: 1, resumable: false, cancellable: true }));
    const client = new HttpTaskApiClient({ baseUrl: "http://127.0.0.1:8765", token: "session-secret" }, fetcher);
    const request = { question: research.question, depth: "standard" as const, connectionId: aiProfile.id, idempotencyKey: "research-request-1", allowedEngineIds: ["mediacrawler", "yt-dlp"] };

    expect((await client.createResearch(request)).researchId).toBe(research.researchId);
    expect((await client.listResearch(25, 5)).total).toBe(1);
    expect(await client.getResearch(research.researchId)).toMatchObject({
      question: research.question,
      allowedEngineIds: ["mediacrawler", "yt-dlp"],
      attempts: [{ engineId: "yt-dlp", engineVersion: "2026.08.19" }],
    });
    expect((await client.cancelResearch(research.researchId)).state).toBe("cancelled");
    expect((await client.resumeResearch(resumable.researchId)).currentAttempt).toBe(1);

    expect(fetcher.mock.calls.map((call) => [String(call[0]), call[1]?.method ?? "GET"])).toEqual([
      ["http://127.0.0.1:8765/api/research", "POST"],
      ["http://127.0.0.1:8765/api/research?limit=25&offset=5", "GET"],
      ["http://127.0.0.1:8765/api/research/research_real", "GET"],
      ["http://127.0.0.1:8765/api/research/research_real/cancel", "POST"],
      ["http://127.0.0.1:8765/api/research/research_paused/resume", "POST"],
    ]);
    expect(JSON.parse(String(fetcher.mock.calls[0][1]?.body))).toEqual(request);
    expect(fetcher.mock.calls.every((call) => new Headers(call[1]?.headers).get("Authorization") === "Bearer session-secret")).toBe(true);
  });

  it("leaves default resolution to the server and preserves safe Research input error codes", async () => {
    const fetcher = vi.fn<typeof fetch>()
      .mockImplementationOnce(() => response({ researchId: "research_default", state: "queued", createdAt: task.createdAt }, 202))
      .mockImplementationOnce(() => response({ error: { code: "RESEARCH_ALLOWED_ENGINES_EMPTY", message: "At least one engine must be allowed." } }, 400))
      .mockImplementationOnce(() => response({ error: { code: "RESEARCH_ENGINE_UNKNOWN", message: "Unknown allowed engine." } }, 400));
    const client = new HttpTaskApiClient({ baseUrl: "http://127.0.0.1:8765", token: "session-secret" }, fetcher);
    const request = { question: "默认冻结合同", depth: "standard" as const, idempotencyKey: "default-original-request" };
    await client.createResearch(request);
    expect(JSON.parse(String(fetcher.mock.calls[0][1]?.body))).not.toHaveProperty("allowedEngineIds");
    await expect(client.createResearch({ ...request, allowedEngineIds: [] })).rejects.toMatchObject({ code: "RESEARCH_ALLOWED_ENGINES_EMPTY", status: 400 });
    expect(JSON.parse(String(fetcher.mock.calls[1][1]?.body)).allowedEngineIds).toEqual([]);
    await expect(client.createResearch({ ...request, allowedEngineIds: ["unknown-fixture"] })).rejects.toMatchObject({ code: "RESEARCH_ENGINE_UNKNOWN", status: 400 });
  });

  it("uses authenticated engine catalog and catalog-only lifecycle routes", async () => {
    const engine = {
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
    };
    const installed = { ...engine, installationStatus: "installed", installedVersion: "2026.08.19" };
    const catalogEntry = { engineId: "yt-dlp", displayName: "yt-dlp", trustedSource: "https://pypi.org/project/yt-dlp/", channel: "stable", supportedOs: ["windows"], supportedArchitecture: ["x86_64"], licenseSpdx: "Unlicense", legalReviewRequired: false, currentVersion: "2026.08.19", versions: [] };
    const fetcher = vi.fn<typeof fetch>()
      .mockImplementationOnce(() => response([engine]))
      .mockImplementationOnce(() => response([catalogEntry]))
      .mockImplementationOnce(() => response(installed))
      .mockImplementationOnce(() => response({ ...installed, installedVersion: "2026.08.19" }))
      .mockImplementationOnce(() => response({ ...engine, installationStatus: "not_installed" }))
      .mockImplementationOnce(() => response({ ...installed, enabled: true }))
      .mockImplementationOnce(() => response({ ...installed, enabled: false }));
    const client = new HttpTaskApiClient({ baseUrl: "http://127.0.0.1:8765", token: "session-secret" }, fetcher);

    expect((await client.listEngines())[0].engineId).toBe("yt-dlp");
    expect((await client.getEngineCatalog())[0].currentVersion).toBe("2026.08.19");
    expect((await client.installEngine("yt-dlp")).installationStatus).toBe("installed");
    expect((await client.updateEngine("yt-dlp")).installedVersion).toBe("2026.08.19");
    expect((await client.uninstallEngine("yt-dlp")).installationStatus).toBe("not_installed");
    expect((await client.enableEngine("yt-dlp")).enabled).toBe(true);
    expect((await client.disableEngine("yt-dlp")).enabled).toBe(false);

    expect(fetcher.mock.calls.map((call) => [String(call[0]), call[1]?.method ?? "GET", String(call[1]?.body ?? "")])).toEqual([
      ["http://127.0.0.1:8765/api/engines", "GET", ""],
      ["http://127.0.0.1:8765/api/engine-catalog", "GET", ""],
      ["http://127.0.0.1:8765/api/engines/yt-dlp/install", "POST", "{}"],
      ["http://127.0.0.1:8765/api/engines/yt-dlp/update", "POST", "{}"],
      ["http://127.0.0.1:8765/api/engines/yt-dlp/uninstall", "POST", "{}"],
      ["http://127.0.0.1:8765/api/engines/yt-dlp/enable", "POST", "{}"],
      ["http://127.0.0.1:8765/api/engines/yt-dlp/disable", "POST", "{}"],
    ]);
    expect(fetcher.mock.calls.every((call) => new Headers(call[1]?.headers).get("Authorization") === "Bearer session-secret")).toBe(true);

    const conflict = new HttpTaskApiClient(
      { baseUrl: "http://127.0.0.1:8765", token: "session-secret" },
      vi.fn<typeof fetch>().mockImplementation(() => response({ error: { code: "ENGINE_TASKS_ACTIVE", message: "Engine cannot change while it owns a nonterminal task." } }, 409)),
    );
    await expect(conflict.uninstallEngine("yt-dlp")).rejects.toMatchObject({ code: "ENGINE_TASKS_ACTIVE", status: 409 });
  });

  it("uses WebSocket subprotocol auth, reconnects from a fresh snapshot, and cleans up", async () => {
    vi.useFakeTimers();
    const sockets: FakeSocket[] = [];
    const factory: SocketFactory = (url, protocols) => {
      const socket = new FakeSocket(url, protocols);
      sockets.push(socket);
      return socket;
    };
    const client = new HttpTaskApiClient(
      { baseUrl: "http://127.0.0.1:8765", token: "session-secret", reconnectDelaysMs: [10] },
      vi.fn<typeof fetch>().mockImplementation(() => response(task)),
      factory,
    );
    const events: string[] = [];
    const unsubscribe = client.subscribeTask(task.id, (event) => events.push(event.type));

    expect(sockets[0].protocols).toEqual(["mediacrawler", "session-secret"]);
    expect(sockets[0].url).not.toContain("session-secret");
    sockets[0].message({ type: "STATUS_CHANGED", taskId: task.id, timestamp: task.createdAt, data: { status: "running" } });
    sockets[0].message({ type: "UNKNOWN", taskId: task.id, timestamp: task.createdAt, data: {} });
    expect(events).toEqual(["STATUS_CHANGED"]);

    sockets[0].disconnect();
    await vi.advanceTimersByTimeAsync(10);
    expect(events).toContain("TASK_SNAPSHOT");
    expect(sockets).toHaveLength(2);
    unsubscribe();
    expect(sockets[1].closed).toBe(true);
    vi.useRealTimers();
  });

  it("selects real mode only for Tauri unless explicitly overridden", () => {
    expect(resolveApiMode(undefined, false)).toBe("mock");
    expect(resolveApiMode(undefined, true)).toBe("real");
    expect(resolveApiMode("mock", true)).toBe("mock");
    expect(resolveApiMode("real", false)).toBe("real");
  });
});

class FakeSocket {
  onmessage: ((event: MessageEvent) => void) | null = null;
  onclose: ((event: CloseEvent) => void) | null = null;
  closed = false;

  constructor(readonly url: string, readonly protocols: string[]) {}

  message(data: unknown) {
    this.onmessage?.(new MessageEvent("message", { data: JSON.stringify(data) }));
  }

  disconnect() {
    this.onclose?.(new CloseEvent("close"));
  }

  close() {
    this.closed = true;
  }
}
