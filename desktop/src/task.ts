export const taskStatuses = [
  "pending",
  "queued",
  "starting",
  "waiting_login",
  "running",
  "stopping",
  "completed",
  "failed",
  "cancelled",
] as const;

export type TaskStatus = (typeof taskStatuses)[number];
export type Platform = string;
export type CrawlerType = "search" | "detail" | "creator";
export type LoginType = "qrcode" | "phone" | "cookie";
export type SaveOption = "csv" | "json" | "jsonl" | "excel";
export type AccountStatus = "unknown" | "logged_out" | "verifying" | "waiting_login" | "logged_in" | "expired" | "error";

export const aiModelProviders = ["openai", "qwen", "deepseek", "claude", "gemini", "custom"] as const;
export type AiModelProvider = (typeof aiModelProviders)[number];

export const aiCapabilities = ["TEXT", "TOOL_CALLING", "STRUCTURED_OUTPUT", "VISION", "AUDIO_INPUT"] as const;
export type AiCapability = (typeof aiCapabilities)[number];
export type AiCapabilityStatus = "available" | "unavailable" | "unknown";

export interface AiCapabilitySnapshot {
  capability: AiCapability;
  status: AiCapabilityStatus;
  catalogDeclared: boolean;
  verifiedAt: string | null;
  errorCode: string | null;
}

export interface AiModelProfileInput {
  name: string;
  provider: AiModelProvider;
  model: string;
  baseUrl?: string | null;
  timeoutSeconds?: number;
  enabled?: boolean;
  isDefault?: boolean | null;
}

export interface AiModelProfile {
  id: string;
  name: string;
  provider: AiModelProvider;
  model: string;
  baseUrl: string | null;
  timeoutSeconds: number;
  enabled: boolean;
  credentialPresent: boolean;
  isDefault: boolean;
  createdAt: string;
  updatedAt: string;
}

export interface AiModelCredentialStatus {
  credentialPresent: boolean;
}

export interface AiModelConnectionResult {
  provider: AiModelProvider;
  model: string;
  success: boolean;
  latencyMs: number | null;
  errorCode: string | null;
}

export interface AgentRunRequest {
  prompt: string;
  modelProfileId?: string;
  connectionId?: string;
  maxSteps?: number;
  timeoutSeconds?: number;
}

export interface AiProviderPreset {
  providerPresetId: string;
  provider: AiModelProvider;
  displayName: string;
  regionPreset: string | null;
  knownCapabilities: string[];
  capabilities: AiCapability[];
  catalogVersion: string;
  verifiedAt: string;
}

export interface AiConnectionInput {
  providerPresetId: string;
  credential: string;
  enabled?: boolean;
  isDefault?: boolean | null;
}

export interface AiConnectionUpdate {
  enabled?: boolean;
  isDefault?: boolean | null;
}

export interface AiConnection {
  connectionId: string;
  providerPresetId: string;
  displayName: string;
  enabled: boolean;
  isDefault: boolean;
  credentialPresent: boolean;
  connectionStatus: "configured" | "missing_credential" | "disabled" | "legacy";
  textCapabilityStatus: "available" | "unavailable" | "unknown";
  capabilities: AiCapabilitySnapshot[];
  catalogVersion: string | null;
  actualModel: string | null;
  legacy: boolean;
}

export interface AgentRunResponse {
  text: string;
  status: "completed" | "incomplete" | "error";
  steps: number;
  toolCallsCount: number;
  errorCode: string | null;
  modelErrorCode: string | null;
}

export const researchDepths = ["standard", "deep"] as const;
export type ResearchDepth = (typeof researchDepths)[number];

export type ResearchState = "queued" | "running" | "paused" | "completed" | "partial" | "failed" | "cancelling" | "cancelled";
export type ResearchPhase = "planning" | "collecting" | "reporting" | "budget_reached";

export interface ResearchCreateRequest {
  question: string;
  depth: ResearchDepth;
  connectionId?: string;
  idempotencyKey: string;
}

export interface ResearchCreateResponse {
  researchId: string;
  state: ResearchState;
  createdAt: string;
}

/** Safe, server-defined limits; never model configuration or pricing data. */
export interface ResearchBudget {
  maxModelCalls: number;
  maxToolCalls: number;
  maxCollectionTasks: number;
  deadlineSeconds: number;
}

export interface ResearchUsage {
  modelCalls: number;
  toolCalls: number;
  collectionTasks: number;
}

export interface ResearchTaskSummary {
  tasksCreated: number;
  tasksQueued: number;
  tasksRunning: number;
  tasksCompleted: number;
  tasksFailed: number;
}

export interface ResearchOwnedTask {
  taskId: string;
  platform: string;
  crawlerType: CrawlerType;
  status: TaskStatus;
  errorCode: string | null;
}

export interface ResearchAttempt {
  attemptId: string;
  ordinal: number;
  status: string;
  startedAt: string | null;
  finishedAt: string | null;
  provider: string | null;
  actualModel: string | null;
  catalogVersion: string | null;
  routeRole: string | null;
  modelCalls: number;
  toolCalls: number;
  collectionTasks: number;
  completionWatermark: string | null;
  errorCode: string | null;
  outcomeUnknown: boolean;
}

