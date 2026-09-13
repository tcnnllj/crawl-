import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const tauri = vi.hoisted(() => ({ invoke: vi.fn(), isTauri: vi.fn() }));

vi.mock("@tauri-apps/api/core", () => tauri);

import { DesktopRuntime } from "./desktopRuntime";

describe("DesktopRuntime", () => {
  beforeEach(() => {
    tauri.invoke.mockReset();
    tauri.isTauri.mockReturnValue(true);
  });

  it("keeps polling after a transient backend-status failure", async () => {
    tauri.invoke
      .mockRejectedValueOnce(new Error("transient"))
      .mockResolvedValueOnce({ status: "ready", baseUrl: "http://127.0.0.1:8765", token: "runtime-token", diagnostics: [] });

    render(<DesktopRuntime><div>runtime child</div></DesktopRuntime>);

    expect(await screen.findByText("本地服务已停止")).toBeInTheDocument();
    expect(await screen.findByText("runtime child", {}, { timeout: 1_000 })).toBeInTheDocument();
    await waitFor(() => expect(tauri.invoke).toHaveBeenCalledTimes(2));
  });
});
