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