export interface Research {
  researchId: string;
  question: string;
  depth: ResearchDepth;
  state: ResearchState;
  phase: ResearchPhase;
  createdAt: string;
  updatedAt: string;
  startedAt: string | null;
  finishedAt: string | null;
  budget: ResearchBudget;
  usage: ResearchUsage;
  taskSummary: ResearchTaskSummary;
  ownedTasks: ResearchOwnedTask[];
  currentAttempt: number;
  resumable: boolean;
  cancellable: boolean;
  stopReason: string | null;
  errorCode: string | null;
  resultText: string | null;
  /** Non-secret route metadata; omitted only when unavailable. */
  provider?: string | null;
  actualModel?: string | null;
  catalogVersion?: string | null;
  routeRole?: string | null;
  attempts: ResearchAttempt[];
}

export interface ResearchPage {
  items: Research[];
  offset: number;
  limit: number;
  total: number;
}

export interface PlatformSession {
  platform: Platform;
  platformName: string;
  profileId: string;
  status: AccountStatus;
  lastVerifiedAt: string | null;
  updatedAt: string;
  errorCode: string | null;
  errorMessage: string | null;
  supportsLogout: boolean;
}

export interface CreateTaskRequest {
  platform: Platform;
  crawlerType: CrawlerType;
  input: string;
  loginType: LoginType;
  maxItems: number;
  comments: boolean;
  subComments: boolean;
  saveOption: SaveOption;
  headless: boolean;
  browserMode?: "managed" | "existing";
}

export interface Task {
  id: string;
  platform: Platform;
  platformName: string;
  crawlerType: CrawlerType;
  input: string;
  status: TaskStatus;
  createdAt: string;
  startedAt: string | null;
  finishedAt: string | null;
  outputDirectory: string;
  pid: number | null;
  exitCode: number | null;
  errorCode: string | null;
  errorMessage: string | null;
}

export interface TaskLog {
  timestamp: string;
  source: "STDOUT" | "STDERR";
  message: string;
}

export type TaskEventType = "TASK_SNAPSHOT" | "STATUS_CHANGED" | "LOG" | "COMPLETED" | "FAILED";

export interface TaskEvent {
  type: TaskEventType;
  taskId: string;
  timestamp: string;
  data: Record<string, unknown>;
}

export interface HealthResponse {
  status: "ok";
  service: "mediacrawler-desktop";
  apiVersion: "1";
  scheduler: "running" | "stopped";
  activeTaskId: string | null;
}

export interface ResultDataset {
  id: string;
  type: "contents" | "comments" | "creators" | "workbook" | "unknown";
  format: string;
  recordCount: number;
  parseErrors: number;
}

export interface TaskResult {
  id: string;
  taskId: string;
  platform: Platform;
  platformName: string;
  crawlerType: CrawlerType;
  taskStatus: TaskStatus;
  status: "available" | "empty" | "partial" | "discovery_failed" | "missing";
  discoveredAt: string;
  errorMessage: string | null;
  recordCount: number;
  datasets: ResultDataset[];
}

export interface PlatformDefinition {
  id: Platform;
  name: string;
  crawlerTypes: CrawlerType[];
  loginMethods: LoginType[];
  browserModes: ("managed" | "existing")[];
  inputs: Partial<Record<CrawlerType, string>>;
  capabilities: {
    search: boolean;
    detail: boolean;
    creator: boolean;
    comments: boolean;
    subComments: boolean;
    media: boolean;
  };
  defaults: {
    maxItems: number;
    comments: boolean;
    subComments: boolean;
    headless: boolean;
  };
  limits: { minItems: number; maxItems: number };
  result: { datasets: string[]; formats: SaveOption[] };
}

export interface ResultRecord {
  normalized: Record<string, unknown>;
  raw: Record<string, unknown>;
}

export interface ResultRecordPage {
  datasetId: string;
  offset: number;
  limit: number;
  total: number;
  items: ResultRecord[];
}

export interface ResultExport {
  fileName: string;
  path: string;
  recordCount: number;
}

export interface AppSettings {
  general: {
    language: "zh-CN";
    theme: "light" | "dark" | "system";
    startBehavior: "dashboard" | "new" | "tasks";
  };
  browser: {
    mode: "managed" | "existing";
    currentBrowser: "chrome" | "edge" | null;
    detectedBrowsers: { id: "chrome" | "edge"; name: string; installed: boolean }[];
    managedProfiles: { platform: Platform; platformName: string; profileId: string; exists: boolean }[];
  };
  data: { dataDirectory: string; resultsDirectory: string; exportDirectory: string };
  proxy: { mode: "none" | "system" | "manual"; url: string };
  advanced: { defaultMaxItems: number; commentsDefault: boolean; debugLogLevel: "error" | "warning" | "info" | "debug"; backendPort: number };
}

export interface SettingsUpdate {
  general: AppSettings["general"];
  browser: Pick<AppSettings["browser"], "mode">;
  data: Pick<AppSettings["data"], "dataDirectory" | "resultsDirectory">;
  proxy: AppSettings["proxy"];
  advanced: Omit<AppSettings["advanced"], "backendPort">;
}

export interface DataClearSummary {
  tasks: number;
  paths: number;
}

export interface DiagnosticCheck {
  id: string;
  label: string;
  status: "ok" | "warning" | "error";
  code: string;
  message: string;
}

export interface Diagnostics {
  generatedAt: string;
  overallStatus: "ok" | "warning" | "error";
  checks: DiagnosticCheck[];
}

export interface DiagnosticsReport {
  fileName: string;
  content: string;
}

export class ApiError extends Error {
  constructor(public readonly code: string, message: string, public readonly status?: number) {
    super(message);
    this.name = "ApiError";
  }
}
