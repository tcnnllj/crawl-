import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { App as AntApp, ConfigProvider } from "antd";
import { afterEach, describe, expect, it, vi } from "vitest";
import { MockTaskApiClient } from "./mockTaskApi";
import { EnginesPane } from "./pages";
import { TaskApiProvider } from "./taskApi";
import type { EngineDefinition } from "./task";

function enginesPane(client: MockTaskApiClient, active = true) {
  return (
    <ConfigProvider>
      <AntApp>
        <TaskApiProvider client={client}>
          <EnginesPane active={active} pollIntervalMs={50} />
        </TaskApiProvider>
      </AntApp>
    </ConfigProvider>
  );
}

function renderEnginesPane(client: MockTaskApiClient, active = true) {
  return render(enginesPane(client, active));
}

async function renderLoadedEnginesPane(client: MockTaskApiClient, active = true) {
  const view = renderEnginesPane(client, active);
  await screen.findByText("已安装、已启用与健康相互独立");
  return view;
}

function cardContaining(...texts: string[]) {
  const card = Array.from(document.querySelectorAll(".ant-card"))
    .find((item) => texts.every((text) => item.querySelector(".ant-card-head")?.textContent?.includes(text)));
  if (!(card instanceof HTMLElement)) throw new Error(`Card for ${texts.join(", ")} is missing`);
  return card;
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: Error) => void;
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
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
    await waitFor(() => expect(within(optional).getByText("之前安装的版本已保留。")).toBeInTheDocument());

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
    client.setEngineState("yt-dlp", { installationStatus: "installed", installedVersion: "2026.07.04", enabled: true, health: "healthy" });

    const first = await renderLoadedEnginesPane(client, false);
    const firstOptional = cardContaining("yt-dlp");
    expect(within(firstOptional).getByText("已安装")).toBeInTheDocument();
    expect(within(firstOptional).getByText("2026.07.04")).toBeInTheDocument();
    expect(within(firstOptional).getByRole("switch", { name: "允许使用 yt-dlp" })).toBeChecked();
    expect(within(firstOptional).getByText("健康", { selector: ".ant-tag" })).toBeInTheDocument();
    first.unmount();
    client.setEngineState("yt-dlp", { installationStatus: "installed", installedVersion: "2026.08.19", enabled: false, health: "unhealthy" });
    await renderLoadedEnginesPane(client, false);

    const optional = cardContaining("yt-dlp");
    expect(within(optional).getByText("已安装")).toBeInTheDocument();
    expect(within(optional).getAllByText("2026.08.19")).toHaveLength(2);
    expect(within(optional).queryByText("2026.07.04")).toBeNull();
    expect(within(optional).getByRole("switch", { name: "允许使用 yt-dlp" })).not.toBeChecked();
    expect(within(optional).getByText("异常", { selector: ".ant-tag" })).toBeInTheDocument();
    expect(within(optional).queryByRole("button", { name: /安\s*装/ })).toBeNull();
  });

  // R-N08-05/06/07 failure modes were recorded before production edits:
  // obsolete success/error, unmount completion, cross-engine pending loss,
  // pre-render duplicates/conflicts, and retained-but-unusable installation.
  it.each(["success", "error"])("ignores an older poll %s after an update refresh", async (outcome) => {
    const client = new MockTaskApiClient([], true, 10);
    client.setEngineState("yt-dlp", { installationStatus: "installed", installedVersion: "2026.07.04", enabled: true, health: "healthy" });
    const oldProjection = await client.listEngines();
    const oldPoll = deferred<EngineDefinition[]>();
    const readEngines = client.listEngines.bind(client);
    let reads = 0;
    vi.spyOn(client, "listEngines").mockImplementation(() => ++reads === 2 ? oldPoll.promise : readEngines());
    const view = await renderLoadedEnginesPane(client);
    await waitFor(() => expect(reads).toBeGreaterThanOrEqual(2));
    view.rerender(enginesPane(client, false));
    fireEvent.click(within(cardContaining("yt-dlp")).getByRole("button", { name: /更\s*新/ }));
    await waitFor(() => expect(within(cardContaining("yt-dlp")).queryByText("2026.07.04")).toBeNull());

    await act(async () => {
      if (outcome === "success") oldPoll.resolve(oldProjection);
      else oldPoll.reject(new Error("obsolete poll failure"));
      await Promise.resolve();
    });
    const optional = cardContaining("yt-dlp");
    expect(within(optional).getAllByText("2026.08.19")).toHaveLength(2);
    expect(within(optional).queryByText("2026.07.04")).toBeNull();
    expect(within(optional).getByRole("switch", { name: "允许使用 yt-dlp" })).toBeChecked();
    expect(within(optional).getByText("健康", { selector: ".ant-tag" })).toBeInTheDocument();
    expect(screen.queryByText("obsolete poll failure")).toBeNull();
  });

  it("does not refresh or announce an action that completes after unmount", async () => {
    const client = new MockTaskApiClient([], false);
    client.setEngineState("yt-dlp", { installationStatus: "installed", installedVersion: "2026.08.19", enabled: false, health: "healthy" });
    const pending = deferred<EngineDefinition>();
    vi.spyOn(client, "enableEngine").mockReturnValue(pending.promise);
    const reads = vi.spyOn(client, "listEngines");
    const view = await renderLoadedEnginesPane(client, false);
    fireEvent.click(within(cardContaining("yt-dlp")).getByRole("switch", { name: "允许使用 yt-dlp" }));
    view.unmount();
    const readsAtUnmount = reads.mock.calls.length;
    await act(async () => {
      pending.resolve(client.setEngineState("yt-dlp", { enabled: true }));
      await Promise.resolve();
    });
    expect(reads).toHaveBeenCalledTimes(readsAtUnmount);
    expect(screen.queryByText("引擎已启用")).toBeNull();
  });

  it("keeps pending controls for A when another optional engine starts and finishes", async () => {
    const seed = new MockTaskApiClient([], false);
    const engines = await seed.listEngines();
    const optional = { ...engines[1], installationStatus: "installed" as const, installedVersion: "2026.08.19", enabled: true, health: "healthy" as const };
    const client = new MockTaskApiClient([], false, 10, [engines[0], optional, { ...optional, engineId: "engine-extra", displayName: "Engine Extra" }]);
    const pendingA = deferred<EngineDefinition>();
    const pendingB = deferred<EngineDefinition>();
    const disable = vi.spyOn(client, "disableEngine").mockImplementation((id) => id === "yt-dlp" ? pendingA.promise : pendingB.promise);
    const uninstall = vi.spyOn(client, "uninstallEngine");
    await renderLoadedEnginesPane(client, false);
    const toggleA = within(cardContaining("yt-dlp")).getByRole("switch", { name: "允许使用 yt-dlp" });
    const toggleB = within(cardContaining("Engine Extra")).getByRole("switch", { name: "允许使用 Engine Extra" });
    fireEvent.click(toggleA);
    fireEvent.click(toggleB);
    expect(toggleA).toBeDisabled();
    expect(toggleB).toBeDisabled();
    fireEvent.click(toggleA);
    expect(disable.mock.calls.map(([id]) => id)).toEqual(["yt-dlp", "engine-extra"]);

    await act(async () => { pendingB.resolve(client.setEngineState("engine-extra", { enabled: false })); });
    await waitFor(() => expect(toggleB).not.toBeDisabled());
    expect(toggleB).not.toBeChecked();
    expect(toggleA).toBeDisabled();
    expect(within(cardContaining("yt-dlp")).getByRole("button", { name: /卸\s*载/ })).toBeDisabled();
    fireEvent.click(toggleA);
    fireEvent.click(within(cardContaining("yt-dlp")).getByRole("button", { name: /卸\s*载/ }));
    expect(disable).toHaveBeenCalledTimes(2);
    expect(uninstall).not.toHaveBeenCalled();

    await act(async () => { pendingA.resolve(client.setEngineState("yt-dlp", { enabled: false })); });
    await waitFor(() => expect(toggleA).not.toBeDisabled());
    expect(toggleA).not.toBeChecked();
  });

  it("rejects double install before a rerender and waits for the server projection", async () => {
    const client = new MockTaskApiClient([], false);
    const pending = deferred<EngineDefinition>();
    const install = vi.spyOn(client, "installEngine").mockReturnValue(pending.promise);
    await renderLoadedEnginesPane(client, false);
    const button = within(cardContaining("yt-dlp")).getByRole("button", { name: /安\s*装/ });
    act(() => {
      button.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      button.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    expect(install).toHaveBeenCalledTimes(1);
    expect(button).toBeDisabled();
    await act(async () => { pending.resolve(client.setEngineState("yt-dlp", { installationStatus: "installed", installedVersion: "2026.08.19", enabled: false, health: "healthy" })); });
    await waitFor(() => expect(within(cardContaining("yt-dlp")).getByText("已安装")).toBeInTheDocument());
    expect(within(cardContaining("yt-dlp")).getByRole("switch", { name: "允许使用 yt-dlp" })).not.toBeChecked();
  });

  it("rejects repeated enable and conflicting uninstall before a rerender", async () => {
    const client = new MockTaskApiClient([], false);
    client.setEngineState("yt-dlp", { installationStatus: "installed", installedVersion: "2026.08.19", enabled: false, health: "healthy" });
    const pending = deferred<EngineDefinition>();
    const enable = vi.spyOn(client, "enableEngine").mockReturnValue(pending.promise);
    const uninstall = vi.spyOn(client, "uninstallEngine");
    await renderLoadedEnginesPane(client, false);
    const card = cardContaining("yt-dlp");
    const toggle = within(card).getByRole("switch", { name: "允许使用 yt-dlp" });
    const button = within(card).getByRole("button", { name: /卸\s*载/ });
    act(() => {
      toggle.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      toggle.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      button.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    expect(enable).toHaveBeenCalledTimes(1);
    expect(uninstall).not.toHaveBeenCalled();
    expect(screen.queryByText("卸载 yt-dlp？")).toBeNull();
    expect(toggle).toBeDisabled();
    expect(button).toBeDisabled();
    await act(async () => { pending.resolve(client.setEngineState("yt-dlp", { enabled: true })); });
    await waitFor(() => expect(toggle).toBeChecked());
  });

  it.each([{ health: "unhealthy" as const, enabled: true }, { health: "healthy" as const, enabled: false }])("describes retained installation without claiming usability ($health/$enabled)", async (state) => {
    const client = new MockTaskApiClient([], false);
    client.setEngineState("yt-dlp", { installationStatus: "installed", installedVersion: "2026.07.04", lastErrorCode: "ENGINE_INTEGRITY_FAILED", ...state });
    await renderLoadedEnginesPane(client, false);
    const card = cardContaining("yt-dlp");
    expect(within(card).getByText("之前安装的版本已保留。")).toBeInTheDocument();
    expect(within(card).queryByText(/仍可使用/)).toBeNull();
    expect(within(card).getByRole("switch", { name: "允许使用 yt-dlp" })).toHaveAttribute("aria-checked", String(state.enabled));
    expect(within(card).getByText(state.health === "healthy" ? "健康" : "异常", { selector: ".ant-tag" })).toBeInTheDocument();
  });
});
