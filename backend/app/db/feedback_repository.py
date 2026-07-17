"""
app/db/feedback_repository.py — feedback_logs テーブルへのアクセス

2026-07-04決定（docs/decisions.md「feedback_logsを最小構成で前倒し実装する」参照）:
本来Phase 4（学習）の想定だったfeedback_logsテーブルを、actual_minutes記録のために
最小構成（id / user_id / task_id / actual_minutes / logged_at）でPhase 3中に
前倒し作成する。completed_as_scheduled / condition_note はPhase 4着手時に列追加する。

残作業の導出値方式:
`tasks.estimated_minutes` は「元の見積もり」として破壊的に更新しない。
残作業 = estimated_minutes − SUM(actual_minutes) を導出値として都度計算する
（priority_score / today_neededと同じ扱い）。消化合計が見積もりを超えた場合、
残作業は0にクランプする（超過分は過小見積もりのシグナルとしてログに残り、
Phase 4の見積もり補正に使う）。導出の実装は app.agents.scheduler 側にあり、
このモジュールは記録と消化合計の取得のみを責務とする。

user_id は認証未実装のため、他のリポジトリ関数と同様に呼び出し側から明示的に渡す
（.env の TEST_USER_ID を使う想定。このモジュール自体はuser_idを固定しない）。
"""

from datetime import date, datetime, timezone

from app.db.client import get_current_user_id, get_supabase_client


class InvalidActualMinutesError(Exception):
    """actual_minutes が正の整数でない場合に送出する例外"""
    pass


def log_actual_minutes(user_id: str, task_id: str, actual_minutes: int) -> dict:
    """
    タスクに実際に使った時間（分）をfeedback_logsに1件追記する。

    tasksテーブルは更新しない（estimated_minutesは元の見積もりとして不変に保つ）。
    同じタスクへ複数回記録でき、残作業は消化合計から都度導出される。

    Parameters
    ----------
    user_id : str
        記録するユーザーのid（UUID）。
    task_id : str
        対象タスクのid（UUID）。存在しないidの場合はDB側の外部キー制約で
        エラーになる（このモジュールでは事前チェックしない）。
    actual_minutes : int
        実際にかかった時間（分）。1以上の整数のみ許容する。

    Returns
    -------
    dict
        保存されたレコード。

    Raises
    ------
    InvalidActualMinutesError
        actual_minutes が正の整数でない場合。
    """
    # boolはintのサブクラスのため明示的に弾く（True→1として記録される事故を防ぐ）
    if isinstance(actual_minutes, bool) or not isinstance(actual_minutes, int):
        raise InvalidActualMinutesError(
            f"actual_minutes={actual_minutes!r} は整数ではありません。"
        )
    if actual_minutes <= 0:
        raise InvalidActualMinutesError(
            f"actual_minutes={actual_minutes} は1以上を指定してください。"
        )

    row = {
        "user_id": user_id,
        "task_id": task_id,
        "actual_minutes": actual_minutes,
        "logged_at": datetime.now(timezone.utc).isoformat(),
    }

    client = get_supabase_client()
    response = client.table("feedback_logs").insert(row).execute()
    return response.data[0] if response.data else {}


def get_actual_minutes_totals(task_ids: list[str]) -> dict[str, int]:
    """
    タスクID群それぞれの消化合計（SUM(actual_minutes)）を取得する。

    残作業導出（scheduler.attach_remaining_minutes）で使う。supabase-pyには
    GROUP BYの直接サポートがないため、対象行を取得してPython側で合算する
    （1ユーザーのアクティブタスク規模では問題にならない想定）。

    Parameters
    ----------
    task_ids : list[str]
        対象タスクのidリスト。空リストの場合はDBに問い合わせず空dictを返す。

    Returns
    -------
    dict[str, int]
        {task_id: 消化合計(分)}。記録が1件もないtask_idはキー自体含まれない
        （呼び出し側は .get(task_id, 0) で参照する）。
    """
    if not task_ids:
        return {}

    client = get_supabase_client()
    response = (
        client.table("feedback_logs")
        .select("task_id, actual_minutes")
        # 2026-07-08追加（S-1対応）: RLSに加えアプリ層でも自ユーザーに絞る多層防御
        .eq("user_id", get_current_user_id())
        .in_("task_id", task_ids)
        .execute()
    )

    totals: dict[str, int] = {}
    for row in response.data or []:
        task_id = row.get("task_id")
        minutes = row.get("actual_minutes") or 0
        totals[task_id] = totals.get(task_id, 0) + minutes
    return totals


def get_task_log_dates(task_ids: list[str]) -> dict[str, list[date]]:
    """
    タスクID群それぞれについて、記録が実際にあった日付（logged_atの日付部分、
    重複除去・昇順）の一覧を取得する。

    用途: 意欲型のソフト締切到達時の「おすすめ判定」
    （app/utils/soft_deadline_recommendation.py）で、直近の取り組み状況
    （連続実施日数・最終記録からの経過日数）を計算するための材料にする。
    get_actual_minutes_totals()と違い合計分数ではなく「いつ記録したか」を
    返す点が異なる（両者は用途が違うため別関数として分離する）。

    Parameters
    ----------
    task_ids : list[str]
        対象タスクのidリスト。空リストの場合はDBに問い合わせず空dictを返す。

    Returns
    -------
    dict[str, list[date]]
        {task_id: [記録日（date型）, ...]}（昇順・重複なし）。
        記録が1件もないtask_idはキー自体含まれない。
    """
    if not task_ids:
        return {}

    client = get_supabase_client()
    response = (
        client.table("feedback_logs")
        .select("task_id, logged_at")
        # 2026-07-08追加（S-1対応）: RLSに加えアプリ層でも自ユーザーに絞る多層防御
        .eq("user_id", get_current_user_id())
        .in_("task_id", task_ids)
        .execute()
    )

    dates_by_task: dict[str, set] = {}
    for row in response.data or []:
        task_id = row.get("task_id")
        logged_at = row.get("logged_at")
        if not task_id or not logged_at:
            continue
        # logged_atはTIMESTAMPTZ（ISO8601文字列）で返る。日付部分だけを使う。
        # Python 3.10のdatetime.fromisoformat()は末尾"Z"を解釈できないため、
        # 明示的に"+00:00"へ置き換えてから変換する（Supabase側の返却形式ゆれ対策）。
        logged_date = datetime.fromisoformat(logged_at.replace("Z", "+00:00")).date()
        dates_by_task.setdefault(task_id, set()).add(logged_date)

    return {task_id: sorted(days) for task_id, days in dates_by_task.items()}


if __name__ == "__main__":
    # 簡易動作確認: 実データを汚さないよう、ここでは入力検証のみ確認する
    # （実際の記録→残作業導出の検証は app/dev/verify_feedback.py を使う）
    for bad_value in (0, -10, 1.5, True, "45"):
        try:
            log_actual_minutes("dummy-user", "dummy-task", bad_value)  # type: ignore[arg-type]
            print(f"NG: {bad_value!r} が例外になりませんでした")
        except InvalidActualMinutesError as e:
            print(f"OK: {bad_value!r} → {e}")
