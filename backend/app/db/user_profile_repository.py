"""
app/db/user_profile_repository.py — user_profiles テーブルへのアクセス

2026-07-05決定: 意欲型保護枠の「前回値ワンタップ再利用」のために、本来Phase 4以降の
想定だったuser_profilesテーブルを最小構成（last_desire_protection_percent等）で
前倒し作成する（feedback_logsの前倒しと同じ考え方、docs/decisions.md参照）。
timezone/active_hours_start/active_hours_end/tendency_noteはPhase 4で追加する。

surplus_mode（余った時間の使い道設定、2026-07-05追加）は保護枠%と性質が異なる:
保護枠%は「前回値を提案し、毎回Enterで再利用も上書きもできる」方式だが、
surplus_modeは「一度設定したらユーザーが明示的に変更するまで再利用し続ける」
恒久設定として扱う。そのため未設定時にデフォルト値へフォールバックせず、
Noneを返して「初回未設定」であることを呼び出し側が判断できるようにする。

user_id は認証未実装のため、他のリポジトリ関数と同様に .env の TEST_USER_ID を
使う想定（呼び出し側で明示的に渡す設計にし、このモジュール自体はuser_idを固定しない）。
"""

from datetime import datetime, timezone

from app.db.client import get_supabase_client

# 保護枠(%)の初期デフォルト値。user_profilesに行が存在しない/値がNULLの場合に使う。
# 具体的な数値の妥当性はまだ検証していない暫定値（2026-07-05時点）。
DEFAULT_PROTECTION_PERCENT = 20.0


def get_last_protection_percent(user_id: str) -> float:
    """
    直近に保存された意欲型保護枠（%）を取得する。

    行が存在しない、または値がNULLの場合はDEFAULT_PROTECTION_PERCENTを返す
    （初回利用時や旧データとの互換のため、例外は送出しない）。

    Parameters
    ----------
    user_id : str

    Returns
    -------
    float
    """
    client = get_supabase_client()
    response = (
        client.table("user_profiles")
        .select("last_desire_protection_percent")
        .eq("user_id", user_id)
        .limit(1)
        .execute()
    )

    if not response.data:
        return DEFAULT_PROTECTION_PERCENT

    value = response.data[0].get("last_desire_protection_percent")
    return value if value is not None else DEFAULT_PROTECTION_PERCENT


def save_last_protection_percent(user_id: str, percent: float) -> dict:
    """
    今回入力された意欲型保護枠（%）を、次回のワンタップ再利用用に保存する。

    行が存在しなければ作成し（upsert）、存在すれば更新する。

    Parameters
    ----------
    user_id : str
    percent : float
        今回ユーザーが入力した保護枠（%）。0〜100を想定するが、
        呼び出し側での入力検証はこの関数の責務外とする。

    Returns
    -------
    dict
        保存後のレコード。
    """
    now = datetime.now(timezone.utc).isoformat()

    client = get_supabase_client()
    response = (
        client.table("user_profiles")
        .upsert(
            {
                "user_id": user_id,
                "last_desire_protection_percent": percent,
                "updated_at": now,
            },
            on_conflict="user_id",
        )
        .execute()
    )
    return response.data[0] if response.data else {}


def get_surplus_mode(user_id: str) -> str | None:
    """
    保存済みのsurplus_mode設定（余った時間の使い道）を取得する。

    protection_percentと異なり、未設定時にデフォルト値へフォールバックしない。
    Noneを返すことで「まだ一度も設定されていない（初回質問が必要）」ことを
    呼び出し側が判断できるようにする（2026-07-05決定）。

    Returns
    -------
    str or None
        "deadline" / "desire" / "auto" のいずれか、または未設定ならNone。
    """
    client = get_supabase_client()
    response = (
        client.table("user_profiles")
        .select("surplus_mode")
        .eq("user_id", user_id)
        .limit(1)
        .execute()
    )
    if not response.data:
        return None
    return response.data[0].get("surplus_mode")


def save_surplus_mode(user_id: str, mode: str) -> dict:
    """
    surplus_mode設定を保存する。

    保護枠%の「前回値ワンタップ再利用」とは異なり、一度設定すれば
    ユーザーが明示的に変更するまで再利用され続ける恒久設定として扱う
    （2026-07-05決定）。

    Parameters
    ----------
    user_id : str
    mode : str
        "deadline" / "desire" / "auto" のいずれか。値の妥当性検証は
        呼び出し側（app.agents.scheduler.VALID_SURPLUS_MODES）の責務とする。

    Returns
    -------
    dict
        保存後のレコード。
    """
    now = datetime.now(timezone.utc).isoformat()

    client = get_supabase_client()
    response = (
        client.table("user_profiles")
        .upsert(
            {
                "user_id": user_id,
                "surplus_mode": mode,
                "updated_at": now,
            },
            on_conflict="user_id",
        )
        .execute()
    )
    return response.data[0] if response.data else {}


