// バックエンド（app/db/tasks_repository.py）が返す生レコードの形状。
// 分類前はほとんどのフィールドがnullのまま保存される。
export interface TaskRecord {
  id: string;
  title: string;
  type: string | null;
  task_type: string | null;
  category: string | null;
  due_date: string | null;
  estimated_minutes: number | null;
  status: string | null;
  classification_status: "pending" | "classifying" | "classified" | "failed";
  created_at: string;
  is_archived?: boolean | null;
}

// POST /organize/classify のレスポンス（app/agents/organize.collect_organize_result()参照）。
export interface OrganizeResult {
  pending_before: number;
  classified_count: number;
  failed_count: number;
  missing_due_date_failures: MissingDueDateFailure[];
  auto_retry_count: number;
  interpretation_cards: InterpretationCard[];
  estimate_confirmation_targets: EstimateConfirmationTarget[];
}

export interface MissingDueDateFailure {
  task_id: string;
  title: string;
  data: Record<string, unknown>;
}

export interface InterpretationCard {
  task_id: string;
  title: string;
  text: string;
}

export interface EstimateConfirmationTarget {
  task_id: string;
  title: string;
  estimated_minutes: number | null;
}
