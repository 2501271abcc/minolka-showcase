"""
app/agents/maintenance.py — AI不要の定期メンテナンスチェック

2026-07-04 decisions.md「n8nの役割を『毎朝の自動スケジュール生成』から再定義」で
持ち越しになっていた関数。n8n等の外部トリガーから定期的に呼び出す想定で、
以下の性質を持つ「読み取り専用」の判定関数として実装する。

- Claude API を呼ばない（分類AIは経由しない。classify_pending_tasks()は呼ばない）。
  そのため classification_status='pending'/'failed' の未分類タスクは対象外とし、
  すでに分類済み（type='task'）のアクティブなタスクのみを見る。
- ユーザー入力の free_minutes を必要としない（scheduler.generate_daily_schedule()
  と違い、空き時間との照合は行わない）。
- DBへの書き戻しは一切行わない（priority_score/today_neededと同じ「その都度計算する
  導出値」の扱いに統一。tasksテーブルはSELECTのみで、UPDATE/INSERTはしない）。

想定用途:
n8nがこの関数（またはこれをラップした将来のAPIエンドポイント）を定期実行し、
戻り値の needs_notification を見て「今日は何分ありますか？」等の通知を
送るかどうかを判断する。

通知手段（2026-07-04決定、docs/decisions.md参照）: フェーズごとに段階導入する。
- MVP（今）    : Discord Webhook（app/notifiers/discord_notifier.py）
- ベータ版     : OSプッシュ通知やアプリ内通知を検討
- 正式版       : モバイルアプリのプッシュ通知（Firebase等）
通知チャネルの差し替えが容易なように、送信処理自体はapp/notifiers配下に
分離してあり、このファイルはrun_maintenance_check_and_notify()経由で
呼び出すだけにとどめる。

通知要否の判定基準（2026-07-04時点の初期案。運用しながら見直す想定。
分類バッチ上限(MAX_CLASSIFY_BATCH_SIZE)と同様、暫定値として導入する）:
- 締切型タスクが1件でも期限超過している（is_overdue=True）
- または、締切型タスクの締切が「今日」または「明日」に迫っている

上記いずれかに該当すれば needs_notification=True とする。意欲型タスクは
そもそも締切に間に合わないというプレッシャーが存在しない（today_neededの概念が
適用されない）ため、この判定には含めない。

2026-07-06追加: 意欲型のソフト締切（目標日）の事前通知
（requirements.md「意欲型タスクのソフト締切」の用途「通知・ナッジ」参照）。
- 対象: 意欲型（desire_driven）タスクでdue_date（目標日）が設定されているもの
- 通知タイミング: 目標日の7日前/前日/当日のみ（SOFT_DEADLINE_NUDGE_DAYS）。
  日数の「範囲」ではなく「一致」で判定するため、1日1回の定期実行（n8n、
  毎朝8時）であれば同じタスクについて同じ閾値で複数回通知することはない
  （状態管理カラムを追加せずに「1日1件まで」の趣旨を満たせる設計）
- 目標日到達後（days_left<0）の継続的な催促はここでは行わない。到達時の
  「次の一歩」（延長/期限なし継続/アーカイブ/締切型に変換の4択）は
  「今日の計画提案」の対話フロー（app/agents/soft_deadline.py）で扱う
  （対話が必要なためDiscord通知だけで完結できないことと、n8n経由の
  read-onlyメンテナンスチェックの責務外であることの2点による）

2026-07-06追加: 通知時刻のユーザー設定（`user_profiles.notification_time`）。
- 毎朝固定（8時）ではなく、ユーザーが設定した時刻に通知したいという要望
  （requirements.md「通知機能」参照）に対応するため、n8n側のトリガーを
  「毎朝1回」から「毎時1回」に変更し、実行のたびにPython側で
  「今が通知していい時刻か」を判定するアーキテクチャに変更した。
- `run_maintenance_check_and_notify(user_id, ...)`の先頭で`_should_notify_now()`を
  呼び、その時が設定時刻の「時」と一致しなければタスクの取得すら行わずに
  即座に戻る（読み取り専用の性質・低コストは維持される）。
- notification_timeが未設定の場合はDEFAULT_NOTIFICATION_HOUR（8時）を使う
  （導入前の「毎朝8時固定」という既存動作を、設定前のデフォルトとして踏襲する）。
- 判定は「時」単位のみ（分は見ない）。ユーザー設定時に分を00へ丸めて保存する
  （app.db.user_profile_repository._normalize_notification_time参照）ため、
  「設定した時刻と実際に通知される時刻がずれる」ことは起きない。
- n8nの実行頻度が1日1回→24回に増えるが、いずれもClaude API等の課金が発生する
  処理ではなく、_should_notify_now()の判定に失敗すればSupabaseへの問い合わせ
  すら行わないため、実質的なランニングコスト増加はない。
"""

from datetime import date, datetime, timezone

