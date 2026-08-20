import { createContext, type ReactNode, useContext } from "react";
import type { CreateTaskRequest, HealthResponse, Task, TaskEvent, TaskLog } from "./task";

export type Unsubscribe = () => void;

export interface TaskApiClient {
  health(): Promise<HealthResponse>;
  createTask(request: CreateTaskRequest): Promise<Task>;
  listTasks(): Promise<Task[]>;
  getTask(id: string): Promise<Task>;
  startTask(id: string): Promise<Task>;
  stopTask(id: string): Promise<Task>;
  getLogs(id: string, limit?: number): Promise<TaskLog[]>;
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
