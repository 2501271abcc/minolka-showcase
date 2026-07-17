"""
app/db/estimate_revision_repository.py — estimate_revisions テーブルへのアクセス

2026-07-06決定「残作業0で未完了の場合の再見積もり保存方式」（docs/decisions.md参照）。

背景: feedback_logs導入時（2026-07-04〜06）に「tasks.estimated_minutesは元の見積もり
として不変に保つ」という非破壊方針を決めた。そのため、残作業が0になっても
まだ終わっていない場合の「あと何分かかりそうか」を保存する先が未定義だった
（estimated_minutesを上書きすると、Phase 4で予定していた「当初見積もりの精度」の
検証が原理的にできなくなるため）。

方式（feedback_logsと同じ「追記専用ログテーブル」パターンを踏襲）:
- estimate_revisionsに、再見積もり時点での「実効見積もり合計（分）」を1件追記する。
  ここでいう「実効見積もり合計」とは、その時点までの消化合計 + ユーザーが答えた
  「あと何分」の値（呼び出し側で計算して渡す。このモジュール自体は合計値を
  そのまま保存するだけで、消化合計の取得は行わない）。
- 実効見積もり = そのタスクの最新のestimate_revisions行があればその値、
  なければtasks.estimated_minutesをそのまま使う（app.agents.scheduler側で計算）。
- 何度でも再見積もりでき、履歴がすべて残る（何回再見積もりが必要だったかは
  Phase 4の見積もり精度分析にそのまま使える）。
- tasks.estimated_minutesは一切更新しない（元の見積もりとして永久に不変）。

user_id は認証未実装のため、他のリポジトリ関数と同様に呼び出し側から明示的に渡す
（.env の TEST_USER_ID を使う想定）。
"""

from datetime import datetime, timezone

from app.db.client import get_current_user_id, get_supabase_client


class InvalidRevisedMinutesError(Exception):
    """revised_total_minutes が正の整数でない場合に送出する例外"""
    pass


def log_estimate_revision(user_id: str, task_id: str, revised_total_minutes: int) -> dict:
    """
    タスクの再見積もり（実効見積もり合計・分）をestimate_revisionsに1件追記する。

    tasksテーブルは更新しない（estimated_minutesは元の見積もりとして不変に保つ）。
    同じタスクへ複数回記録でき、実効見積もりは最新の1件から導出される
    （app.agents.scheduler.attach_remaining_minutes参照）。

    Parameters
    ----------
    user_id : str
        記録するユーザーのid（UUID）。
    task_id : str
        対象タスクのid（UUID）。存在しないidの場合はDB側の外部キー制約で
        エラーになる（このモジュールでは事前チェックしない）。
    revised_total_minutes : int
        再見積もり時点での「実効見積もり合計（分）」。呼び出し側で
        「これまでの消化合計 + あと何分」を計算して渡す。1以上の整数のみ許容する。

    Returns
    -------
    dict
        保存されたレコード。

    Raises
    ------
    InvalidRevisedMinutesError
        revised_total_minutes が正の整数でない場合。
    """
    # boolはintのサブクラスのため明示的に弾く（feedback_repository.pyと同じ理由）
    if isinstance(revised_total_minutes, bool) or not isinstance(revised_total_minutes, int):
        raise InvalidRevisedMinutesError(
            f"revised_total_minutes={revised_total_minutes!r} は整数ではありません。"
        )
    if revised_total_minutes <= 0:
        raise InvalidRevisedMinutesError(
            f"revised_total_minutes={revised_total_minutes} は1以上を指定してください。"
        )

    row = {
        "user_id": user_id,
        "task_id": task_id,
        "revised_total_minutes": revised_total_minutes,
        "revised_at": datetime.now(timezone.utc).isoformat(),
    }

    client = get_supabase_client()
    response = client.table("estimate_revisions").insert(row).execute()
    return response.data[0] if response.data else {}


def get_latest_revised_totals(task_ids: list[str]) -> dict[str, int]:
    """
    タスクID群それぞれの最新の再見積もり合計（revised_total_minutes）を取得する。

    残作業導出（scheduler.attach_remaining_minutes）で、estimated_minutesの
    代わりに使う「実効見積もり」を決めるために使う。supabase-pyには
    「グループごとに最新の1件」を直接取るサポートがないため、対象行を取得して
    Python側でrevised_atが最も新しいものを選ぶ（feedback_repository.get_actual_minutes_totals
    と同様、1ユーザーのアクティブタスク規模では問題にならない想定）。

    Parameters
    ----------
    task_ids : list[str]
        対象タスクのidリスト。空リストの場合はDBに問い合わせず空dictを返す。

    Returns
    -------
    dict[str, int]
        {task_id: 最新のrevised_total_minutes}。再見積もりが1件もないtask_idは
        キー自体含まれない（呼び出し側は .get(task_id) で参照し、Noneなら
        再見積もりなしと判定する）。
    """
    if not task_ids:
        return {}

    client = get_supabase_client()
    response = (
        client.table("estimate_revisions")
        .select("task_id, revised_total_minutes, revised_at")
        # 2026-07-08追加（S-1対応）: RLSに加えアプリ層でも自ユーザーに絞る多層防御
        .eq("user_id", get_current_user_id())
        .in_("task_id", task_ids)
        .execute()
    )

    latest_at: dict[str, str] = {}
    latest_value: dict[str, int] = {}
    for row in response.data or []:
        task_id = row.get("task_id")
        revised_at = row.get("revised_at")
        value = row.get("revised_total_minutes")
        if not task_id or not revised_at or value is None:
            continue
        if task_id not in latest_at or revised_at > latest_at[task_id]:
            latest_at[task_id] = revised_at
            latest_value[task_id] = value

    return latest_value


if __name__ == "__main__":
    # 簡易動作確認: 実データを汚さないよう、ここでは入力検証のみ確認する
    # （実際の記録→実効見積もり導出の検証はapp/dev/verify_estimate_revision.pyを使う）
    for bad_value in (0, -10, 1.5, True, "45"):
        try:
            log_estimate_revision("dummy-user", "dummy-task", bad_value)  # type: ignore[arg-type]
            print(f"NG: {bad_value!r} が例外になりませんでした")
        except InvalidRevisedMinutesError as e:
            print(f"OK: {bad_value!r} → {e}")
