import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { App as AntApp, ConfigProvider } from "antd";
import { describe, expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import App from "./App";
import { MockTaskApiClient } from "./mockTaskApi";
import { ResearchPane } from "./researchPane";
import { ApiError, type EngineDefinition, type Research } from "./task";
import { TaskApiProvider } from "./taskApi";

// Failure modes recorded before implementation: a frontend-computed default
// can expand permissions; fixed engine slots can lose a third trusted ID;
// explicit [] can accidentally mean default; duplicate/unknown-outcome submits
// can create extra Research; current Settings can overwrite historical IDs;
// remounts can lose server discovery; legacy null can invent past permissions;
// raw backend errors can leak secrets; late refreshes can overwrite newer detail;
// unmounted requests can update stale UI; adding Research can break legacy Agent.

function engine(engineId: string, enabled = true): EngineDefinition {
  return {
    engineId, displayName: engineId, description: "受信测试引擎", trustedSource: "bundled",
    supportedOs: ["windows"], supportedArchitecture: ["x86_64"], channel: "stable",
    installationType: "optional", installedVersion: "1", installationStatus: "installed",
    enabled, health: "healthy", adapterVersion: "1", licenseSpdx: null,
    legalReviewRequired: false, lastErrorCode: null, lastErrorMessage: null,
    capabilities: [{ platform: "bili", operation: "detail", media: false, requiresAccount: false, supportsCancel: true }],
  };
}

function clientWithThreeEngines() {
  return new MockTaskApiClient([], false, 10, [engine("engine-z"), engine("engine-a", false), engine("engine-w", false)]);
}

function renderPane(client: MockTaskApiClient) {
  return render(<MemoryRouter><ConfigProvider><AntApp><TaskApiProvider client={client}><ResearchPane /></TaskApiProvider></AntApp></ConfigProvider></MemoryRouter>);
}

async function ready(client: MockTaskApiClient) {
  const view = renderPane(client);
  await screen.findByText("engine-z (engine-z)");
  return view;
}

function enterQuestion(value = "对比公开资料中的不同观点") {
  fireEvent.change(screen.getByLabelText("持久研究问题"), { target: { value } });
}

async function detail() {
  const region = await screen.findByRole("region", { name: "Research 详情" });
  await within(region).findByText("创建时允许引擎");
  return region;
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((next, fail) => { resolve = next; reject = fail; });
  return { promise, resolve, reject };
}

describe("persistent Research pane", () => {
  it("shows every server engine, omits the default allowlist and displays the resolved frozen IDs", async () => {
    const client = clientWithThreeEngines();
    const create = vi.spyOn(client, "createResearch");
    await ready(client);
    expect(screen.getByText("engine-a (engine-a)")).toBeInTheDocument();
    expect(screen.getByText("engine-w (engine-w)")).toBeInTheDocument();
    enterQuestion();
    fireEvent.click(screen.getByRole("button", { name: "创建研究" }));
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1));
    expect(create.mock.calls[0][0]).toMatchObject({ question: "对比公开资料中的不同观点", depth: "standard", idempotencyKey: expect.any(String) });
    expect(Object.prototype.hasOwnProperty.call(create.mock.calls[0][0], "allowedEngineIds")).toBe(false);
    const region = await detail();
    expect(within(region).getByText("research_mock_0001")).toBeInTheDocument();
    expect(within(region).getByText("engine-z")).toBeInTheDocument();
    expect(within(region).queryByText("engine-a")).toBeNull();
    expect(within(region).getByText("排队中")).toBeInTheDocument();
    expect(within(region).getByText("规划中")).toBeInTheDocument();
  });

  it("submits exactly explicit generic IDs, including a trusted currently disabled engine", async () => {
    const client = clientWithThreeEngines();
    const create = vi.spyOn(client, "createResearch");
    await ready(client);
    enterQuestion();
    fireEvent.click(screen.getByLabelText("深入研究"));
    fireEvent.click(screen.getByLabelText("自选允许引擎"));
    fireEvent.click(screen.getByRole("checkbox", { name: "engine-z (engine-z)" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "engine-w (engine-w)" }));
    fireEvent.click(screen.getByRole("button", { name: "创建研究" }));
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1));
    expect(create.mock.calls[0][0].allowedEngineIds?.slice().sort()).toEqual(["engine-w", "engine-z"]);
    expect(create.mock.calls[0][0].depth).toBe("deep");
    const region = await detail();
    expect(within(region).getByText("engine-z")).toBeInTheDocument();
    expect(within(region).getByText("engine-w")).toBeInTheDocument();
    expect(within(region).queryByText("engine-a")).toBeNull();
  });

  it("blocks empty questions and explicit empty selections before calling the server", async () => {
    const client = clientWithThreeEngines();
    const create = vi.spyOn(client, "createResearch");
    await ready(client);
    fireEvent.click(screen.getByRole("button", { name: "创建研究" }));
    expect(await screen.findByText("请输入研究问题")).toBeInTheDocument();
    enterQuestion();
    fireEvent.click(screen.getByLabelText("自选允许引擎"));
    fireEvent.click(screen.getByRole("button", { name: "创建研究" }));
    expect(await screen.findByText("请至少选择一个允许引擎，或使用服务端默认范围。" )).toBeInTheDocument();
    expect(create).not.toHaveBeenCalled();
  });

  it("keeps a persisted historical snapshot after Settings changes and discovers it on remount", async () => {
    const client = clientWithThreeEngines();
    const created = await client.createResearch({ question: "已有研究", depth: "standard", idempotencyKey: "existing", allowedEngineIds: ["engine-a", "engine-z"] });
    const get = vi.spyOn(client, "getResearch");
    const first = await ready(client);
    fireEvent.click(screen.getByRole("button", { name: `打开 ${created.researchId}` }));
    let region = await detail();
    expect(within(region).getByText("engine-a")).toBeInTheDocument();
    expect(within(region).getByText("engine-z")).toBeInTheDocument();
    client.setEngineState("engine-a", { enabled: false, health: "unhealthy" });
    client.setEngineState("engine-w", { enabled: true });
    fireEvent.click(screen.getByRole("button", { name: "刷新研究" }));
    await waitFor(() => expect(get).toHaveBeenCalledTimes(2));
    region = await detail();
    expect(within(region).getByText("engine-a")).toBeInTheDocument();
    expect(within(region).getByText("engine-z")).toBeInTheDocument();
    expect(within(region).queryByText("engine-w")).toBeNull();
    first.unmount();
    await ready(client);
    fireEvent.click(screen.getByRole("button", { name: `打开 ${created.researchId}` }));
    region = await detail();
    expect(within(region).getByText(created.researchId)).toBeInTheDocument();
    expect(within(region).getByText("engine-a")).toBeInTheDocument();
    expect(within(region).getByText("engine-z")).toBeInTheDocument();
    expect(get).toHaveBeenLastCalledWith(created.researchId);
  });

  it("loads an existing ID from the server and labels legacy null as an unknown historical snapshot", async () => {
    const client = clientWithThreeEngines();
    const created = await client.createResearch({ question: "历史研究", depth: "standard", idempotencyKey: "legacy" });
    const stored = await client.getResearch(created.researchId);
    vi.spyOn(client, "getResearch").mockResolvedValue({ ...stored, allowedEngineIds: null });
    await ready(client);
    fireEvent.change(screen.getByLabelText("Research ID"), { target: { value: created.researchId } });
    fireEvent.click(screen.getByRole("button", { name: "加载 Research" }));
    const region = await detail();
    expect(within(region).getByText("历史记录未保存允许引擎快照，无法确定创建时范围。" )).toBeInTheDocument();
    expect(within(region).queryByText("engine-z")).toBeNull();
  });

  it("maps unknown engine rejection to fixed text without rendering backend internals", async () => {
    const client = clientWithThreeEngines();
    vi.spyOn(client, "createResearch").mockRejectedValue(new ApiError("RESEARCH_ENGINE_UNKNOWN", "Traceback C:\\private token=secret-review", 400));
    await ready(client);
    enterQuestion();
    fireEvent.click(screen.getByRole("button", { name: "创建研究" }));
    expect(await screen.findByText("所选引擎不在受信目录中，请刷新后重新选择。" )).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/Traceback|private|secret-review/);
  });

  it("blocks duplicate submits and retries an unknown transport outcome with the same original request", async () => {
    const client = clientWithThreeEngines();
    const pending = deferred<Awaited<ReturnType<typeof client.createResearch>>>();
    const originalCreate = client.createResearch.bind(client);
    const create = vi.spyOn(client, "createResearch").mockImplementationOnce(() => pending.promise);
    await ready(client);
    enterQuestion("原始问题");
    const button = screen.getByRole("button", { name: "创建研究" });
    fireEvent.click(button);
    fireEvent.click(button);
    expect(create).toHaveBeenCalledTimes(1);
    expect(screen.getByLabelText("持久研究问题")).toBeDisabled();
    const persisted = await originalCreate(create.mock.calls[0][0]);
    // A late HTTP failure after persistence must not generate a new request key.
    pending.reject(new ApiError("BACKEND_UNAVAILABLE", "secret-review raw error", 0));
    expect(await screen.findByText("创建结果尚未确认；重试会使用原请求，避免重复创建。" )).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "重试原请求" }));
    await waitFor(() => expect(create).toHaveBeenCalledTimes(2));
    expect(create.mock.calls[1][0]).toEqual(create.mock.calls[0][0]);
    expect(create.mock.calls[1][0].question).toBe("原始问题");
    expect((await client.listResearch()).total).toBe(1);
    expect(within(await detail()).getByText(persisted.researchId)).toBeInTheDocument();
    expect(document.body.textContent).not.toContain("secret-review");
  });

  it.each([
    new Error("Traceback Authorization=secret-review"),
    new ApiError("UNKNOWN_secret-review", "Traceback Authorization=secret-review", 500),
  ])("never exposes unrecognized error payloads (%s)", async (reason) => {
    const client = clientWithThreeEngines();
    vi.spyOn(client, "listResearch").mockRejectedValueOnce(reason);
    renderPane(client);
    expect(await screen.findByText("操作未完成，请检查本地服务后重试。" )).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/Traceback|Authorization|secret-review/);
  });

  it("ignores an older detail response after loading another Research", async () => {
    const client = clientWithThreeEngines();
    const one = await client.createResearch({ question: "一", depth: "standard", idempotencyKey: "one", allowedEngineIds: ["engine-z"] });
    const two = await client.createResearch({ question: "二", depth: "standard", idempotencyKey: "two", allowedEngineIds: ["engine-a"] });
    const old = await client.getResearch(one.researchId);
    const originalGet = client.getResearch.bind(client);
    const pending = deferred<Research>();
    const get = vi.spyOn(client, "getResearch").mockImplementation((id) => id === one.researchId ? pending.promise : originalGet(id));
    await ready(client);
    fireEvent.click(screen.getByRole("button", { name: `打开 ${one.researchId}` }));
    await waitFor(() => expect(get).toHaveBeenCalledWith(one.researchId));
    fireEvent.click(screen.getByRole("button", { name: `打开 ${two.researchId}` }));
    const region = await detail();
    expect(within(region).getByText(two.researchId)).toBeInTheDocument();
    pending.resolve(old);
    await waitFor(() => expect(within(region).queryByText(one.researchId)).toBeNull());
    expect(within(region).getByText("engine-a")).toBeInTheDocument();
    expect(within(region).queryByText("engine-z")).toBeNull();
  });

  it("discards a pending detail response after unmount and fetches server state on a fresh mount", async () => {
    const client = clientWithThreeEngines();
    const created = await client.createResearch({ question: "重新打开", depth: "standard", idempotencyKey: "reopen", allowedEngineIds: ["engine-z"] });
    const stored = await client.getResearch(created.researchId);
    const pending = deferred<Research>();
    vi.spyOn(client, "getResearch").mockImplementationOnce(() => pending.promise);
    const first = await ready(client);
    fireEvent.click(screen.getByRole("button", { name: `打开 ${created.researchId}` }));
    first.unmount();
    await ready(client);
    fireEvent.click(screen.getByRole("button", { name: `打开 ${created.researchId}` }));
    const region = await detail();
    pending.resolve({ ...stored, allowedEngineIds: ["obsolete"] });
    await waitFor(() => expect(within(region).queryByText("obsolete")).toBeNull());
    expect(within(region).getByText("engine-z")).toBeInTheDocument();
  });

  it("provides persistent Research and retains the separate one-shot Agent form", async () => {
    window.location.hash = "#/research";
    const view = render(<App client={new MockTaskApiClient([], false)} />);
    expect(await screen.findByRole("button", { name: "创建研究" })).toBeInTheDocument();
    expect(screen.getByLabelText("持久研究问题")).toBeInTheDocument();
    expect(screen.getByLabelText("自动工具研究")).toBeInTheDocument();
    view.unmount();
    window.location.hash = "#/ai";
    render(<App client={new MockTaskApiClient([], false)} />);
    expect(await screen.findByRole("button", { name: /运行 AI/ })).toBeInTheDocument();
  });
});