class InvalidNotificationTimeError(Exception):
    """notification_time が "HH:MM" 形式（0-23時, 0-59分）でない場合に送出する例外"""
    pass


def _normalize_notification_time(value: str) -> str:
    """
    "HH:MM"形式の文字列を検証し、"HH:00"に丸めて返す。

    2026-07-06決定: n8n連動は1時間おきのポーリング（現在時刻の「時」と
    notification_timeの「時」が一致するかどうか）で行うため、分単位の精度は
    そもそも判定に使われない。分を切り捨てて保存することで、設定値と実際の
    判定粒度の食い違い（例: 18:30に設定したのに18:00に通知される）を防ぎ、
    表示上も実態と一致させる。

    Parameters
    ----------
    value : str
        "HH:MM"形式の文字列（例: "18:00", "20:30"）。

    Returns
    -------
    str
        "HH:00"形式に正規化した文字列。

    Raises
    ------
    InvalidNotificationTimeError
        "HH:MM"形式でない、または時が0-23、分が0-59の範囲外の場合。
    """
    try:
        hour_str, minute_str = value.split(":")
        hour, minute = int(hour_str), int(minute_str)
    except (ValueError, AttributeError):
        raise InvalidNotificationTimeError(
            f"notification_time={value!r} は「HH:MM」形式で指定してください（例: 18:00）。"
        )
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise InvalidNotificationTimeError(
            f"notification_time={value!r} の時刻が範囲外です（時: 0-23, 分: 0-59）。"
        )
    return f"{hour:02d}:00"


def get_notification_time(user_id: str) -> str | None:
    """
    保存済みのnotification_time設定（毎日の通知時刻）を取得する。

    surplus_modeと同じ「一度設定したら明示的に変更するまで再利用される恒久設定」
    のため、未設定時にデフォルト値へフォールバックしない。Noneを返すことで
    「まだ設定されていない（app.agents.maintenance側のデフォルト時刻を使う）」
    ことを呼び出し側が判断できるようにする（2026-07-06決定）。

    Returns
    -------
    str or None
        "HH:00"形式の文字列、または未設定ならNone。
    """
    client = get_supabase_client()
    response = (
        client.table("user_profiles")
        .select("notification_time")
        .eq("user_id", user_id)
        .limit(1)
        .execute()
    )
    if not response.data:
        return None

    value = response.data[0].get("notification_time")
    if value is None:
        return None
    # SupabaseはTIME型を"HH:MM:SS"で返すため、"HH:MM"部分だけを使う
    return value[:5]


def save_notification_time(user_id: str, value: str) -> dict:
    """
    notification_time設定（毎日の通知時刻）を保存する。

    surplus_modeと同じく、ユーザーが明示的に変更するまで再利用され続ける
    恒久設定として扱う（2026-07-06決定）。

    Parameters
    ----------
    user_id : str
    value : str
        "HH:MM"形式の文字列。_normalize_notification_time()で"HH:00"に丸めてから保存する。

    Returns
    -------
    dict
        保存後のレコード。

    Raises
    ------
    InvalidNotificationTimeError
        value が "HH:MM"形式でない場合。
    """
    normalized = _normalize_notification_time(value)
    now = datetime.now(timezone.utc).isoformat()

    client = get_supabase_client()
    response = (
        client.table("user_profiles")
        .upsert(
            {
                "user_id": user_id,
                "notification_time": normalized,
                "updated_at": now,
            },
            on_conflict="user_id",
        )
        .execute()
    )
    return response.data[0] if response.data else {}


if __name__ == "__main__":
    # 簡易動作確認: ログインユーザーに対して保存→取得の往復を確認する
    # 2026-07-07変更: Supabase Auth導入に伴い、ログインユーザーのuser_idを使う
    from app.db.client import get_current_user_id

    test_user_id = get_current_user_id()
    print("保存前:", get_last_protection_percent(test_user_id))
    save_last_protection_percent(test_user_id, 25.0)
    print("保存後:", get_last_protection_percent(test_user_id))
