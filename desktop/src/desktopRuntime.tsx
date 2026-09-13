import { invoke, isTauri } from "@tauri-apps/api/core";
import { Button, Result, Spin, Typography } from "antd";
import { createContext, type ReactNode, useContext, useEffect, useRef, useState } from "react";
import { HttpTaskApiClient } from "./httpTaskApi";
import { MockTaskApiClient } from "./mockTaskApi";
import type { TaskApiClient } from "./taskApi";
import { TaskApiProvider } from "./taskApi";

export type BackendStatus = "starting" | "ready" | "disconnected" | "error";

interface BackendSnapshot {
  status: BackendStatus;
  baseUrl: string;
  token: string | null;
  diagnostics: string[];
}

interface BackendRuntimeValue {
  status: BackendStatus;
  address: string;
  mode: "mock" | "real";
  diagnostics: string[];
  retry(): Promise<void>;
}

const mockRuntime: BackendRuntimeValue = {
  status: "ready",
  address: "Mock",
  mode: "mock",
  diagnostics: [],
  retry: async () => undefined,
};
const BackendRuntimeContext = createContext<BackendRuntimeValue>(mockRuntime);

export function resolveApiMode(value = import.meta.env.VITE_API_MODE, tauri = isTauri()): "mock" | "real" {
  return value === "real" || value === "mock" ? value : tauri ? "real" : "mock";
}

export function useBackendRuntime(): BackendRuntimeValue {
  return useContext(BackendRuntimeContext);
}

export function DesktopRuntime({ children }: { children: ReactNode }) {
  const mode = resolveApiMode();
  const [snapshot, setSnapshot] = useState<BackendSnapshot>(() => mode === "mock"
    ? { status: "ready", baseUrl: "Mock", token: null, diagnostics: [] }
    : { status: "starting", baseUrl: "http://127.0.0.1:8765", token: null, diagnostics: [] });
  const [client, setClient] = useState<TaskApiClient | null>(() => mode === "mock" ? new MockTaskApiClient() : null);
  const [pollGeneration, setPollGeneration] = useState(0);
  const clientKey = useRef("");

  useEffect(() => {
    if (mode === "mock") return;
    let active = true;
    let timer: number | undefined;
    const refresh = async () => {
      try {
        const next = await invoke<BackendSnapshot>("backend_status");
        if (!active) return;
        if (next.status === "ready" && next.token) {
          const key = `${next.baseUrl}:${next.token}`;
          if (clientKey.current !== key) {
            clientKey.current = key;
            setClient(new HttpTaskApiClient({ baseUrl: next.baseUrl, token: next.token }));
          }
        } else {
          clientKey.current = "";
          setClient(null);
        }
        setSnapshot(next.status === "ready" && !next.token
          ? { ...next, status: "error", diagnostics: [...next.diagnostics, "本地服务未提供会话令牌。"] }
          : next);
        timer = window.setTimeout(refresh, next.status === "ready" ? 1_000 : 200);
      } catch {
        if (!active) return;
        setSnapshot((current) => ({ ...current, status: "error", diagnostics: ["无法读取桌面运行时状态。"] }));
        timer = window.setTimeout(refresh, 200);
      }
    };
    void refresh();
    return () => {
      active = false;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [mode, pollGeneration]);

  const retry = async () => {
    clientKey.current = "";
    setClient(null);
    setSnapshot((current) => ({ ...current, status: "starting" }));
    try {
      await invoke("restart_backend");
    } catch (error) {
      setSnapshot((current) => ({
        ...current,
        status: "error",
        diagnostics: [...current.diagnostics, error instanceof Error ? error.message : String(error)],
      }));
    } finally {
      setPollGeneration((generation) => generation + 1);
    }
  };

  const runtime = { status: snapshot.status, address: snapshot.baseUrl, mode, diagnostics: snapshot.diagnostics, retry };
  if (!client) {
    return <BackendRuntimeContext.Provider value={runtime}><BackendGate runtime={runtime} /></BackendRuntimeContext.Provider>;
  }
  return (
    <BackendRuntimeContext.Provider value={runtime}>
      <TaskApiProvider client={client}>{children}</TaskApiProvider>
    </BackendRuntimeContext.Provider>
  );
}

function BackendGate({ runtime }: { runtime: BackendRuntimeValue }) {
  if (runtime.status === "starting") {
    return <div className="backend-gate"><Spin size="large" /><Typography.Title level={3}>正在启动本地服务...</Typography.Title></div>;
  }
  const detail = runtime.diagnostics.slice(-8).join("\n") || "本地服务没有返回可用诊断。";
  return (
    <div className="backend-gate">
      <Result
        status="error"
        title="本地服务已停止"
        subTitle="请确认端口 8765 未被占用，并重试启动。"
        extra={<Button type="primary" onClick={() => void runtime.retry()}>重试</Button>}
      />
      <Typography.Paragraph className="backend-diagnostics" code copyable>{detail}</Typography.Paragraph>
    </div>
  );
}
