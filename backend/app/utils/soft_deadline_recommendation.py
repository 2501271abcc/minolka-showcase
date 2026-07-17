"""
app/utils/soft_deadline_recommendation.py — 意欲型ソフト締切「到達時4択」のおすすめ判定

requirements.md「意欲型タスクのソフト締切（目標日）」準拠。目標日（due_date）に
到達した意欲型タスクについて、ユーザーが選ぶ4択
（①目標日を延長する／②期限なしで続ける／③手放す（アーカイブ）／
④締切型に変換する）のうち、どれがそのタスクに合っていそうかをルールベースで
1つ「おすすめ」として提示するための判定ロジック。

方針（2026-07-06決定）:
- LLMは使わない。判定は取り組み状況（feedback_logsの記録日）と
  意欲度・重要度からのルールベースの決定木のみで行う
  （危険度3段階(assess_risk_level)や見積もり確信度(estimate_confidence)と
  同じ「ルールベース代理判定」の設計方針を踏襲する）。
- おすすめはあくまで参考であり、最終的な選択は常にユーザーが行う
  （4択そのものは変えず、デフォルト候補として提示するだけ）。
- 閾値（STALLED_THRESHOLD_DAYS等）は暫定値。危険度3段階の閾値と同様、
  運用しながら見直す前提で導入する。
"""

from datetime import date
from typing import Optional

# 「最近ほとんど取り組めていない」とみなす、最終記録からの経過日数の閾値。
# これを超えたら手放す（アーカイブ）をおすすめする。
STALLED_THRESHOLD_DAYS = 14

# 「毎日少しずつ続けられている」とみなす連続実施日数の閾値。
# これ以上の連続記録があれば習慣化しているとみなし、期限なしで続けるをおすすめする。
HABITUAL_STREAK_THRESHOLD_DAYS = 5

# 「義務になってきた」の代理判定に使う重要度の閾値。
# desire_level='low'（やりたい度が下がっている）かつimportance_levelがこれ以上なら、
# 締切型への変換をおすすめする。
OBLIGATION_IMPORTANCE_THRESHOLD = 7

RECOMMEND_EXTEND = "extend"
RECOMMEND_NO_DEADLINE = "no_deadline"
RECOMMEND_ARCHIVE = "archive"
RECOMMEND_CONVERT_DEADLINE = "convert_deadline"

RECOMMEND_LABELS = {
    RECOMMEND_EXTEND: "目標日を延長する",
    RECOMMEND_NO_DEADLINE: "期限なしで続ける",
    RECOMMEND_ARCHIVE: "手放す（アーカイブ）",
    RECOMMEND_CONVERT_DEADLINE: "締切型タスクへ変更する",
}


def compute_log_stats(log_dates: list[date], today: Optional[date] = None) -> dict:
    """
    タスク1件分の記録日一覧（feedback_repository.get_task_log_dates()の値）から、
    おすすめ判定に使う統計値を計算する。

    Parameters
    ----------
    log_dates : list[date]
        このタスクについて記録があった日付一覧（重複なし、順不同でよい）。
    today : date, optional
        判定基準日。省略時は実行日。

    Returns
    -------
    dict
        {
            "distinct_days": 記録があった日数（全期間）,
            "last_logged_at": 最後に記録した日（date）or None（記録が1件もない場合）,
            "days_since_last_log": 最終記録からの経過日数 or None（記録が1件もない場合）,
            "streak_days": 直近まで連続で記録している日数（記録が今日/昨日で
                途切れていなければ計算、2日以上空いていれば0）,
        }
    """
    if today is None:
        today = date.today()

    if not log_dates:
        return {
            "distinct_days": 0,
            "last_logged_at": None,
            "days_since_last_log": None,
            "streak_days": 0,
        }

    unique_sorted = sorted(set(log_dates))
    last_logged_at = unique_sorted[-1]
    days_since_last_log = (today - last_logged_at).days

    streak_days = 0
    # 最終記録が今日・昨日でなければ「連続記録が現在進行中」とはみなさない
    # （例: 10日間毎日記録した後、10日間放置したタスクをstreak_days=10のまま
    # 「習慣化している」と誤判定しないため）。
    if days_since_last_log <= 1:
        streak_days = 1
        cursor = last_logged_at
        idx = len(unique_sorted) - 2
        while idx >= 0 and (cursor - unique_sorted[idx]).days == 1:
            streak_days += 1
            cursor = unique_sorted[idx]
            idx -= 1

    return {
        "distinct_days": len(unique_sorted),
        "last_logged_at": last_logged_at,
        "days_since_last_log": days_since_last_log,
        "streak_days": streak_days,
    }


