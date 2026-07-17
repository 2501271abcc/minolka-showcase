"""
app/agents/gap_mode.py — スキマモード（期待値低めの提示）の対話フロー

requirements.md「スキマモード（期待値低めの出し方）」・decisions.md 2026-07-04
「energy_levelの活用方針」準拠。2026-07-06に選定基準・提示場所を決定して実装。

- 目的:「授業中など隙間時間があればやってね」という低プレッシャーな提示方法。
  「今日の計画提案」（毎日1回、締切型必須分・意欲型保護枠を組む場面）とは別の、
  ユーザーが隙間時間に自発的に開く専用フローとする（2026-07-06決定）。
- 候補選定はAIを使わず、ルールベースの自動判定のみ（2026-07-06決定）:
  意欲型（task_type='desire_driven') かつ energy_level='low' のアクティブな
  タスクを対象とする。tasks.schedule_modeカラムは今回使わない
  （常に'normal'のまま。導出値方式で毎回その場で判定するため、schedule_mode列を
  同期させて持つ必要がない。energy_levelの活用方針は「意欲型タスク・スキマモードの
  選定にのみ使う」というdecisions.md 2026-07-04の決定に準拠）。
- 候補が複数あってもpriority_score最高の1件だけを提示する（低プレッシャーの
  趣旨に反しない範囲に絞るため。「まとめて整理」のような複数件レビューはしない）。
- 完了ではなく進捗（何分やったか）のみを記録する（要件通り）。feedback.pyと違い、
  残作業が0になっても「終わりましたか？」の完了確認・再見積もりは行わない
  （低プレッシャーな提示という趣旨のため、ここでは完了判断自体を求めない。
  完了にしたい場合はfeedback.py側の通常の記録フローを使う）。

実行方法（プロジェクトルートで）:
    python -m app.agents.gap_mode
"""

from datetime import date

from app.agents.scheduler import _fetch_active_tasks, attach_remaining_minutes
from app.db.estimate_revision_repository import get_latest_revised_totals
from app.db.feedback_repository import (
    InvalidActualMinutesError,
    get_actual_minutes_totals,
    log_actual_minutes,
)
from app.utils.priority import calculate_priority_score


def select_gap_candidate(tasks: list[dict], today: date | None = None) -> dict | None:
    """
    スキマモード候補（意欲型 AND energy_level='low'）の中から、
    priority_score最高の1件を選ぶ。同点はtitleの昇順で決定的に解決する。

    Parameters
    ----------
    tasks : list[dict]
        _fetch_active_tasks()相当の、アクティブなタスク一覧
        （attach_remaining_minutes()適用前でもよい。ここではpriority_scoreの
        計算にしか使わない）。
    today : date, optional
        priority_score計算の基準日。省略時は実行日。

    Returns
    -------
    dict または None
        候補が1件もない場合はNone。
    """
    if today is None:
        today = date.today()

    candidates = [
        t
        for t in tasks
        if t.get("task_type") == "desire_driven" and t.get("energy_level") == "low"
    ]
    if not candidates:
        return None

    candidates.sort(
        key=lambda t: (-calculate_priority_score(t, today=today), t.get("title") or "")
    )
    return candidates[0]


def format_gap_suggestion(task: dict) -> str:
    """
    低プレッシャーな提示文を組み立てる（定型文、LLM不使用）。

    「全部やらなくてOK」という前提を必ず含め、完了を迫らない言い回しにする。
    """
    remaining = task.get("_remaining_estimated")
    if remaining is not None:
        detail = f"（目安は約{remaining}分ですが、少しだけでも大丈夫です）"
    else:
        detail = "（見積もりはありませんが、少しだけでも大丈夫です）"
    return f"すきま時間の提案です。「{task.get('title')}」を少し進めてみませんか？{detail}"


def run_interactive_gap_mode(user_id: str) -> None:
    """
    スキマモードを対話的に実行する。

    フロー:
    1. 意欲型・energy_level='low'のアクティブなタスクから1件だけ選ぶ
       （複数あってもpriority_score最高の1件のみ提示、低プレッシャーの趣旨のため）
    2. 低プレッシャーな文言で提示する
    3. 進めた場合は分数を記録する（Enterでスキップ、記録を強制しない）
    4. 記録後は残り時間の目安を伝えるのみで、完了確認・再見積もりは行わない
       （feedback.pyの通常記録フローとの役割分担。上記docstring参照）
    """
    today = date.today()
    tasks = _fetch_active_tasks()
    attach_remaining_minutes(tasks)

    candidate = select_gap_candidate(tasks, today=today)
    if candidate is None:
        print(
            "今すきま時間向けのタスクはありません"
            "（意欲型・集中度低め〈energy_level=low〉のタスクがあると提示されます）。"
        )
        return

    print(format_gap_suggestion(candidate))
    raw = input("何分進めましたか？（Enterでスキップ） ").strip()
    if not raw:
        print("今回はスキップしました。またすきま時間があればどうぞ。")
        return

    try:
        minutes = int(raw)
    except ValueError:
        print("分数として認識できなかったため、記録しませんでした。")
        return
    if minutes <= 0:
        print("1以上の分数を入力してください。記録しませんでした。")
        return

    try:
        log_actual_minutes(user_id, candidate["id"], minutes)
    except InvalidActualMinutesError as e:
        print(f"記録できませんでした: {e}")
        return

    print(f"「{candidate.get('title')}」に{minutes}分を記録しました。おつかれさまでした！")

    # 完了ではなく進捗のみを記録する（要件通り）。残りの目安だけ添えて終わる。
    # 記録直後の最新の残作業を見せたいが、完了確認・再見積もりのようなやり取りは
    # 低プレッシャーの趣旨に反するため行わない。
    # feedback.pyと同じく、DBの最新合計を取り直して計算する（キャッシュ値の
    # 使い回しではなく、二重記録等もそのまま反映されるようにする）。
    estimated = candidate.get("estimated_minutes")
    revised_totals = get_latest_revised_totals([candidate["id"]])
    effective_estimate = revised_totals.get(candidate["id"], estimated)
    if effective_estimate is not None:
        totals = get_actual_minutes_totals([candidate["id"]])
        total_spent = totals.get(candidate["id"], 0)
        new_remaining = max(effective_estimate - total_spent, 0)
        print(f"（残りは約{new_remaining}分です）")


if __name__ == "__main__":
    from app.db.client import get_current_user_id

    # 2026-07-07変更: Supabase Auth導入に伴い、ログインユーザーのuser_idを使う
    _test_user_id = get_current_user_id()
    run_interactive_gap_mode(_test_user_id)
