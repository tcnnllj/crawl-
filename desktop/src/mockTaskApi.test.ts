import { describe, expect, it, vi } from "vitest";
import { MockTaskApiClient } from "./mockTaskApi";
import type { CreateTaskRequest } from "./task";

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
