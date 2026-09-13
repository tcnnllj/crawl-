import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { App as AntApp, ConfigProvider } from "antd";
import { describe, expect, it, vi } from "vitest";
import App from "./App";
import { StatusTag } from "./components";
import { MockTaskApiClient } from "./mockTaskApi";
import { AiModelSettings } from "./pages";
import { ApiError, type AgentRunResponse, taskStatuses } from "./task";
import { TaskApiProvider } from "./taskApi";

const aiSecret = "ai6-desktop-secret-DO-NOT-LEAK";

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((next) => { resolve = next; });
  return { promise, resolve };
}

function cardFor(text: string) {
  const card = screen.getByText(text).closest(".ant-card");
  if (!(card instanceof HTMLElement)) throw new Error(`Card for ${text} is missing`);
  return card;
}

function storageText(storage: Storage) {
  return Array.from({ length: storage.length }, (_, index) => storage.getItem(storage.key(index) ?? "") ?? "").join("\n");
}

function renderAiModelSettings(client: MockTaskApiClient) {
  return render(<ConfigProvider><AntApp><TaskApiProvider client={client}><AiModelSettings /></TaskApiProvider></AntApp></ConfigProvider>);
}

const request = {
  platform: "xhs" as const,
  crawlerType: "search" as const,
  input: "状态测试",
  loginType: "qrcode" as const,
  maxItems: 10,
  comments: true,
  subComments: false,
  saveOption: "jsonl" as const,
  headless: false,
};

