import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { App as AntApp, ConfigProvider } from "antd";
import { describe, expect, it, vi } from "vitest";
import { MockTaskApiClient } from "./mockTaskApi";
import { AiModelSettings } from "./pages";
import { ApiError } from "./task";
import { TaskApiProvider } from "./taskApi";

function renderSettings(client: MockTaskApiClient) {
  return render(<ConfigProvider><AntApp><TaskApiProvider client={client}><AiModelSettings /></TaskApiProvider></AntApp></ConfigProvider>);
}

function fillLocalModel() {
  fireEvent.change(screen.getByLabelText("连接名称"), { target: { value: "Local research" } });
  fireEvent.change(screen.getByLabelText("完整请求地址"), { target: { value: "http://127.0.0.1:8080/v1/chat/completions" } });
  fireEvent.change(screen.getByLabelText("模型名称"), { target: { value: "qwen-local" } });
}

describe("custom model settings", () => {
  it("creates a local model without a key, makes it default, and edits its endpoint", async () => {
    const client = new MockTaskApiClient([], false);
    const create = vi.spyOn(client, "createAiModel");
    const credential = vi.spyOn(client, "setAiModelCredential");
    renderSettings(client);
    fireEvent.click(await screen.findByRole("button", { name: "添加自定义服务" }));
    fillLocalModel();
    fireEvent.click(screen.getByRole("button", { name: "保存自定义连接" }));
    await waitFor(() => expect(create).toHaveBeenCalledWith(expect.objectContaining({
      provider: "custom", model: "qwen-local", isDefault: false,
    })));
    await waitFor(async () => expect((await client.listAiConnections()).find((item) => item.actualModel === "qwen-local")?.isDefault).toBe(true));
    expect(credential).not.toHaveBeenCalled();
    const edit = await screen.findByRole("button", { name: "配置地址和模型" });
    const card = edit.closest(".ant-card");
    expect(card).not.toBeNull();
    expect(within(card as HTMLElement).getByRole("button", { name: "测试连接" })).toBeEnabled();
    fireEvent.click(edit);
    const endpoint = await screen.findByLabelText("完整请求地址");
    await waitFor(() => expect(endpoint).toHaveValue("http://127.0.0.1:8080/v1/chat/completions"));
    fireEvent.change(endpoint, { target: { value: "http://127.0.0.1:8081/v1/chat/completions" } });
    fireEvent.change(screen.getByLabelText("模型名称"), { target: { value: "updated-local" } });
    fireEvent.click(screen.getByRole("button", { name: "保存自定义连接" }));
    await waitFor(async () => expect((await client.listAiModels()).find((item) => item.model === "updated-local")?.baseUrl).toBe("http://127.0.0.1:8081/v1/chat/completions"));
    expect(create).toHaveBeenCalledTimes(1);
  });

  it("retries a failed key save on the same profile and retains the working default", async () => {
    const client = new MockTaskApiClient([], false);
    const previousDefault = (await client.listAiConnections()).find((item) => item.isDefault)?.connectionId;
    const create = vi.spyOn(client, "createAiModel");
    const credential = vi.spyOn(client, "setAiModelCredential")
      .mockRejectedValueOnce(new ApiError("CREDENTIAL_WRITE_FAILED", "secret details"));
    renderSettings(client);
    fireEvent.click(await screen.findByRole("button", { name: "添加自定义服务" }));
    fillLocalModel();
    fireEvent.change(screen.getByLabelText("API Key（可选）"), { target: { value: "custom-test-secret" } });
    fireEvent.click(screen.getByRole("button", { name: "保存自定义连接" }));
    await waitFor(() => expect(credential).toHaveBeenCalledTimes(1));
    expect((await client.listAiConnections()).find((item) => item.isDefault)?.connectionId).toBe(previousDefault);
    expect(screen.queryByText("secret details")).not.toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("button", { name: "保存自定义连接" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "保存自定义连接" }));
    await waitFor(() => expect(credential).toHaveBeenCalledTimes(2));
    expect(create).toHaveBeenCalledTimes(1);
    expect(credential.mock.calls[0][0]).toBe(credential.mock.calls[1][0]);
  });
});