def recommend_soft_deadline_action(task: dict, log_stats: dict) -> dict:
    """
    意欲型タスク1件について、目標日到達時4択のおすすめを1つ判定する。

    判定は上から順に評価し、最初に条件が成立したものを採用する
    （優先順位: 停滞 → 習慣化 → 義務化 → それ以外はデフォルトで延長）。

    Parameters
    ----------
    task : dict
        tasksテーブルのレコード。desire_level / importance_level を参照する。
    log_stats : dict
        compute_log_stats()の戻り値。

    Returns
    -------
    dict
        {"action": RECOMMEND_*定数, "label": 表示用ラベル, "reason": 理由文}
    """
    days_since_last_log = log_stats.get("days_since_last_log")
    streak_days = log_stats.get("streak_days", 0)
    desire_level = task.get("desire_level")
    importance_level = task.get("importance_level") or 0

    # 1. 停滞: 一度も記録がない、または最終記録からSTALLED_THRESHOLD_DAYS日以上
    if days_since_last_log is None or days_since_last_log >= STALLED_THRESHOLD_DAYS:
        return {
            "action": RECOMMEND_ARCHIVE,
            "label": RECOMMEND_LABELS[RECOMMEND_ARCHIVE],
            "reason": "最近ほとんど取り組めていないようです。今は他に優先したいことがありそうです。",
        }

    # 2. 習慣化: 直近まで連続して記録が続いている
    if streak_days >= HABITUAL_STREAK_THRESHOLD_DAYS:
        return {
            "action": RECOMMEND_NO_DEADLINE,
            "label": RECOMMEND_LABELS[RECOMMEND_NO_DEADLINE],
            "reason": "毎日少しずつ続けられているので、もう習慣になっているようです。期限を設けず続ける方が合っていそうです。",
        }

    # 3. 義務化: やりたい度が下がっている一方で重要度は高いまま
    if desire_level == "low" and importance_level >= OBLIGATION_IMPORTANCE_THRESHOLD:
        return {
            "action": RECOMMEND_CONVERT_DEADLINE,
            "label": RECOMMEND_LABELS[RECOMMEND_CONVERT_DEADLINE],
            "reason": "やりたいことというより、やる必要があることになっているようです。",
        }

    # 4. デフォルト: 直近も取り組めていて順調
    return {
        "action": RECOMMEND_EXTEND,
        "label": RECOMMEND_LABELS[RECOMMEND_EXTEND],
        "reason": "この調子なら達成できそうです。",
    }


if __name__ == "__main__":
    # 簡易動作確認（実DBは使わずサンプルデータのみで判定ロジックを確認する）
    from datetime import timedelta

    today = date(2026, 7, 6)

    samples = [
        ("記録なし", [], {"desire_level": "high", "importance_level": 5}),
        ("15日前が最後", [today - timedelta(days=15)], {"desire_level": "high", "importance_level": 5}),
        (
            "直近6日連続で記録",
            [today - timedelta(days=i) for i in range(6)],
            {"desire_level": "high", "importance_level": 5},
        ),
        ("重要度高いがやりたい度low", [today], {"desire_level": "low", "importance_level": 8}),
        ("普通に順調", [today - timedelta(days=1)], {"desire_level": "mid", "importance_level": 5}),
    ]

    for name, log_dates, task in samples:
        stats = compute_log_stats(log_dates, today=today)
        rec = recommend_soft_deadline_action(task, stats)
        print(f"[{name}] stats={stats} → {rec['label']}（{rec['reason']}）")