from app.agents.scheduler import (
    _fetch_active_tasks,
    attach_remaining_minutes,
    compute_today_needed,
    is_overdue,
)
from app.db.user_profile_repository import get_notification_time
from app.notifiers.discord_notifier import send_discord_notification
from app.utils.priority import calculate_priority_score

# 「締切が近い」とみなす残り日数の上限（0=今日, 1=明日まで含む）。2026-07-04時点の暫定値。
DUE_SOON_THRESHOLD_DAYS = 1

# notification_time未設定時のデフォルト通知時刻（時）。導入前の「毎朝8時固定」を踏襲する。
DEFAULT_NOTIFICATION_HOUR = 8

# 意欲型ソフト締切（目標日）の事前通知タイミング（2026-07-06追加）。
# requirements.md「意欲型タスクのソフト締切」の「7日前/前日/当日のみに絞る」仕様に
# 準拠。範囲ではなく完全一致で判定する（1日1回の定期実行を前提に、同じ閾値での
# 重複通知を状態管理カラムなしで防ぐため）。
SOFT_DEADLINE_NUDGE_DAYS = {7, 1, 0}


def _due_soon(task: dict, today: date, threshold_days: int = DUE_SOON_THRESHOLD_DAYS) -> bool:
    """
    締切型タスクの締切が今日からthreshold_days日以内（今日を含む）に迫っているか判定する。

    期限超過（days_left < 0）はis_overdue()側の責務のためFalseを返す
    （呼び出し側でoverdueとdue_soonを排他的に扱うため）。
    """
    due_date = task.get("due_date")
    if due_date is None:
        return False
    if isinstance(due_date, str):
        due_date = date.fromisoformat(due_date)

    days_left = (due_date - today).days
    return 0 <= days_left <= threshold_days


def _parse_due_date(value) -> date | None:
    if value is None:
        return None
    if isinstance(value, date):
        return value
    return date.fromisoformat(value)


def _soft_deadline_days_left(task: dict, today: date) -> int | None:
    """意欲型タスクの目標日（due_date）までの残り日数を返す。due_date未設定ならNone。"""
    due_date = _parse_due_date(task.get("due_date"))
    if due_date is None:
        return None
    return (due_date - today).days


def _should_notify_now(user_id: str, now: datetime | None = None) -> bool:
    """
    現在時刻の「時」が、そのユーザーの設定済み通知時刻（notification_time）の
    「時」と一致するかどうかを判定する。

    notification_timeが未設定の場合はDEFAULT_NOTIFICATION_HOUR（8時）を使う。
    分は比較しない（notification_time自体が保存時に00へ丸められているため）。

    Parameters
    ----------
    user_id : str
    now : datetime, optional
        判定基準時刻。省略時は実行時刻（ローカルタイム）。テスト用に固定時刻を渡せる。

    Returns
    -------
    bool
    """
    if now is None:
        now = datetime.now()

    configured = get_notification_time(user_id)
    if configured is None:
        target_hour = DEFAULT_NOTIFICATION_HOUR
    else:
        target_hour = int(configured.split(":")[0])

    return now.hour == target_hour


def check_maintenance_status(today: date | None = None) -> dict:
    """
    AI不要の定期メンテナンスチェック本体。

    締切型タスクについて、期限超過・締切間近の状態をfree_minutes非依存で判定する。
    priority_score/today_neededは既存ロジック（priority.py/scheduler.py）をそのまま
    再利用し、ここで計算式を重複実装しない。

    Parameters
    ----------
    today : date, optional
        判定基準日。省略時は実行日（date.today()）。テスト用に固定日付を渡せる。

    Returns
    -------
    dict
        {
            "checked_at": チェック実行時刻（ISO8601, UTC）,
            "needs_notification": bool,
            "overdue_count": int,
            "due_soon_count": int,
            "overdue_tasks": [{"id", "title", "due_date", "today_needed", "priority_score"}, ...],
            "due_soon_tasks": 同上,
        }
    """
    if today is None:
        today = date.today()

    tasks = _fetch_active_tasks()
    # today_neededをスケジューラと同じ残作業ベースで計算する（2026-07-06、
    # feedback_logs導入。SELECTが1回増えるだけで書き戻しはしないため、
    # 「読み取り専用」の性質は変わらない）
    attach_remaining_minutes(tasks)
    deadline_tasks = [t for t in tasks if t.get("task_type") == "deadline_driven"]
    desire_tasks = [t for t in tasks if t.get("task_type") == "desire_driven"]

    overdue_tasks = []
    due_soon_tasks = []

    for t in deadline_tasks:
        info = {
            "id": t.get("id"),
            "title": t.get("title"),
            "due_date": t.get("due_date"),
            "today_needed": compute_today_needed(t, today=today),
            "priority_score": calculate_priority_score(t, today=today),
        }
        if is_overdue(t, today=today):
            overdue_tasks.append(info)
        elif _due_soon(t, today=today):
            due_soon_tasks.append(info)

    # 意欲型ソフト締切（目標日）の事前通知（2026-07-06追加）。
    # 7日前/前日/当日に完全一致する場合のみ対象にする（SOFT_DEADLINE_NUDGE_DAYS参照）。
    soft_deadline_tasks = []
    for t in desire_tasks:
        days_left = _soft_deadline_days_left(t, today)
        if days_left is not None and days_left in SOFT_DEADLINE_NUDGE_DAYS:
            soft_deadline_tasks.append(
                {
                    "id": t.get("id"),
                    "title": t.get("title"),
                    "due_date": t.get("due_date"),
                    "days_left": days_left,
                }
            )

    return {
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "needs_notification": bool(overdue_tasks) or bool(due_soon_tasks) or bool(soft_deadline_tasks),
        "overdue_count": len(overdue_tasks),
        "due_soon_count": len(due_soon_tasks),
        "overdue_tasks": overdue_tasks,
        "due_soon_tasks": due_soon_tasks,
        "soft_deadline_tasks": soft_deadline_tasks,
    }


