import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import App from "./App";
import { StatusTag } from "./components";
import { MockTaskApiClient } from "./mockTaskApi";
import { taskStatuses } from "./task";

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
