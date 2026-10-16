import { createContext, type ReactNode, useContext } from "react";
import type { ResearchKernelDetail, ResearchAction, ResearchActionInput } from "./task";
import type { AgentRunRequest, AgentRunResponse, AiConnection, AiConnectionInput, AiConnectionUpdate, AiModelConnectionResult, AiModelCredentialStatus, AiModelProfile, AiModelProfileInput, AiProviderPreset, AppSettings, CreateTaskRequest, DataClearSummary, Diagnostics, DiagnosticsReport, EngineCatalogEntry, EngineDefinition, HealthResponse, PlatformDefinition, PlatformSession, Research, ResearchCreateRequest, ResearchCreateResponse, ResearchPage, ResultExport, ResultRecordPage, SettingsUpdate, Task, TaskEvent, TaskLog, TaskResult } from "./task";

export type Unsubscribe = () => void;

export interface TaskApiClient {
  health(): Promise<HealthResponse>;
  listPlatforms(): Promise<PlatformDefinition[]>;
  /** Engine control plane: catalog-only lifecycle; the client never sends a URL, path, or command. */
  listEngines(): Promise<EngineDefinition[]>;
  getEngineCatalog(): Promise<EngineCatalogEntry[]>;
  installEngine(engineId: string): Promise<EngineDefinition>;
  updateEngine(engineId: string): Promise<EngineDefinition>;
  uninstallEngine(engineId: string): Promise<EngineDefinition>;
  enableEngine(engineId: string): Promise<EngineDefinition>;
  disableEngine(engineId: string): Promise<EngineDefinition>;
  getSettings(): Promise<AppSettings>;
  updateSettings(settings: SettingsUpdate): Promise<AppSettings>;
  listAiProviders(): Promise<AiProviderPreset[]>;
  listAiConnections(): Promise<AiConnection[]>;
  createAiConnection(input: AiConnectionInput): Promise<AiConnection>;
  updateAiConnection(id: string, input: AiConnectionUpdate): Promise<AiConnection>;
  deleteAiConnection(id: string): Promise<void>;
  setAiConnectionCredential(id: string, credential: string): Promise<AiModelCredentialStatus>;
  deleteAiConnectionCredential(id: string): Promise<AiModelCredentialStatus>;
  testAiConnection(id: string): Promise<AiModelConnectionResult>;
  listAiModels(): Promise<AiModelProfile[]>;
  getAiModel(id: string): Promise<AiModelProfile>;
  createAiModel(input: AiModelProfileInput): Promise<AiModelProfile>;
  updateAiModel(id: string, input: AiModelProfileInput): Promise<AiModelProfile>;
  deleteAiModel(id: string): Promise<void>;
  setAiModelCredential(id: string, credential: string): Promise<AiModelCredentialStatus>;
  deleteAiModelCredential(id: string): Promise<AiModelCredentialStatus>;
  testAiModel(id: string): Promise<AiModelConnectionResult>;
  runAiAgent(request: AgentRunRequest): Promise<AgentRunResponse>;
  createResearch(request: ResearchCreateRequest): Promise<ResearchCreateResponse>;
  listResearch(limit?: number, offset?: number): Promise<ResearchPage>;
  getResearch(id: string): Promise<Research>;
  cancelResearch(id: string): Promise<Research>;
  resumeResearch(id: string): Promise<Research>;
  getResearchKernel(id: string): Promise<ResearchKernelDetail>;
  researchAction(id: string, action: ResearchAction, input?: ResearchActionInput): Promise<unknown>;
  clearData(): Promise<DataClearSummary>;
  getDiagnostics(): Promise<Diagnostics>;
  createDiagnosticsReport(): Promise<DiagnosticsReport>;
  listAccounts(): Promise<PlatformSession[]>;
  getAccount(platform: string): Promise<PlatformSession>;
  verifyAccount(platform: string): Promise<PlatformSession>;
  loginAccount(platform: string): Promise<PlatformSession>;
  reloginAccount(platform: string): Promise<PlatformSession>;
  logoutAccount(platform: string): Promise<PlatformSession>;
  createTask(request: CreateTaskRequest): Promise<Task>;
  listTasks(): Promise<Task[]>;
  getTask(id: string): Promise<Task>;
  startTask(id: string): Promise<Task>;
  stopTask(id: string): Promise<Task>;
  getLogs(id: string, limit?: number): Promise<TaskLog[]>;
  listResults(): Promise<TaskResult[]>;
  getTaskResult(id: string): Promise<TaskResult>;
  getResultRecords(taskId: string, datasetId: string, offset?: number, limit?: number, query?: string): Promise<ResultRecordPage>;
  exportResult(taskId: string, datasetId: string, format: "json" | "jsonl" | "csv"): Promise<ResultExport>;
  openResultFolder(taskId: string): Promise<{ path: string }>;
  subscribeTask(id: string, handler: (event: TaskEvent) => void): Unsubscribe;
}

const TaskApiContext = createContext<TaskApiClient | null>(null);

export function TaskApiProvider({ client, children }: { client: TaskApiClient; children: ReactNode }) {
  return <TaskApiContext.Provider value={client}>{children}</TaskApiContext.Provider>;
}

export function useTaskApi(): TaskApiClient {
  const client = useContext(TaskApiContext);
  if (!client) throw new Error("TaskApiProvider is missing");
  return client;
}
