"""
app/agents/feedback.py — 完了報告（actual_minutes記録）の対話フロー

2026-07-04決定「feedback_logsを最小構成で前倒し実装する」（docs/decisions.md参照）の
記録フロー部分。requirements.md「フィードバック記録（actual_minutes）」準拠。

- 記録入力は「提示した分数のワンタップ確定」（「予定の45分やった？→はい」）を基本とし、
  毎日の記録が摩擦にならないようにする。CLIではEnterキーが「はい」に相当し、
  実際の時間が違う場合のみ分数を入力してもらう。
- 提示する分数は、締切型ならtoday_needed（今日の目安）、意欲型なら残作業とする。
- 記録してもtasksテーブルのestimated_minutesは更新しない（元の見積もりとして不変。
  残作業は導出値。app/db/feedback_repository.pyのdocstring参照）。
- 残作業が0になっても自動で完了(done)にはせず、完了確認を促すのみとする。
  「まだ終わっていない」場合は「あと何分かかりそうか」を質問し、
  estimate_revisionsへ再見積もり（実効見積もり合計）を追記する
  （2026-07-06決定・実装。estimated_minutes自体は上書きしない。
  app/db/estimate_revision_repository.py参照）。

LLMは使わない（記録・残作業計算・提示文はすべてルールベース）。
"""

from datetime import date

from app.agents.scheduler import (
    _fetch_active_tasks,
    attach_remaining_minutes,
    compute_today_needed,
)
from app.db.estimate_revision_repository import (
    InvalidRevisedMinutesError,
    get_latest_revised_totals,
    log_estimate_revision,
)
from app.db.feedback_repository import (
    InvalidActualMinutesError,
    get_actual_minutes_totals,
    log_actual_minutes,
)
from app.db.tasks_repository import update_task_status

TASK_TYPE_LABELS = {
    "deadline_driven": "締切",
    "desire_driven": "意欲",
}


def _suggest_minutes(task: dict, today: date) -> int:
    """
    ワンタップ確定で提示する分数を決める。

    締切型: today_needed（今日の目安。スケジュール提示と同じ値になる）
    意欲型（またはtoday_neededが0）: 残作業全量
    どちらも0（残作業なし等）の場合は0を返し、呼び出し側で手入力にフォールバックする。
    """
    today_needed = compute_today_needed(task, today=today)
    if today_needed > 0:
        return today_needed
    remaining = task.get("_remaining_estimated")
    return remaining if remaining else 0


def _format_task_line(index: int, task: dict) -> str:
    """タスク選択リストの1行を組み立てる。"""
    label = TASK_TYPE_LABELS.get(task.get("task_type"), "?")
    remaining = task.get("_remaining_estimated")
    if remaining is None:
        remaining_text = "残り時間: 見積もりなし"
    else:
        remaining_text = f"残り約{remaining}分"
    parts = [f"  {index}. 【{label}】{task.get('title')}（{remaining_text}"]
    if task.get("task_type") == "deadline_driven" and task.get("due_date"):
        parts.append(f"、締切: {task.get('due_date')}")
    parts.append("）")
    return "".join(parts)


def _ask_minutes(suggested: int) -> int | None:
    """
    実際にやった分数を質問する。

    suggested > 0 の場合はワンタップ確定（Enter=提示分数をそのまま記録）。
    それ以外は分数の直接入力のみ。不正な入力の場合はNoneを返し、記録を中止する。
    """
    if suggested > 0:
        raw = input(
            f"予定の{suggested}分やりましたか？（Enterで{suggested}分を記録、"
            "違う場合は実際の分数を入力） "
        ).strip()
        if not raw:
            return suggested
    else:
        raw = input("何分やりましたか？（分数を入力） ").strip()

    try:
        minutes = int(raw)
    except ValueError:
        print("分数として認識できなかったため、記録を中止しました。")
        return None
    if minutes <= 0:
        print("1以上の分数を入力してください。記録を中止しました。")
        return None
    return minutes


