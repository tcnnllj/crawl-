import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { App as AntApp, ConfigProvider } from "antd";
import { afterEach, describe, expect, it, vi } from "vitest";
import { MockTaskApiClient } from "./mockTaskApi";
import { EnginesPane } from "./pages";
import { TaskApiProvider } from "./taskApi";

function renderEnginesPane(client: MockTaskApiClient, active = true) {
  return render(
    <ConfigProvider>
      <AntApp>
        <TaskApiProvider client={client}>
          <EnginesPane active={active} pollIntervalMs={50} />
        </TaskApiProvider>
      </AntApp>
    </ConfigProvider>,
  );
}

async function renderLoadedEnginesPane(client: MockTaskApiClient, active = true) {
  const view = renderEnginesPane(client, active);
  await screen.findByText("已安装、已启用与健康相互独立");
  return view;
}

function cardContaining(...texts: string[]) {
  const card = Array.from(document.querySelectorAll(".ant-card"))
    .find((item) => texts.every((text) => item.textContent?.includes(text)));
  if (!(card instanceof HTMLElement)) throw new Error(`Card for ${texts.join(", ")} is missing`);
  return card;
}

describe("EnginesPane", () => {
  afterEach(() => { vi.useRealTimers(); });
  it("lists the built-in engine and a fresh optional engine with capability truth and no source input", async () => {
    const client = new MockTaskApiClient([], false);
    await renderLoadedEnginesPane(client);

    expect(await screen.findByText("已安装、已启用与健康相互独立")).toBeInTheDocument();

    const builtIn = cardContaining("MediaCrawler", "内置引擎");
    expect(within(builtIn).getByText("已安装")).toBeInTheDocument();
    expect(within(builtIn).getByText("健康", { selector: ".ant-tag" })).toBeInTheDocument();
    expect(within(builtIn).getByText("已启用")).toBeInTheDocument();
    expect(within(builtIn).queryByRole("button", { name: /安装|卸载|更新/ })).toBeNull();
    expect(within(builtIn).queryByRole("switch")).toBeNull();

    const optional = cardContaining("yt-dlp", "可选引擎");
    expect(within(optional).getByText("未安装")).toBeInTheDocument();
    expect(within(optional).getByText("2026.08.19")).toBeInTheDocument();
    expect(within(optional).getByRole("button", { name: /安\s*装/ })).toBeInTheDocument();
    expect(within(optional).queryByRole("button", { name: /更新|卸载/ })).toBeNull();
    // Only the product-verified Bilibili detail capability is shown.
    expect(within(optional).getByText("哔哩哔哩：详情")).toBeInTheDocument();
    expect(within(optional).queryByText(/哔哩哔哩：搜索/)).toBeNull();
    // No arbitrary download/source/command surface exists anywhere.
    expect(screen.queryByLabelText(/下载|URL|地址|路径|命令/i)).toBeNull();
    expect(screen.queryByPlaceholderText(/https?:\/\//i)).toBeNull();
  });

  it("installs the optional engine and shows the server-authoritative disabled state", async () => {
    const client = new MockTaskApiClient([], true, 10);
    await renderLoadedEnginesPane(client);
    const optional = cardContaining("yt-dlp");

    fireEvent.click(within(optional).getByRole("button", { name: /安\s*装/ }));
    await waitFor(() => expect(within(optional).queryByRole("button", { name: /安\s*装/ })).toBeNull());

    expect(within(optional).getByText("已安装")).toBeInTheDocument();
    expect(within(optional).getAllByText("2026.08.19").length).toBeGreaterThanOrEqual(2);
    // N07 contract: optional engines are disabled after a first install.
    const toggle = within(optional).getByRole("switch", { name: "允许使用 yt-dlp" });
    expect(toggle).not.toBeChecked();

    fireEvent.click(toggle);
    await waitFor(() => expect(within(optional).getByRole("switch", { name: "允许使用 yt-dlp" })).toBeChecked());

    fireEvent.click(toggle);
    await waitFor(() => expect(within(optional).getByRole("switch", { name: "允许使用 yt-dlp" })).not.toBeChecked());
  });

  it("surfaces a safe install failure and offers a retry", async () => {
    const client = new MockTaskApiClient([], true, 10);
    client.failNextEngineInstall();
    await renderLoadedEnginesPane(client);
    const optional = cardContaining("yt-dlp");

    fireEvent.click(within(optional).getByRole("button", { name: /安\s*装/ }));
    await waitFor(() => expect(within(optional).getByText("安装失败")).toBeInTheDocument());
    expect(screen.getAllByText("下载失败").length).toBeGreaterThan(0);
    expect(within(optional).getByRole("button", { name: /重新安装/ })).toBeInTheDocument();
    // Raw internals are never shown.
    expect(screen.queryByText(/Traceback|staging|C:\\\\|\.whl/i)).toBeNull();
  });

  it("offers update only when a newer catalog release exists and keeps the old version after a rollback", async () => {
    const client = new MockTaskApiClient([], true, 10);
    client.setEngineState("yt-dlp", { installationStatus: "installed", installedVersion: "2026.07.04", enabled: true, health: "healthy" });
    client.failNextEngineUpdate();
    await renderLoadedEnginesPane(client);
    const optional = cardContaining("yt-dlp");

    expect(within(optional).getByRole("button", { name: /更\s*新/ })).toBeInTheDocument();
    fireEvent.click(within(optional).getByRole("button", { name: /更\s*新/ }));
    await waitFor(() => expect(within(optional).getByText("已保留之前的可用版本，仍可使用。")).toBeInTheDocument());

    // The previous working version stays installed and visible.
    expect(within(optional).getByText("已安装")).toBeInTheDocument();
    expect(within(optional).getByText("2026.07.04")).toBeInTheDocument();
    expect(within(optional).getByText("2026.08.19")).toBeInTheDocument();
    expect(within(optional).getByRole("button", { name: /更\s*新/ })).toBeInTheDocument();

    fireEvent.click(within(optional).getByRole("button", { name: /更\s*新/ }));
    await waitFor(() => expect(within(optional).queryByRole("button", { name: /更\s*新/ })).toBeNull());
    expect(within(optional).getAllByText("2026.08.19").length).toBeGreaterThanOrEqual(2);
  });

  it("uninstalls only after confirmation and keeps history semantics in the dialog", async () => {
    const client = new MockTaskApiClient([], true, 10);
    client.setEngineState("yt-dlp", { installationStatus: "installed", installedVersion: "2026.08.19", enabled: true, health: "healthy" });
    const uninstall = vi.spyOn(client, "uninstallEngine");
    await renderLoadedEnginesPane(client);
    const optional = cardContaining("yt-dlp");

    fireEvent.click(within(optional).getByRole("button", { name: /卸\s*载/ }));
    expect(await screen.findByText(/卸载后历史任务和结果不会删除/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /取\s*消/ }));
    await waitFor(() => expect(uninstall).not.toHaveBeenCalled());
    expect(within(optional).getByText("已安装")).toBeInTheDocument();

    fireEvent.click(within(optional).getByRole("button", { name: /卸\s*载/ }));
    const okButtons = await screen.findAllByRole("button", { name: /卸\s*载/ });
    fireEvent.click(okButtons[okButtons.length - 1]);
    await waitFor(() => expect(uninstall).toHaveBeenCalled());
    await waitFor(() => expect(within(optional).getByText("未安装")).toBeInTheDocument());
    expect(within(optional).getByRole("button", { name: /安\s*装/ })).toBeInTheDocument();
  });

  it("shows an active-task conflict without touching the installed engine", async () => {
    const client = new MockTaskApiClient([], true, 10);
    client.setEngineState("yt-dlp", { installationStatus: "installed", installedVersion: "2026.08.19", enabled: true, health: "healthy" });
    client.rejectNextEngineUninstall();
    const uninstall = vi.spyOn(client, "uninstallEngine");
    await renderLoadedEnginesPane(client);
    const optional = cardContaining("yt-dlp");

    fireEvent.click(within(optional).getByRole("button", { name: /卸\s*载/ }));
    const okButtons = await screen.findAllByRole("button", { name: /卸\s*载/ });
    fireEvent.click(okButtons[okButtons.length - 1]);
    await waitFor(() => expect(uninstall).toHaveBeenCalled());
    await waitFor(() => expect(screen.getAllByText("该引擎当前有进行中的任务，无法执行此操作").length).toBeGreaterThan(0));
    expect(within(optional).getByText("已安装")).toBeInTheDocument();
    expect(within(optional).getAllByText("2026.08.19").length).toBeGreaterThan(0);
  });

  it("keeps health visually separate from installed and enabled", async () => {
    const client = new MockTaskApiClient([], false);
    client.setEngineState("yt-dlp", { installationStatus: "installed", installedVersion: "2026.08.19", enabled: true, health: "unhealthy" });
    await renderLoadedEnginesPane(client);
    const optional = cardContaining("yt-dlp");

    expect(within(optional).getByText("已安装")).toBeInTheDocument();
    expect(within(optional).getByText("异常")).toBeInTheDocument();
    expect(within(optional).getByRole("switch", { name: "允许使用 yt-dlp" })).toBeChecked();
  });

  it("polls the server projection and converges on lifecycle state changes", async () => {
    const client = new MockTaskApiClient([], false);
    await renderLoadedEnginesPane(client);
    const optional = cardContaining("yt-dlp");
    expect(within(optional).getByText("未安装")).toBeInTheDocument();

    // Simulates a lifecycle mutation running on the server (e.g. another
    // session); the pane must converge on the authoritative projection.
    client.setEngineState("yt-dlp", { installationStatus: "installing" });
    expect(await within(optional).findByText("安装中", undefined, { timeout: 2_000 })).toBeInTheDocument();

    client.setEngineState("yt-dlp", { installationStatus: "installed", installedVersion: "2026.08.19", health: "healthy" });
    expect(await within(optional).findByText("已安装", undefined, { timeout: 2_000 })).toBeInTheDocument();
  }, 15_000);

  it("recovers the engine state from the server on a fresh mount", async () => {
    const client = new MockTaskApiClient([], false);
    client.setEngineState("yt-dlp", { installationStatus: "installed", installedVersion: "2026.08.19", enabled: true, health: "healthy" });

    const first = renderEnginesPane(client);
    await first.findAllByText("已安装");
    first.unmount();
    await renderLoadedEnginesPane(client);

    expect(await screen.findAllByText("已安装")).not.toHaveLength(0);
    expect(screen.getAllByText("2026.08.19").length).toBeGreaterThan(0);
  });
});