describe("desktop app", () => {
  it("renders the shell, navigation, and an empty dashboard", async () => {
    render(<App client={new MockTaskApiClient([], false)} />);
    expect(screen.getByText("MediaCrawler")).toBeInTheDocument();
    expect(screen.getByText("新建任务")).toBeInTheDocument();
    expect(screen.getByText("结果中心")).toBeInTheDocument();
    expect(await screen.findByText("暂无任务")).toBeInTheDocument();
  });

  it("creates a pending task from the form and opens its detail", async () => {
    window.location.hash = "#/new";
    render(<App client={new MockTaskApiClient([], false)} />);
    fireEvent.change(await screen.findByLabelText("关键词"), { target: { value: "人工智能" } });
    fireEvent.click(screen.getByRole("button", { name: /创建任务/ }));
    await waitFor(() => expect(screen.getByText("任务详情")).toBeInTheDocument());
    expect(screen.getByText("待启动")).toBeInTheDocument();
    expect(screen.getByText("人工智能")).toBeInTheDocument();
  });

  it.each([
    ["指定内容", "内容 ID / 内容链接", "detail"],
    ["指定作者", "作者 ID / 作者主页链接", "creator"],
  ] as const)("creates an XHS %s request from the matching field", async (option, label, crawlerType) => {
    window.location.hash = "#/new";
    const client = new MockTaskApiClient([], false);
    const create = vi.spyOn(client, "createTask");
    render(<App client={client} />);

    fireEvent.mouseDown(await screen.findByLabelText("采集模式"));
    fireEvent.click(await screen.findByText(option));
    fireEvent.change(await screen.findByLabelText(label), { target: { value: "public-target" } });
    fireEvent.click(screen.getByRole("button", { name: /创建任务/ }));

    await waitFor(() => expect(create).toHaveBeenCalledWith(expect.objectContaining({
      platform: "xhs",
      crawlerType,
      input: "public-target",
      loginType: "qrcode",
      maxItems: 3,
      comments: false,
      subComments: false,
      saveOption: "jsonl",
      headless: false,
    })));
  });

  it("builds a Bilibili request from registry capabilities", async () => {
    window.location.hash = "#/new";
    const client = new MockTaskApiClient([], false);
    const create = vi.spyOn(client, "createTask");
    render(<App client={client} />);

    fireEvent.mouseDown(await screen.findByLabelText("平台"));
    for (const name of ["抖音", "快手", "微博", "百度贴吧", "知乎"]) {
      expect(await screen.findByText(name)).toBeInTheDocument();
    }
    fireEvent.click(await screen.findByText("哔哩哔哩"));
    await waitFor(() => expect(screen.getByLabelText("最大采集数量")).toHaveValue("20"));
    fireEvent.mouseDown(screen.getByLabelText("采集模式"));
    expect(screen.queryByText("指定作者")).not.toBeInTheDocument();
    fireEvent.change(await screen.findByLabelText("关键词"), { target: { value: "public query" } });
    fireEvent.click(screen.getByRole("button", { name: /创建任务/ }));

    await waitFor(() => expect(create).toHaveBeenCalledWith(expect.objectContaining({
      platform: "bili",
      crawlerType: "search",
      loginType: "qrcode",
      maxItems: 20,
    })));
  });

  it("clamps max items when the crawler mode changes", async () => {
    window.location.hash = "#/new";
    render(<App client={new MockTaskApiClient([], false)} />);

    fireEvent.mouseDown(await screen.findByLabelText("平台"));
    fireEvent.click(await screen.findByText("哔哩哔哩"));
    await waitFor(() => expect(screen.getByLabelText("最大采集数量")).toHaveValue("20"));
    fireEvent.mouseDown(screen.getByLabelText("采集模式"));
    fireEvent.click(await screen.findByText("指定内容"));
    const maxItems = screen.getByLabelText("最大采集数量");
    fireEvent.input(maxItems, { target: { value: "1" } });
    fireEvent.blur(maxItems);
    fireEvent.mouseDown(screen.getByLabelText("采集模式"));
    fireEvent.click(await screen.findByRole("option", { name: "关键词搜索" }));

    await waitFor(() => expect(screen.getByLabelText("最大采集数量")).toHaveValue("20"));
  });

  it("clamps platform limits while preserving a legal value", async () => {
    window.location.hash = "#/new";
    const client = new MockTaskApiClient([], false);
    const platforms = await client.listPlatforms();
    const douyin = platforms.find((item) => item.id === "dy");
    if (!douyin) throw new Error("Douyin mock platform is missing");
    douyin.limits.maxItems = 15;
    vi.spyOn(client, "listPlatforms").mockResolvedValue(platforms);
    render(<App client={client} />);

    fireEvent.change(await screen.findByLabelText("最大采集数量"), { target: { value: "100" } });
    fireEvent.mouseDown(screen.getByLabelText("平台"));
    fireEvent.click(await screen.findByText("抖音"));
    await waitFor(() => expect(screen.getByLabelText("最大采集数量")).toHaveValue("15"));
    fireEvent.mouseDown(screen.getByLabelText("平台"));
    fireEvent.click(await screen.findByText("小红书"));
    await waitFor(() => expect(screen.getByLabelText("最大采集数量")).toHaveValue("15"));
  });

  it("shows browser login instructions for an XHS waiting task", async () => {
    window.location.hash = "#/tasks/task_mock_login";
    render(<App client={new MockTaskApiClient()} />);
    expect((await screen.findAllByText("等待登录")).length).toBeGreaterThan(0);
    expect(screen.getByText("请在已打开的浏览器中完成小红书登录。登录完成后任务会自动继续。")).toBeInTheDocument();
  });

  it("renders failed task details and logs without crashing", async () => {
    window.location.hash = "#/tasks/task_mock_failed";
    render(<App client={new MockTaskApiClient()} />);
    expect((await screen.findAllByText("PROCESS_CRASH")).length).toBeGreaterThan(0);
    expect(screen.getByText("采集进程异常退出")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: /日志/ }));
    expect(await screen.findByText("STDERR")).toBeInTheDocument();
  });

  it("retries a terminal task result until archival completes", async () => {
    window.location.hash = "#/tasks/task_mock_completed";
    const client = new MockTaskApiClient();
    const archivedResult = client.getTaskResult.bind(client);
    let attempts = 0;
    vi.spyOn(client, "getTaskResult").mockImplementation((id) => {
      attempts += 1;
      return attempts < 3
        ? Promise.reject(new Error("result archival is still pending"))
        : archivedResult(id);
    });

    render(<App client={client} />);

    await waitFor(() => expect(attempts).toBeGreaterThanOrEqual(3), { timeout: 2_000 });
    expect(await screen.findByRole("tab", { name: /结果 \(1\)/ })).toBeInTheDocument();
  });

  it("browses a persisted result and opens its sanitized record", async () => {
    window.location.hash = "#/results?task=task_mock_completed";
    render(<App client={new MockTaskApiClient()} />);
    expect((await screen.findAllByText("结果中心")).length).toBeGreaterThan(0);
    expect(await screen.findByText("任务结果 · task_mock_completed")).toBeInTheDocument();
    expect(await screen.findByText("人工智能入门")).toBeInTheDocument();
    fireEvent.click(screen.getByText("人工智能入门"));
    expect(await screen.findByText("原始记录（已脱敏）")).toBeInTheDocument();
    expect(screen.getByText(/"xsec_token": "\*\*\*"/)).toBeInTheDocument();
  });

  it("clears the previous task records when selecting a missing result", async () => {
    const client = new MockTaskApiClient();
    const [available] = await client.listResults();
    vi.spyOn(client, "listResults").mockResolvedValue([
      available,
      { ...available, id: "result_mock_missing", taskId: "task_mock_missing", status: "missing" },
    ]);
    window.location.hash = "#/results?task=task_mock_completed";
    render(<App client={client} />);

    expect(await screen.findByText("人工智能入门")).toBeInTheDocument();
    const button = screen.getByText("task_mock_missing").closest("tr")?.querySelector("button");
    expect(button).not.toBeNull();
    fireEvent.click(button!);

    expect(await screen.findByText("任务结果 · task_mock_missing")).toBeInTheDocument();
    expect(screen.getByText("结果文件已不存在")).toBeInTheDocument();
    expect(screen.queryByText("人工智能入门")).not.toBeInTheDocument();
  });

  it("manages reusable platform sessions from the account center", async () => {
    window.location.hash = "#/accounts";
    const client = new MockTaskApiClient([], false);
    const verify = vi.spyOn(client, "verifyAccount");
    render(<App client={client} />);

    expect(await screen.findByText("cdp_xhs_user_data_dir")).toBeInTheDocument();
    expect(screen.getByText("cdp_bili_user_data_dir")).toBeInTheDocument();
    fireEvent.click(screen.getAllByRole("button", { name: "验证状态" })[0]);
    await waitFor(() => expect(verify).toHaveBeenCalledWith("xhs"));
  });

  it("renders settings, saves through the API client, and generates a redacted report", async () => {
    window.location.hash = "#/settings";
    const client = new MockTaskApiClient([], false);
    const update = vi.spyOn(client, "updateSettings");
    const clear = vi.spyOn(client, "clearData");
    const report = vi.spyOn(client, "createDiagnosticsReport");
    render(<App client={client} />);

    expect(await screen.findByText("启动后打开")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "AI / 模型设置" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "保存设置" }));
    await waitFor(() => expect(update).toHaveBeenCalled());

    fireEvent.click(screen.getByRole("tab", { name: "数据" }));
    fireEvent.click(screen.getByRole("button", { name: "清除任务与采集数据" }));
    fireEvent.click(await screen.findByRole("button", { name: "确认清除" }));
    await waitFor(() => expect(clear).toHaveBeenCalled());

    fireEvent.click(screen.getByRole("tab", { name: "环境检查" }));
    expect(await screen.findByText("Desktop version")).toBeInTheDocument();
    expect(screen.getByText("1.0.0")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "生成脱敏报告" }));
    await waitFor(() => expect(report).toHaveBeenCalled());
    expect(await screen.findByText("mediacrawler-diagnostics-mock.json")).toBeInTheDocument();
    expect(screen.queryByText(/password/i)).not.toBeInTheDocument();
  });

  it("lists, creates, edits, tests, and deletes AI model profiles with credential-bound endpoint protection", async () => {
    const client = new MockTaskApiClient([], false);
    const create = vi.spyOn(client, "createAiModel");
    const update = vi.spyOn(client, "updateAiModel");
    const remove = vi.spyOn(client, "deleteAiModel");
    const testConnection = vi.spyOn(client, "testAiModel");
    renderAiModelSettings(client);

    expect(await screen.findByText("Mock OpenAI")).toBeInTheDocument();
    expect(within(cardFor("Mock OpenAI")).getByText("已配置")).toBeInTheDocument();

    fireEvent.click(within(cardFor("Mock OpenAI")).getByRole("button", { name: "编辑 / 密钥" }));
    expect(await screen.findByText("提供商和 Endpoint 已锁定")).toBeInTheDocument();
    expect(screen.getByLabelText("提供商")).toBeDisabled();
    expect(screen.getByLabelText("Endpoint（可选）")).toBeDisabled();
    fireEvent.change(screen.getByLabelText("配置名称"), { target: { value: "Mock OpenAI 已编辑" } });
    fireEvent.click(screen.getByRole("button", { name: "保存模型" }));
    await waitFor(() => expect(update).toHaveBeenCalledWith(
      "00000000000000000000000000000001",
      expect.objectContaining({ name: "Mock OpenAI 已编辑", provider: "openai", baseUrl: null }),
    ));

    expect(await screen.findByText("Mock OpenAI 已编辑")).toBeInTheDocument();
    fireEvent.click(within(cardFor("Mock OpenAI 已编辑")).getByRole("button", { name: "测试连接" }));
    await waitFor(() => expect(testConnection).toHaveBeenCalledWith("00000000000000000000000000000001"));
    expect(await screen.findByText("连接成功")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "新建模型" }));
    fireEvent.change(await screen.findByLabelText("配置名称"), { target: { value: "可删除模型" } });
    fireEvent.change(screen.getByLabelText("模型名称"), { target: { value: "gpt-test" } });
    fireEvent.click(screen.getByRole("button", { name: "保存模型" }));
    await waitFor(() => expect(create).toHaveBeenCalledWith(expect.objectContaining({
      name: "可删除模型", provider: "openai", model: "gpt-test", baseUrl: null,
    })));
    expect(await screen.findByText("可删除模型")).toBeInTheDocument();

    fireEvent.click(within(cardFor("可删除模型")).getByRole("button", { name: "设为默认" }));
    await waitFor(() => expect(update).toHaveBeenLastCalledWith(
      expect.any(String),
      expect.objectContaining({ name: "可删除模型", isDefault: true }),
    ));

    fireEvent.click(within(cardFor("可删除模型")).getByRole("button", { name: /删\s*除/ }));
    fireEvent.click(await screen.findByRole("button", { name: /删\s*除\s*配\s*置/ }));
    await waitFor(() => expect(remove).toHaveBeenCalledTimes(1));
    expect(screen.queryByText("可删除模型")).not.toBeInTheDocument();
  });

  it("keeps a saved model successful when the follow-up refresh fails", async () => {
    const client = new MockTaskApiClient([], false);
    const initialList = client.listAiModels.bind(client);
    vi.spyOn(client, "listAiModels")
      .mockImplementationOnce(initialList)
      .mockRejectedValueOnce(new ApiError("MODEL_PROFILE_READ_FAILED", "provider detail must remain hidden"));
    const update = vi.spyOn(client, "updateAiModel");
    renderAiModelSettings(client);

    await screen.findByText("Mock OpenAI");
    fireEvent.click(within(cardFor("Mock OpenAI")).getByRole("button", { name: "编辑 / 密钥" }));
    fireEvent.change(await screen.findByLabelText("配置名称"), { target: { value: "刷新失败仍已保存" } });
    fireEvent.click(screen.getByRole("button", { name: "保存模型" }));

    await waitFor(() => expect(update).toHaveBeenCalled());
    expect(await screen.findByText("模型配置加载失败")).toBeInTheDocument();
    expect(screen.queryByText("provider detail must remain hidden")).not.toBeInTheDocument();
  });

  it("uses a password field and clears the API key after save or delete without leaking it", async () => {
    const client = new MockTaskApiClient([], false);
    const setCredential = vi.spyOn(client, "setAiModelCredential");
    const deleteCredential = vi.spyOn(client, "deleteAiModelCredential");
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => undefined);
    renderAiModelSettings(client);

    await screen.findByText("Mock OpenAI");
    fireEvent.click(within(cardFor("Mock OpenAI")).getByRole("button", { name: "编辑 / 密钥" }));
    const credential = await screen.findByLabelText("API Key");
    expect(credential).toHaveAttribute("type", "password");
    fireEvent.change(credential, { target: { value: aiSecret } });
    fireEvent.click(screen.getByRole("button", { name: "更新密钥" }));
    await waitFor(() => expect(setCredential).toHaveBeenCalledWith("00000000000000000000000000000001", aiSecret));
    expect(credential).toHaveValue("");
    expect(document.body.innerHTML).not.toContain(aiSecret);
    expect(storageText(localStorage)).not.toContain(aiSecret);
    expect(storageText(sessionStorage)).not.toContain(aiSecret);
    expect(JSON.stringify(consoleError.mock.calls)).not.toContain(aiSecret);

    fireEvent.click(screen.getByRole("button", { name: "删除密钥" }));
    const deleteButtons = await screen.findAllByRole("button", { name: "删除密钥" });
    fireEvent.click(deleteButtons[deleteButtons.length - 1]);
    await waitFor(() => expect(deleteCredential).toHaveBeenCalledWith("00000000000000000000000000000001"));
    expect(document.body.innerHTML).not.toContain(aiSecret);
    expect(storageText(localStorage)).not.toContain(aiSecret);
    expect(storageText(sessionStorage)).not.toContain(aiSecret);
    expect(JSON.stringify(consoleError.mock.calls)).not.toContain(aiSecret);
    consoleError.mockRestore();
  });

  it("shows a safe connection-test failure without provider details", async () => {
    const client = new MockTaskApiClient([], false);
    vi.spyOn(client, "testAiModel").mockResolvedValueOnce({
      provider: "openai", model: "gpt-4o-mini", success: false, latencyMs: 20, errorCode: "MODEL_AUTH_FAILED",
    });
    renderAiModelSettings(client);

    await screen.findByText("Mock OpenAI");
    fireEvent.click(within(cardFor("Mock OpenAI")).getByRole("button", { name: "测试连接" }));
    expect(await screen.findByText("模型认证失败，请更新 API Key 后重试。")).toBeInTheDocument();
    expect(screen.queryByText(/provider detail|authorization/i)).not.toBeInTheDocument();
  });

  it("uses the default ready model, validates prompts, prevents duplicate runs, and renders model output as literal text", async () => {
    window.location.hash = "#/ai";
    const client = new MockTaskApiClient([], false);
    const pending = deferred<AgentRunResponse>();
    const runAgent = vi.spyOn(client, "runAiAgent").mockReturnValueOnce(pending.promise);
    render(<App client={client} />);

    expect(await screen.findByText("Mock OpenAI（默认） · gpt-4o-mini")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "运行 AI" }));
    expect(await screen.findByText("请输入研究需求")).toBeInTheDocument();
    expect(runAgent).not.toHaveBeenCalled();

    fireEvent.change(screen.getByLabelText("研究需求"), { target: { value: "分析公开讨论趋势" } });
    fireEvent.click(screen.getByRole("button", { name: "运行 AI" }));
    await waitFor(() => expect(runAgent).toHaveBeenCalledWith({
      prompt: "分析公开讨论趋势",
      modelProfileId: "00000000000000000000000000000001",
    }));
    const runButton = screen.getByRole("button", { name: /运行 AI/ });
    expect(runButton).toBeDisabled();
    fireEvent.click(runButton);
    expect(runAgent).toHaveBeenCalledTimes(1);

    const unsafeOutput = '<img src=x onerror="window.__ai6_xss=true"><script>window.__ai6_xss=true</script>';
    pending.resolve({ text: unsafeOutput, status: "completed", steps: 1, toolCallsCount: 0, errorCode: null, modelErrorCode: null });
    const output = await screen.findByLabelText("AI 执行结果");
    expect(output).toHaveTextContent(unsafeOutput);
    expect(output.querySelector("img")).toBeNull();
    expect(output.querySelector("script")).toBeNull();
    expect((window as Window & { __ai6_xss?: boolean }).__ai6_xss).toBeUndefined();
    expect(JSON.stringify(runAgent.mock.calls)).not.toContain(aiSecret);
    expect(screen.queryByText(/chain of thought|推理过程/i)).not.toBeInTheDocument();
  });

  it("shows the empty model state and sends an uncertain AI outcome to the task list", async () => {
    window.location.hash = "#/ai";
    const noModels = new MockTaskApiClient([], false);
    vi.spyOn(noModels, "listAiModels").mockResolvedValue([]);
    const { unmount } = render(<App client={noModels} />);
    expect(await screen.findByText("请先配置 AI 模型")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "前往模型设置" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "运行 AI" })).not.toBeInTheDocument();
    unmount();

    const client = new MockTaskApiClient([], false);
    const runAgent = vi.spyOn(client, "runAiAgent")
      .mockRejectedValueOnce(new ApiError("BACKEND_UNAVAILABLE", "provider detail must remain hidden"));
    render(<App client={client} />);
    await screen.findByText("Mock OpenAI（默认） · gpt-4o-mini");
    fireEvent.change(await screen.findByLabelText("研究需求"), { target: { value: "请总结" } });
    fireEvent.click(screen.getByRole("button", { name: "运行 AI" }));
    await waitFor(() => expect(runAgent).toHaveBeenCalledTimes(1));
    const uncertainAlert = (await screen.findByText("AI 执行失败")).closest(".ant-alert");
    if (!(uncertainAlert instanceof HTMLElement)) throw new Error("AI failure alert is missing");
    expect(uncertainAlert).toHaveTextContent("无法连接本地服务，请确认应用后端正在运行。");
    expect(screen.queryByText("provider detail must remain hidden")).not.toBeInTheDocument();
    expect(uncertainAlert).toHaveTextContent("本次请求可能仍在后端完成；为避免创建重复采集任务，请先到任务列表确认后再提交新的需求。");
    expect(screen.queryByRole("button", { name: "再次运行" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "查看任务" }));
    expect(await screen.findByText("查看和控制采集任务")).toBeInTheDocument();
    expect(runAgent).toHaveBeenCalledTimes(1);
  });

  it("allows an explicit retry only after a definitive response without tool calls", async () => {
    window.location.hash = "#/ai";
    const client = new MockTaskApiClient([], false);
    const runAgent = vi.spyOn(client, "runAiAgent")
      .mockResolvedValueOnce({ text: "", status: "error", steps: 1, toolCallsCount: 0, errorCode: "AGENT_TIMEOUT", modelErrorCode: null })
      .mockResolvedValueOnce({ text: "重试成功", status: "completed", steps: 1, toolCallsCount: 0, errorCode: null, modelErrorCode: null });
    render(<App client={client} />);

    await screen.findByText("Mock OpenAI（默认） · gpt-4o-mini");
    fireEvent.change(await screen.findByLabelText("研究需求"), { target: { value: "请总结" } });
    fireEvent.click(screen.getByRole("button", { name: "运行 AI" }));
    await waitFor(() => expect(runAgent).toHaveBeenCalledTimes(1));
    const retryAlert = (await screen.findByText("AI 执行失败")).closest(".ant-alert");
    if (!(retryAlert instanceof HTMLElement)) throw new Error("AI failure alert is missing");
    expect(retryAlert).toHaveTextContent("AI 执行超时，请缩小需求范围后重试。");
    expect(screen.queryByRole("button", { name: "查看任务" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "再次运行" }));
    await waitFor(() => expect(runAgent).toHaveBeenCalledTimes(2));
    expect(await screen.findByText("重试成功")).toBeInTheDocument();
  });

  it("does not offer a retry after an AI response already used tools", async () => {
    window.location.hash = "#/ai";
    const client = new MockTaskApiClient([], false);
    vi.spyOn(client, "runAiAgent").mockResolvedValueOnce({
      text: "", status: "error", steps: 2, toolCallsCount: 1, errorCode: "AGENT_TIMEOUT", modelErrorCode: null,
    });
    render(<App client={client} />);

    await screen.findByText("Mock OpenAI（默认） · gpt-4o-mini");
    fireEvent.change(await screen.findByLabelText("研究需求"), { target: { value: "请总结" } });
    fireEvent.click(screen.getByRole("button", { name: "运行 AI" }));
    const usedToolsAlert = (await screen.findByText("AI 执行失败")).closest(".ant-alert");
    if (!(usedToolsAlert instanceof HTMLElement)) throw new Error("AI failure alert is missing");
    expect(usedToolsAlert).toHaveTextContent("AI 执行超时，请缩小需求范围后重试。");
    expect(screen.queryByRole("button", { name: "再次运行" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "查看任务" })).toBeInTheDocument();
  });

  it("allows an enabled custom model without a stored API key", async () => {
    window.location.hash = "#/ai";
    const client = new MockTaskApiClient([], false);
    const custom = await client.createAiModel({
      name: "Custom 无密钥",
      provider: "custom",
      model: "local-model",
      baseUrl: "http://127.0.0.1:8080/v1",
      enabled: true,
      isDefault: true,
    });
    const runAgent = vi.spyOn(client, "runAiAgent");
    render(<App client={client} />);

    expect(await screen.findByText("Custom 无密钥（默认） · local-model")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("研究需求"), { target: { value: "请总结" } });
    fireEvent.click(screen.getByRole("button", { name: "运行 AI" }));
    await waitFor(() => expect(runAgent).toHaveBeenCalledWith({ prompt: "请总结", modelProfileId: custom.id }));
  });

  it("starts and stops a task through the detail controls", async () => {
    const client = new MockTaskApiClient([], false);
    const task = await client.createTask(request);
    window.location.hash = `#/tasks/${task.id}`;
    render(<App client={client} />);
    fireEvent.click(await screen.findByRole("button", { name: /开始采集/ }));
    expect(await screen.findByText("排队中")).toBeInTheDocument();
    client.advanceTask(task.id, "starting");
    client.advanceTask(task.id, "running");
    expect(await screen.findByText("运行中")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /停止任务/ }));
    expect(await screen.findByText("停止中")).toBeInTheDocument();
    client.advanceTask(task.id, "cancelled");
    expect(await screen.findByText("已取消")).toBeInTheDocument();
  });

  it("refreshes a task started from the task list until it is terminal", async () => {
    const client = new MockTaskApiClient([], true, 10);
    const task = await client.createTask(request);
    window.location.hash = "#/tasks";
    render(<App client={client} />);

    fireEvent.click(await screen.findByText("开始"));
    expect(await screen.findByText("排队中")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByText("已完成")).toBeInTheDocument(), { timeout: 2_500 });
    expect(screen.getByText(task.id).closest("tr")?.querySelectorAll("button")).toHaveLength(1);
  });

  it("maps every backend task status to a label", () => {
    render(<>{taskStatuses.map((status) => <StatusTag key={status} status={status} />)}</>);
    for (const label of ["待启动", "排队中", "启动中", "等待登录", "运行中", "停止中", "已完成", "失败", "已取消"]) {
      expect(screen.getByText(label)).toBeInTheDocument();
    }
  });
});