def format_maintenance_notification(result: dict) -> str:
    """
    check_maintenance_status()の戻り値を、n8n等がそのまま通知文面として使える
    定型文に変換する（LLM不使用）。needs_notification=Falseの場合は空文字を返す。
    """
    if not result["needs_notification"]:
        return ""

    lines = []
    if result["overdue_count"] > 0:
        lines.append(f"期限超過のタスクが{result['overdue_count']}件あります。")
    if result["due_soon_count"] > 0:
        lines.append(f"締切が近いタスクが{result['due_soon_count']}件あります。")
    # 意欲型ソフト締切（目標日）の事前通知（2026-07-06追加）。固定文のみでLLM不使用。
    for t in result.get("soft_deadline_tasks", []):
        days_left = t["days_left"]
        if days_left == 0:
            lines.append(f"「{t['title']}」の目標日は今日です。")
        elif days_left == 1:
            lines.append(f"「{t['title']}」の目標日は明日です。")
        else:
            lines.append(f"「{t['title']}」の目標日まであと{days_left}日です。")
    lines.append("今日は何分くらい時間がありますか？")
    return "\n".join(lines)


def run_maintenance_check_and_notify(
    user_id: str, today: date | None = None, now: datetime | None = None
) -> dict:
    """
    _should_notify_now() → check_maintenance_status() →
    format_maintenance_notification() → send_discord_notification() を
    1本につないだオーケストレーション関数。

    n8nのExecute Commandノード等から `python -m app.agents.maintenance` として
    1コマンドで呼び出す想定（app/main.py（FastAPI）が未実装のため、当面は
    このCLIエントリポイントをn8nから直接叩く運用にする）。2026-07-06から
    n8n側のトリガーは毎時1回になり、このタイミングでない場合は
    _should_notify_now()がFalseを返し、タスクの取得すら行わずに戻る
    （通知時刻のユーザー設定、上記モジュールdocstring参照）。

    通知チャネルはMVP時点ではDiscord Webhook固定だが、ベータ版・正式版での
    差し替えに備え、送信処理自体はapp.notifiers.discord_notifierに分離してある。
    将来チャネルを追加・変更する場合は、このオーケストレーション部分だけを
    書き換えれば良い。

    Parameters
    ----------
    user_id : str
        notification_time設定を参照するユーザーのid。
    today : date, optional
        check_maintenance_status()の判定基準日。省略時は実行日。
    now : datetime, optional
        _should_notify_now()の判定基準時刻。省略時は実行時刻。

    Returns
    -------
    dict
        通知時刻でない場合: {"skipped": True, "needs_notification": False,
        "notification_sent": False}。
        通知時刻の場合: check_maintenance_status()の戻り値に
        "skipped": False と "notification_sent"（bool）を追加したもの。
        通知不要と判定された場合はnotification_sent=Falseで、送信自体を試みない。
    """
    if not _should_notify_now(user_id, now=now):
        return {"skipped": True, "needs_notification": False, "notification_sent": False}

    result = check_maintenance_status(today=today)
    result["skipped"] = False

    if result["needs_notification"]:
        message = format_maintenance_notification(result)
        result["notification_sent"] = send_discord_notification(message)
    else:
        result["notification_sent"] = False

    return result


if __name__ == "__main__":
    from app.db.client import get_current_user_id

    # 簡易動作確認: 実データをチェックし、通知時刻であれば必要に応じてDiscordへ
    # 実際に通知を送る（DISCORD_WEBHOOK_URL未設定の場合は送信スキップ、警告表示のみ）
    # 2026-07-07変更: Supabase Auth導入に伴い、ログインユーザーのuser_idを使う
    _test_user_id = get_current_user_id()
    result = run_maintenance_check_and_notify(_test_user_id)
    print(result)
