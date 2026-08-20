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
export type Platform = "xhs" | "dy" | "ks" | "bili" | "wb" | "tieba" | "zhihu";
export type CrawlerType = "search" | "detail" | "creator";
export type LoginType = "qrcode" | "phone" | "cookie";
export type SaveOption = "csv" | "db" | "json" | "jsonl" | "sqlite" | "mongodb" | "excel" | "postgres";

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
}

export interface Task {
  id: string;
  platform: Platform;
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

export class ApiError extends Error {
  constructor(public readonly code: string, message: string, public readonly status?: number) {
    super(message);
    this.name = "ApiError";
  }
}
