import { describe, expect, it, vi } from "vitest";
import { MockTaskApiClient } from "./mockTaskApi";
import { researchEngineSnapshot, type CreateTaskRequest } from "./task";

const request: CreateTaskRequest = {
  platform: "xhs",
  crawlerType: "search",
  input: "人工智能",
  loginType: "qrcode",
  maxItems: 100,
  comments: true,
  subComments: false,
  saveOption: "jsonl",
  headless: false,
};

describe("MockTaskApiClient", () => {
  it("creates pending tasks and completes the simulated lifecycle", async () => {
    vi.useFakeTimers();
    const client = new MockTaskApiClient([], true, 10);
    const task = await client.createTask(request);
    expect(task.status).toBe("pending");
    expect((await client.startTask(task.id)).status).toBe("queued");
    await vi.advanceTimersByTimeAsync(50);
    expect((await client.getTask(task.id)).status).toBe("completed");
    expect((await client.getLogs(task.id)).map((line) => line.source)).toContain("STDOUT");
    vi.useRealTimers();
  });

  it("stops active tasks, emits logs, and cleans subscriptions", async () => {
    const client = new MockTaskApiClient([], false);
    const task = await client.createTask(request);
    const events: string[] = [];
    const unsubscribe = client.subscribeTask(task.id, (event) => events.push(event.type));
    await client.startTask(task.id);
    client.advanceTask(task.id, "running");
    expect((await client.stopTask(task.id)).status).toBe("stopping");
    client.advanceTask(task.id, "cancelled");
    expect((await client.getTask(task.id)).status).toBe("cancelled");
    unsubscribe();
    expect(client.subscriberCount(task.id)).toBe(0);
    expect(events).toContain("STATUS_CHANGED");
  });

  it("does not resume scheduled work after stop", async () => {
    vi.useFakeTimers();
    const client = new MockTaskApiClient([], true, 10);
    const task = await client.createTask(request);
    await client.startTask(task.id);
    await client.stopTask(task.id);
    await vi.advanceTimersByTimeAsync(100);
    expect((await client.getTask(task.id)).status).toBe("cancelled");
    vi.useRealTimers();
  });

  it("supports a deterministic failure", async () => {
    vi.useFakeTimers();
    const client = new MockTaskApiClient([], true, 10);
    const task = await client.createTask(request);
    client.failNextTask();
    await client.startTask(task.id);
    await vi.advanceTimersByTimeAsync(50);
    const failed = await client.getTask(task.id);
    expect(failed.status).toBe("failed");
    expect(failed.errorCode).toBe("PROCESS_CRASH");
    expect((await client.getLogs(task.id)).some((line) => line.source === "STDERR")).toBe(true);
    vi.useRealTimers();
  });

  it("supports persisted Research creation and cancellation", async () => {
    const client = new MockTaskApiClient([], false);
    const request = { question: "分析公开讨论趋势", depth: "standard" as const, idempotencyKey: "research-request-1" };
    const created = await client.createResearch(request);

    expect((await client.createResearch(request)).researchId).toBe(created.researchId);
    expect((await client.listResearch()).items).toHaveLength(1);
    expect((await client.cancelResearch(created.researchId)).state).toBe("cancelled");
    await expect(client.resumeResearch(created.researchId)).rejects.toMatchObject({ code: "RESEARCH_INVALID_STATE" });
  });
});

  it("supports the trusted catalog and a fresh not-installed optional engine", async () => {
    const client = new MockTaskApiClient([], false);
    const engines = await client.listEngines();
    expect(engines.map((engine) => engine.engineId)).toEqual(["mediacrawler", "yt-dlp"]);

    const builtIn = engines[0];
    expect(builtIn.installationType).toBe("bundled");
    expect(builtIn.installationStatus).toBe("installed");
    expect(builtIn.health).toBe("healthy");

    const optional = engines[1];
    expect(optional.installationType).toBe("optional");
    expect(optional.installationStatus).toBe("not_installed");
    expect(optional.enabled).toBe(false);
    expect(optional.capabilities).toEqual([{ platform: "bili", operation: "detail", media: false, requiresAccount: false, supportsCancel: true }]);

    const catalog = await client.getEngineCatalog();
    expect(catalog[0].currentVersion).toBe("2026.08.19");
    expect(catalog[0].versions.map((version) => version.version)).toEqual(["2026.08.19", "2026.07.04"]);
  });

  it("installs, keeps the optional engine disabled after first install, and enables/disables it", async () => {
    vi.useFakeTimers();
    const client = new MockTaskApiClient([], true, 10);
    const installing = client.installEngine("yt-dlp");
    expect((await client.listEngines())[1].installationStatus).toBe("installing");
    await vi.advanceTimersByTimeAsync(100);
    const installed = await installing;
    expect(installed.installationStatus).toBe("installed");
    expect(installed.installedVersion).toBe("2026.08.19");
    expect(installed.enabled).toBe(false);
    vi.useRealTimers();

    await expect(client.enableEngine("yt-dlp")).resolves.toMatchObject({ enabled: true });
    await expect(client.disableEngine("yt-dlp")).resolves.toMatchObject({ enabled: false });
    await expect(client.enableEngine("mediacrawler")).rejects.toMatchObject({ code: "ENGINE_UNKNOWN" });
    await expect(client.installEngine("mediacrawler")).rejects.toMatchObject({ code: "ENGINE_UNKNOWN" });
  });

  it("fails a fresh install without registering a phantom engine", async () => {
    vi.useFakeTimers();
    const client = new MockTaskApiClient([], true, 10);
    client.failNextEngineInstall();
    const installing = client.installEngine("yt-dlp");
    const rejection = expect(installing).rejects.toMatchObject({ code: "ENGINE_DOWNLOAD_FAILED" });
    await vi.advanceTimersByTimeAsync(100);
    await rejection;
    const engine = (await client.listEngines())[1];
    expect(engine.installationStatus).toBe("failed");
    expect(engine.installedVersion).toBeNull();
    expect(engine.enabled).toBe(false);
    expect(engine.lastErrorCode).toBe("ENGINE_DOWNLOAD_FAILED");
    vi.useRealTimers();
  });

  it("updates an outdated engine and keeps the old working version on a failed update", async () => {
    vi.useFakeTimers();
    const client = new MockTaskApiClient([], true, 10);
    client.setEngineState("yt-dlp", { installationStatus: "installed", installedVersion: "2026.07.04", enabled: true, health: "healthy" });

    client.failNextEngineUpdate();
    const failedUpdate = client.updateEngine("yt-dlp");
    const updateRejection = expect(failedUpdate).rejects.toMatchObject({ code: "ENGINE_INTEGRITY_FAILED" });
    expect((await client.listEngines())[1].installationStatus).toBe("updating");
    await vi.advanceTimersByTimeAsync(100);
    await updateRejection;
    const rolledBack = (await client.listEngines())[1];
    expect(rolledBack.installationStatus).toBe("installed");
    expect(rolledBack.installedVersion).toBe("2026.07.04");
    expect(rolledBack.enabled).toBe(true);

    const updating = client.updateEngine("yt-dlp");
    await vi.advanceTimersByTimeAsync(100);
    const updated = await updating;
    expect(updated.installedVersion).toBe("2026.08.19");
    expect(updated.enabled).toBe(true);
    vi.useRealTimers();
  });

  it("rejects uninstall while the engine owns active work and uninstalls cleanly afterwards", async () => {
    vi.useFakeTimers();
    const client = new MockTaskApiClient([], true, 10);
    client.setEngineState("yt-dlp", { installationStatus: "installed", installedVersion: "2026.08.19", enabled: true, health: "healthy" });

    client.rejectNextEngineUninstall();
    await expect(client.uninstallEngine("yt-dlp")).rejects.toMatchObject({ code: "ENGINE_TASKS_ACTIVE", status: 409 });
    expect((await client.listEngines())[1].installationStatus).toBe("installed");

    const uninstalling = client.uninstallEngine("yt-dlp");
    expect((await client.listEngines())[1].installationStatus).toBe("uninstalling");
    await vi.advanceTimersByTimeAsync(100);
    const uninstalled = await uninstalling;
    expect(uninstalled.installationStatus).toBe("not_installed");
    expect(uninstalled.installedVersion).toBeNull();
    expect(uninstalled.enabled).toBe(false);
    expect(uninstalled.health).toBe("unknown");
    vi.useRealTimers();
  });

  it("keeps enablement separate from health and rejects enablement when not installed", async () => {
    const client = new MockTaskApiClient([], false);
    client.setEngineState("yt-dlp", { installationStatus: "installed", installedVersion: "2026.08.19", enabled: true, health: "unhealthy" });
    const engine = (await client.listEngines())[1];
    expect(engine.enabled).toBe(true);
    expect(engine.health).toBe("unhealthy");
    expect(engine.installationStatus).toBe("installed");

    await expect(client.enableEngine("mediacrawler")).rejects.toMatchObject({ code: "ENGINE_UNKNOWN" });
    client.setEngineState("yt-dlp", { installationStatus: "not_installed", installedVersion: null, enabled: false });
    await expect(client.enableEngine("yt-dlp")).rejects.toMatchObject({ code: "ENGINE_NOT_INSTALLED", status: 409 });
  });

  it("freezes the allowed engine snapshot on Research creation", async () => {
    const client = new MockTaskApiClient([], false);
    const request = { question: "分析公开讨论趋势", depth: "standard" as const, idempotencyKey: "research-request-engines", allowedEngineIds: ["yt-dlp", "mediacrawler", "yt-dlp"] };
    const created = await client.createResearch(request);
    const research = await client.getResearch(created.researchId);
    expect(research.allowedEngineIds).toEqual(["mediacrawler", "yt-dlp"]);

    // The snapshot is a read-only projection: cancellation/resume never alter it.
    const snapshot = researchEngineSnapshot(research);
    snapshot!.push("phantom");
    expect(researchEngineSnapshot(await client.getResearch(created.researchId))).toEqual(["mediacrawler", "yt-dlp"]);
    await client.cancelResearch(created.researchId);
    expect((await client.getResearch(created.researchId)).allowedEngineIds).toEqual(["mediacrawler", "yt-dlp"]);

    // The same key with a different allowlist is an idempotency conflict.
    await expect(client.createResearch({ ...request, allowedEngineIds: ["mediacrawler"] })).rejects.toMatchObject({ code: "RESEARCH_IDEMPOTENCY_CONFLICT" });
  });

