"""
app/utils/priority.py — priority_score 計算ロジック

計算式・補正テーブルは requirements.md の「priority_score の計算式」に準拠。
締切補正は「今日」からの残り日数に依存するため、保存時の一発計算ではなく
スケジューラ（scheduler.py）が「今日の計画提案」のたびに呼び出す想定。
"""

from datetime import date, datetime
from typing import Optional, Union


def _parse_date(value: Optional[Union[str, date]]) -> Optional[date]:
    if value is None:
        return None
    if isinstance(value, date):
        return value
    return datetime.strptime(value, "%Y-%m-%d").date()


def _desire_bonus(desire_level: Optional[str]) -> float:
    return {"high": 30, "mid": 20, "low": 10}.get(desire_level, 0)


def _due_date_bonus(due_date: Optional[date], today: date) -> float:
    """
    締切補正（2026-07-03改訂: 上限付きの緊急度ボーナス、最大+30）。

    「期限超過するほど際限なく点数が上がる」旧式は廃止。今日・期限超過は
    +30で頭打ちにし、importance_level（最大100点）が常に支配的になるようにする。
    期限超過そのものへの対処（残作業を今日へ全量割り当てる）は
    scheduler.py側のtoday_needed計算（逆算方式）が担う。ここではあくまで
    「複数の締切型タスクのどちらを優先するか」の補助指標としてのみ機能する。
    """
    if due_date is None:
        return 0

    days_left = (due_date - today).days

    if days_left <= 0:
        # 今日・期限超過（上限固定、経過日数による追加加算はしない）
        return 30
    if days_left == 1:
        return 20
    if days_left <= 3:
        return 15
    if days_left <= 7:
        return 10
    if days_left <= 14:
        return 5
    # 15日以上: +0
    return 0


def _duration_bonus(estimated_minutes: Optional[int]) -> float:
    if estimated_minutes is None:
        return 0
    if estimated_minutes <= 15:
        return 10
    if estimated_minutes <= 30:
        return 5
    return 0


def calculate_priority_score(task: dict, today: Optional[date] = None) -> float:
    """
    tasksテーブルの1レコード(dict)からpriority_scoreを計算する。

    必要なキー: importance_level, task_type, due_date（締切型のみ）,
               desire_level（意欲型のみ）, estimated_minutes
    """
    if today is None:
        today = date.today()

    importance_level = task.get("importance_level") or 0
    score = importance_level * 10

    task_type = task.get("task_type")
    if task_type == "desire_driven":
        score += _desire_bonus(task.get("desire_level"))
    elif task_type == "deadline_driven":
        due_date = _parse_date(task.get("due_date"))
        score += _due_date_bonus(due_date, today)

    score += _duration_bonus(task.get("estimated_minutes"))

    return score


if __name__ == "__main__":
    # 簡易動作確認
    sample = {
        "importance_level": 10,
        "task_type": "deadline_driven",
        "due_date": "2026-07-03",
        "estimated_minutes": 60,
    }
    print("priority_score:", calculate_priority_score(sample, today=date(2026, 7, 2)))