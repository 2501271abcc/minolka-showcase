import type { EstimateConfirmationTarget, OrganizeResult, TaskRecord } from "../types/task";
import { supabase } from "./supabase";

const API_BASE_URL = process.env.EXPO_PUBLIC_API_BASE_URL ?? "http://localhost:8000";

export class ApiError extends Error {
  status: number;

  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

async function apiFetch<T>(path: string, init: RequestInit = {}): Promise<T> {
  const { data } = await supabase.auth.getSession();
  const accessToken = data.session?.access_token;
  if (!accessToken) {
    throw new ApiError(401, "ログインしていません。");
  }

  const res = await fetch(`${API_BASE_URL}${path}`, {
    ...init,
    headers: {
      ...(init.body ? { "Content-Type": "application/json" } : {}),
      Authorization: `Bearer ${accessToken}`,
      ...init.headers,
    },
  });

  if (!res.ok) {
    const body = await res.json().catch(() => null);
    throw new ApiError(res.status, body?.detail ?? `リクエストに失敗しました（status=${res.status}）`);
  }

  return res.json();
}

export function createTask(title: string): Promise<TaskRecord> {
  return apiFetch<TaskRecord>("/tasks", {
    method: "POST",
    body: JSON.stringify({ title }),
  });
}

export function listTasks(includeInactive = false): Promise<TaskRecord[]> {
  return apiFetch<TaskRecord[]>(`/tasks?include_inactive=${includeInactive}`);
}

export function classifyOrganize(): Promise<OrganizeResult> {
  return apiFetch<OrganizeResult>("/organize/classify", { method: "POST" });
}

export function resolveMissingDueDate(
  taskId: string,
  data: Record<string, unknown>,
  dueDate: string | null
): Promise<{ task_id: string; task_type: string; record: TaskRecord }> {
  return apiFetch("/organize/resolve-missing-due-date", {
    method: "POST",
    body: JSON.stringify({ task_id: taskId, data, due_date: dueDate }),
  });
}

export function updateEstimate(taskId: string, estimatedMinutes: number): Promise<TaskRecord> {
  return apiFetch(`/tasks/${taskId}/estimate`, {
    method: "PATCH",
    body: JSON.stringify({ estimated_minutes: estimatedMinutes }),
  });
}

export type { EstimateConfirmationTarget };
