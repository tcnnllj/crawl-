import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { App as AntApp, ConfigProvider } from "antd";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { MockTaskApiClient } from "./mockTaskApi";
import { ResearchKernel } from "./researchKernel";
import { ApiError, type TaskResult } from "./task";
import { TaskApiProvider } from "./taskApi";

function result(taskId: string, recordCount = 2): TaskResult {
  return {
    id: `result_${taskId}`, taskId, platform: "xhs", platformName: "小红书", crawlerType: "search",
    taskStatus: "completed", status: "available", discoveredAt: "2026-12-06T00:00:00Z",
    errorMessage: null, recordCount,
    datasets: [{ id: `data_${taskId}`, type: "contents", format: "jsonl", recordCount, parseErrors: 0 }],
  };
}

async function renderKernel(owned = false) {
  const client = new MockTaskApiClient([], false);
  const created = await client.createResearch({ question: "分析已采集的数据", depth: "standard", idempotencyKey: "kernel" });
  const research = await client.getResearch(created.researchId);
  research.mode = "explicit";
  if (owned) research.ownedTasks = [{ taskId: "owned", platform: "xhs", crawlerType: "search", status: "completed", errorCode: null }];
  vi.spyOn(client, "listResults").mockResolvedValue([result("owned"), result("previous"), result("empty", 0)]);
  const action = vi.spyOn(client, "researchAction").mockResolvedValue({});
  const onRefresh = vi.fn().mockResolvedValue(undefined);
  render(<MemoryRouter><ConfigProvider><AntApp><TaskApiProvider client={client}>
    <ResearchKernel research={research} onRefresh={onRefresh} />
  </TaskApiProvider></AntApp></ConfigProvider></MemoryRouter>);
  return { action, research, onRefresh };
}

describe("research dataset analysis", () => {
  it("lets the user select an earlier task and sends only that dataset to analysis", async () => {
    const { action, research, onRefresh } = await renderKernel();
    const analyze = screen.getByRole("button", { name: "分析所选结果并保存报告" });
    expect(analyze).toBeDisabled();
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "选择分析结果" }));
    fireEvent.click(await screen.findByText("小红书 · previous · contents（2 条）"));
    expect(screen.queryByText("小红书 · empty · contents（0 条）")).not.toBeInTheDocument();
    fireEvent.click(analyze);
    await waitFor(() => expect(action).toHaveBeenCalledWith(research.researchId, "analyze", {
      idempotencyKey: expect.any(String), datasets: [{ taskId: "previous", datasetId: "data_previous" }],
    }));
    await waitFor(() => expect(onRefresh).toHaveBeenCalledTimes(1));
  });

  it("selects owned results by default and retries an uncertain analysis with the original request", async () => {
    const { action, research } = await renderKernel(true);
    action.mockRejectedValueOnce(new ApiError("BACKEND_UNAVAILABLE", "connection interrupted", 0));
    const analyze = screen.getByRole("button", { name: "分析所选结果并保存报告" });
    await waitFor(() => expect(analyze).toBeEnabled());
    fireEvent.click(analyze);
    const retry = await screen.findByRole("button", { name: "重试原操作" });
    expect(action.mock.calls[0]).toEqual([research.researchId, "analyze", {
      idempotencyKey: expect.any(String), datasets: [{ taskId: "owned", datasetId: "data_owned" }],
    }]);
    expect(screen.getByRole("combobox", { name: "选择分析结果" })).toBeDisabled();
    fireEvent.click(retry);
    await waitFor(() => expect(action).toHaveBeenCalledTimes(2));
    expect(action.mock.calls[1]).toEqual(action.mock.calls[0]);
  });
});