def record_progress_interactive(user_id: str) -> None:
    """
    CLIから対話的にactual_minutesを記録する。

    フロー:
    1. アクティブなタスク（todo/in_progress）を残作業つきで一覧表示する
    2. 記録するタスクを番号で選ぶ
    3. 提示分数をEnterでワンタップ確定（違う場合は実分数を入力）
    4. 記録後の残作業を表示する。残作業0なら完了確認を促す（自動完了はしない）。
       完了確認で「まだ終わっていない」場合は、続けて「あと何分」を質問し、
       estimate_revisionsへ再見積もりを記録する（2026-07-06追加）
    """
    today = date.today()
    tasks = _fetch_active_tasks()
    attach_remaining_minutes(tasks)

    if not tasks:
        print("記録できるタスクがありません（アクティブなタスクが0件です）。")
        return

    print("どのタスクの進み具合を記録しますか？")
    for i, t in enumerate(tasks, start=1):
        print(_format_task_line(i, t))

    raw = input("番号を選んでください（Enterでキャンセル） ").strip()
    if not raw:
        print("記録をキャンセルしました。")
        return
    try:
        task = tasks[int(raw) - 1]
    except (ValueError, IndexError):
        print("番号が正しく認識できなかったため、記録を中止しました。")
        return

    minutes = _ask_minutes(_suggest_minutes(task, today))
    if minutes is None:
        return

    try:
        log_actual_minutes(user_id, task["id"], minutes)
    except InvalidActualMinutesError as e:
        print(f"記録できませんでした: {e}")
        return

    # 記録後の残作業を再計算して結果を伝える（DBの合計を取り直すことで、
    # 二重記録や他端末からの記録もそのまま反映される）。
    # estimated_minutesがそのまま基準ではなく、estimate_revisions（再見積もり、
    # 2026-07-06追加）に最新行があればそちらを「実効見積もり」として使う。
    # attach_remaining_minutes()と同じ計算をここでも行うのは、記録直後の
    # 最新合計で再計算する必要があるため（呼び出し時点のtasksリストのキャッシュ値は使わない）。
    totals = get_actual_minutes_totals([task["id"]])
    total_spent = totals.get(task["id"], 0)
    estimated = task.get("estimated_minutes")
    revised_totals = get_latest_revised_totals([task["id"]])
    effective_estimate = revised_totals.get(task["id"], estimated)

    print(f"「{task.get('title')}」に{minutes}分を記録しました。")
    if effective_estimate is None:
        print(f"（これまでの合計: {total_spent}分。このタスクは見積もりがないため、残り時間は計算しません）")
        return

    remaining = max(effective_estimate - total_spent, 0)
    if remaining > 0:
        print(f"残りは約{remaining}分です（見積もり{effective_estimate}分中、合計{total_spent}分消化）。")
        return

    # 残作業0: 自動完了にはせず、完了確認のみ促す（2026-07-04決定）
    print(f"見積もりの{effective_estimate}分に到達しました（合計{total_spent}分消化）。")
    answer = input("このタスクは終わりましたか？ 完了にしますか？（y/N） ").strip().lower()
    if answer == "y":
        update_task_status(task["id"], "done")
        print("完了にしました。おつかれさまでした！")
        return

    # まだ終わっていない: 再見積もり（あと何分）を尋ね、estimate_revisionsに
    # 実効見積もり合計（total_spent + あと何分）を追記する（2026-07-06実装）。
    # Enterでスキップでき、記録を強制しない（3択方式の「あとで」と同じ考え方）。
    raw = input(
        "あと何分かかりそうですか？（Enterでスキップ、あとで記録できます） "
    ).strip()
    if not raw:
        print(
            "再見積もりはスキップしました。残り時間は0分と表示されますが、"
            "タスクは今後も一覧に残ります。"
        )
        return

    try:
        additional_minutes = int(raw)
    except ValueError:
        print("分数として認識できなかったため、再見積もりはスキップしました。")
        return
    if additional_minutes <= 0:
        print("1以上の分数を入力してください。再見積もりはスキップしました。")
        return

    revised_total = total_spent + additional_minutes
    try:
        log_estimate_revision(user_id, task["id"], revised_total)
    except InvalidRevisedMinutesError as e:
        print(f"再見積もりを記録できませんでした: {e}")
        return

    print(
        f"あと{additional_minutes}分として再見積もりしました"
        f"（実効見積もり合計: {revised_total}分）。次回はこの値をもとに残り時間を計算します。"
    )


if __name__ == "__main__":
    from app.db.client import get_current_user_id

    # 2026-07-07変更: Supabase Auth導入に伴い、ログインユーザーのuser_idを使う
    _test_user_id = get_current_user_id()
    record_progress_interactive(_test_user_id)
