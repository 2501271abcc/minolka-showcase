"""
app/agents/soft_deadline.py — 意欲型ソフト締切「到達時4択」の対話フロー

requirements.md「意欲型タスクのソフト締切（目標日）」・2026-07-06のユーザー方針
決定準拠。目標日（due_date）に到達した（today以下になった）意欲型タスクについて、
放置せず「次の一歩」をユーザーに選んでもらう。

提示タイミング（2026-07-06決定）: 専用のナッジ画面は作らず、「今日の計画提案」
（app/agents/scheduler.run_interactive_schedule()）の冒頭、未分類タスクの
整理promptと同じ並びで確認事項として提示する。

4択（①目標日を延長する／②期限なしで続ける／③手放す（アーカイブ）／
④締切型に変換する）をそのまま並べるのではなく、直近の取り組み状況
（feedback_logsの記録日）からルールベースで1つ「おすすめ」を算出し、
理由とともに提示する（app/utils/soft_deadline_recommendation.py）。
最終的な選択は常にユーザーが行う（おすすめはEnterで選べるデフォルト値）。

LLMは使わない（判定・提示文ともにルールベース／定型文）。
"""

from datetime import date

from app.db.client import get_current_user_id, get_supabase_client
from app.db.feedback_repository import get_task_log_dates
from app.db.tasks_repository import (
    archive_task,
    clear_task_due_date,
    convert_to_deadline_driven,
    extend_task_due_date,
)
from app.utils.soft_deadline_recommendation import (
    RECOMMEND_ARCHIVE,
    RECOMMEND_CONVERT_DEADLINE,
    RECOMMEND_EXTEND,
    RECOMMEND_NO_DEADLINE,
    compute_log_stats,
    recommend_soft_deadline_action,
)

# 4択の表示順・番号は仕様（requirements.md）の順序に固定する。
_CHOICES = [
    (RECOMMEND_EXTEND, "目標日を延長する"),
    (RECOMMEND_NO_DEADLINE, "期限なしで続ける"),
    (RECOMMEND_ARCHIVE, "手放す（アーカイブ）"),
    (RECOMMEND_CONVERT_DEADLINE, "締切型タスクへ変更する"),
]
_ACTION_BY_NUMBER = {str(i): action for i, (action, _) in enumerate(_CHOICES, start=1)}
_NUMBER_BY_ACTION = {action: str(i) for i, (action, _) in enumerate(_CHOICES, start=1)}


def _parse_due_date(value) -> date | None:
    if value is None:
        return None
    if isinstance(value, date):
        return value
    return date.fromisoformat(value)


def fetch_soft_deadline_reached_tasks(today: date | None = None) -> list[dict]:
    """
    ソフト締切（目標日）に到達した意欲型タスクを取得する。

    条件: type='task' AND task_type='desire_driven' AND status in (todo, in_progress)
          AND due_dateが設定済み AND due_date <= today AND アーカイブ済みでない

    due_date <= today のフィルタはPython側で行う（scheduler._fetch_active_tasks()の
    is_archived判定と同様、tasksテーブルにis_archived列が未追加の環境でも
    動くようにするため、DB側の複雑な複合条件は使わない）。
    """
    if today is None:
        today = date.today()

    client = get_supabase_client()
    response = (
        client.table("tasks")
        .select("*")
        # 2026-07-08追加（S-1対応）: RLSに加えアプリ層でも自ユーザーに絞る多層防御
        .eq("user_id", get_current_user_id())
        .eq("type", "task")
        .eq("task_type", "desire_driven")
        .in_("status", ["todo", "in_progress"])
        .execute()
    )
    rows = response.data or []

    reached = []
    for r in rows:
        if r.get("is_archived"):
            continue
        due_date = _parse_due_date(r.get("due_date"))
        if due_date is not None and due_date <= today:
            reached.append(r)
    return reached


