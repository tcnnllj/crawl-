import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";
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

  it("renders failed task details and logs without crashing", async () => {
    window.location.hash = "#/tasks/task_mock_failed";
    render(<App client={new MockTaskApiClient()} />);
    expect((await screen.findAllByText("PROCESS_CRASH")).length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole("tab", { name: /日志/ }));
    expect(await screen.findByText("STDERR")).toBeInTheDocument();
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

  it("maps every backend task status to a label", () => {
    render(<>{taskStatuses.map((status) => <StatusTag key={status} status={status} />)}</>);
    for (const label of ["待启动", "排队中", "启动中", "等待登录", "运行中", "停止中", "已完成", "失败", "已取消"]) {
      expect(screen.getByText(label)).toBeInTheDocument();
    }
  });
});