describe("Research creation engine contract", () => {
  it("freezes the server default once and replays the original request after registry changes", async () => {
    const client = new MockTaskApiClient([], false);
    const request = { question: "冻结默认引擎", depth: "standard" as const, idempotencyKey: "default-frozen" };
    const created = await client.createResearch(request);
    expect((await client.getResearch(created.researchId)).allowedEngineIds).toEqual(["mediacrawler"]);
    client.setEngineState("yt-dlp", { installationStatus: "installed", installedVersion: "2026.08.19", enabled: true, health: "healthy" });
    expect((await client.createResearch(request)).researchId).toBe(created.researchId);
    expect((await client.getResearch(created.researchId)).allowedEngineIds).toEqual(["mediacrawler"]);
    const later = await client.createResearch({ ...request, idempotencyKey: "later-default" });
    expect((await client.getResearch(later.researchId)).allowedEngineIds).toEqual(["mediacrawler", "yt-dlp"]);
    await expect(client.createResearch({ ...request, allowedEngineIds: ["mediacrawler"] })).rejects.toMatchObject({ code: "RESEARCH_IDEMPOTENCY_CONFLICT" });
  });

  it("rejects empty or unknown IDs before persistence and before returning an existing key", async () => {
    const client = new MockTaskApiClient([], false);
    const request = { question: "校验允许集合", depth: "standard" as const, idempotencyKey: "invalid-selection" };
    await expect(client.createResearch({ ...request, allowedEngineIds: [] })).rejects.toMatchObject({ code: "RESEARCH_ALLOWED_ENGINES_EMPTY", status: 400 });
    await expect(client.createResearch({ ...request, allowedEngineIds: ["unknown-fixture"] })).rejects.toMatchObject({ code: "RESEARCH_ENGINE_UNKNOWN", status: 400 });
    expect((await client.listResearch()).total).toBe(0);
    const created = await client.createResearch(request);
    await expect(client.createResearch({ ...request, allowedEngineIds: [] })).rejects.toMatchObject({ code: "RESEARCH_ALLOWED_ENGINES_EMPTY" });
    await expect(client.createResearch({ ...request, allowedEngineIds: ["unknown-fixture"] })).rejects.toMatchObject({ code: "RESEARCH_ENGINE_UNKNOWN" });
    expect((await client.listResearch()).items.map((item) => item.researchId)).toEqual([created.researchId]);
  });

  it("allows explicit trusted unavailable IDs but never changes their historical set", async () => {
    const client = new MockTaskApiClient([], false);
    const created = await client.createResearch({ question: "显式受信引擎", depth: "deep", idempotencyKey: "explicit-unavailable", allowedEngineIds: ["yt-dlp"] });
    expect((await client.getResearch(created.researchId)).allowedEngineIds).toEqual(["yt-dlp"]);
    client.setEngineState("yt-dlp", { installationStatus: "installed", enabled: false, health: "unhealthy" });
    expect((await client.getResearch(created.researchId)).allowedEngineIds).toEqual(["yt-dlp"]);
  });

  it("rejects a new default with no eligible engines while still replaying a prior frozen request", async () => {
    const client = new MockTaskApiClient([], false);
    const request = { question: "默认集合故障", depth: "standard" as const, idempotencyKey: "prior-default" };
    const created = await client.createResearch(request);
    client.setEngineState("mediacrawler", { health: "unhealthy" });
    expect((await client.createResearch(request)).researchId).toBe(created.researchId);
    await expect(client.createResearch({ ...request, idempotencyKey: "no-eligible-default" })).rejects.toMatchObject({ code: "RESEARCH_ENGINES_UNAVAILABLE", status: 409 });
    expect((await client.listResearch()).total).toBe(1);
  });
});