def build_recommendation(task: dict, today: date | None = None) -> dict:
    """1件のタスクについて、記録状況（feedback_logs）を取得しおすすめを算出する。"""
    if today is None:
        today = date.today()
    log_dates_by_task = get_task_log_dates([task["id"]])
    log_stats = compute_log_stats(log_dates_by_task.get(task["id"], []), today=today)
    recommendation = recommend_soft_deadline_action(task, log_stats)
    recommendation["log_stats"] = log_stats
    return recommendation


def format_recommendation_intro(task: dict, recommendation: dict) -> str:
    """おすすめの提示文（定型文）を組み立てる。LLMは使わない。"""
    return (
        f"「{task.get('title')}」の目標日（{task.get('due_date')}）になりました。\n"
        f"おすすめ: {recommendation['label']}\n"
        f"　{recommendation['reason']}"
    )


def _ask_new_due_date() -> str | None:
    raw = input("  新しい目標日を入力してください（YYYY-MM-DD） ").strip()
    if not raw:
        print("  → 日付が入力されなかったため、延長を取り消しました（今回は何もしません）。")
        return None
    try:
        date.fromisoformat(raw)
    except ValueError:
        print("  → 日付として認識できなかったため、延長を取り消しました（今回は何もしません）。")
        return None
    return raw


def resolve_soft_deadline_interactive(task: dict, recommendation: dict) -> None:
    """1件のソフト締切到達タスクを対話的に解決する（4択、おすすめがデフォルト）。"""
    print()
    print(format_recommendation_intro(task, recommendation))
    print("  どうしますか？")
    for action, label in _CHOICES:
        star = "（おすすめ）" if action == recommendation["action"] else ""
        print(f"    {_NUMBER_BY_ACTION[action]}. {label}{star}")

    default_number = _NUMBER_BY_ACTION[recommendation["action"]]
    raw = input(f"  番号を選んでください（Enterで{default_number}: おすすめ） ").strip()
    action = _ACTION_BY_NUMBER.get(raw or default_number)

    try:
        if action == RECOMMEND_EXTEND:
            new_due_date = _ask_new_due_date()
            if new_due_date:
                extend_task_due_date(task["id"], new_due_date)
                print(f"  → 目標日を{new_due_date}に延長しました。")
        elif action == RECOMMEND_NO_DEADLINE:
            clear_task_due_date(task["id"])
            print("  → 目標日をなくし、期限なしで続けることにしました。")
        elif action == RECOMMEND_ARCHIVE:
            archive_task(task["id"])
            print("  → 手放しました（アーカイブ）。あとからいつでも復元できます。")
        elif action == RECOMMEND_CONVERT_DEADLINE:
            convert_to_deadline_driven(task["id"])
            print(f"  → 締切型タスクに変更しました（締切: {task.get('due_date')}）。")
        else:
            print("  → 入力が正しく認識できなかったため、今回は何もしませんでした。")
    except Exception as e:
        # 特にarchive_task()はtasksテーブルにis_archived列が未追加だと失敗する
        # （docs/database.mdのALTER TABLE文が未実行の場合）。ここで落ちて
        # 以降のタスクの確認まで止めてしまわないよう、エラーを表示するだけに留める。
        print(f"  → 更新できませんでした（{e}）。docs/database.mdの手順を確認してください。")


def run_soft_deadline_check_interactive(today: date | None = None) -> int:
    """
    ソフト締切到達タスクをすべて対話的に解決する。

    「今日の計画提案」（app/agents/scheduler.run_interactive_schedule()）の
    冒頭から呼ばれる想定。対象が0件なら何も表示せずすぐ戻る。

    Returns
    -------
    int
        対象件数（呼び出し元が何もしなかった場合の分岐に使えるよう返す）。
    """
    tasks = fetch_soft_deadline_reached_tasks(today=today)
    if not tasks:
        return 0

    print(f"目標日を迎えた「やりたいこと」が{len(tasks)}件あります。先に次の一歩を確認しましょう。")
    for task in tasks:
        recommendation = build_recommendation(task, today=today)
        resolve_soft_deadline_interactive(task, recommendation)
    print()
    return len(tasks)


if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv()
    count = run_soft_deadline_check_interactive()
    if count == 0:
        print("目標日を迎えた「やりたいこと」はありません。")
