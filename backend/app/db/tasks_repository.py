"""
app/db/tasks_repository.py — tasks テーブルへの保存処理

仕分けAI（classifier.py）の出力を受け取り、tasks テーブルに保存する。

scope:
- type="task" のみ保存対応（memo / idea は今回対象外）
- priority_score はDBに保存しない（2026-07-04決定）。importance_level/due_date/
  estimated_minutes/desire_levelと当日の日付から毎回導出できる値であり、
  today_neededと同じ「導出値」として扱う。永続化するとuser編集後の再計算漏れ等で
  実データと乖離するリスクがあるため、必要な箇所（scheduler.py）でその都度
  app.utils.priority.calculate_priority_score()を呼んで計算する方針に統一した
  （docs/decisions.md参照。DBスキーマ側もpriority_scoreカラムを削除する想定）。
- user_id はSupabase Authのログインユーザーから取得する（2026-07-07変更。
  旧: .env の固定UUID運用）
- 全クエリに .eq("user_id", get_current_user_id()) を明示する（2026-07-08追加、
  コードレビューS-1対応）。RLSだけに頼らず、アプリ層でも自ユーザーへ絞り込む
  多層防御。get_current_user_id()はCLIならログインユーザー、FastAPI経由なら
  リクエストのユーザーを返すため、呼び出し側のコード変更は不要（app.db.client参照）
- save_unclassified_task()のみuser_idを引数化した（2026-07-07変更。FastAPI化に
  伴う変更。旧実装はモジュール読み込み時に TEST_USER_ID = get_current_user_id()
  を評価しており、これだとFastAPIサーバー起動時（モジュールimport時）に
  固定の1ユーザーへ即ログインしてしまい、リクエストごとに別ユーザーを
  扱うAPIサーバーの前提と矛盾する。user_id省略時はCLI実行時と同じく
  get_current_user_id()をその場で呼ぶため、既存CLIの使い方は変わらない。
  decisions.md 2026-07-07「フロントエンド技術スタックはReact Native（Expo）に
  決定」の追記（認証方式）参照）
"""

from datetime import date, datetime, timezone
from typing import Optional

from app.db.client import get_current_user_id, get_supabase_client


class UnsupportedTaskTypeError(Exception):
    """（廃止・未使用）2026-07-06にmemo/ideaも保存対象にしたため送出されなくなった。

    後方互換（過去の検証スクリプト等からの参照）のためクラス定義のみ残している。
    """
    pass


class InvalidStatusError(Exception):
    """status に許可されていない値が渡された場合に送出する例外"""
    pass


class TaskNotFoundError(Exception):
    """指定された task_id が tasks テーブルに存在しない場合に送出する例外"""
    pass


# database.md 記載の status カラムの許容値
VALID_STATUSES = {"todo", "in_progress", "done", "blocked"}


def __getattr__(name: str):
    """
    後方互換用: `from app.db.tasks_repository import TEST_USER_ID` という
    書き方をしている既存の検証スクリプト（app/dev/verify_*.py等、複数）が
    まだ多いため、TEST_USER_ID属性へのアクセスだけ遅延評価で提供する
    （PEP 562のモジュールレベル__getattr__）。

    モジュール読み込み時（import時）には評価せず、実際に
    `tasks_repository.TEST_USER_ID`にアクセスした瞬間にget_current_user_id()を
    呼ぶ。これにより、FastAPI側が他の関数だけをimportする場合は影響を受けず
    （固定ユーザーへの即ログインが起きない）、CLIスクリプト側は従来通り
    動作する。
    """
    if name == "TEST_USER_ID":
        return get_current_user_id()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def save_unclassified_task(title: str, user_id: Optional[str] = None) -> dict:
    """
    ユーザー入力をそのまま未分類タスクとして保存する。

    仕分けAIは呼ばない。title以外のtask固有カラムはすべてNULLのまま、
    classification_statusは'pending'で保存する（database.md参照）。

    Parameters
    ----------
    title : str
        ユーザーが入力した自由文。
    user_id : str, optional
        保存先のuser_id。省略時はget_current_user_id()をその場で呼ぶ
        （CLI実行時はCLIログインユーザー、FastAPI経由の場合はリクエストの
        ユーザーが自動的に解決される。app.db.client参照）。

    Returns
    -------
    dict
        保存されたレコード。
    """
    resolved_user_id = user_id or get_current_user_id()
    if not resolved_user_id:
        raise ValueError("user_idを解決できませんでした。")

    now = datetime.now(timezone.utc).isoformat()

    row = {
        "user_id": resolved_user_id,
        "title": title,
        "type": None,
        "task_type": None,
        "category": None,
        "due_date": None,
        "estimated_minutes": None,
        "desire_level": None,
        "energy_level": None,
        "confidence": None,
        "importance_level": None,
        "status": "todo",
        "schedule_mode": "normal",
        "classification_status": "pending",
        "created_at": now,
        "updated_at": now,
        "last_touched_at": now,
    }

    client = get_supabase_client()
    response = client.table("tasks").insert(row).execute()
    return response.data[0] if response.data else {}

def update_task_classification(task_id: str, classified: dict) -> dict:
    """
    分類AIの出力でタスクを更新し、classification_statusを'classified'にする。

    2026-07-06変更: type=memo/ideaも保存対象にした（従来はUnsupportedTaskTypeError
    で失敗扱い）。メモ・アイデアは保存して一覧で見られるようにするが、
    スケジュール生成には寄与しない（scheduler側の取得条件がtype='task'のため
    自然に除外される）。memo/ideaの場合、task固有カラム（task_type/due_date/
    desire_level/energy_level/importance_level）はプロンプトの出力ルールに従い
    nullになる想定だが、AIが誤って値を返しても保存段階で明示的にnullへ落とす。

    2026-07-06変更: desire_driven（意欲型）でもdue_dateを受け付ける
    （ソフト締切／目標日。database.md参照）。task_kind='deadline_driven'の
    場合のみdue_date必須というバリデーションは維持しつつ、desire_driven +
    due_dateありは正常系として素通しする（下記のdue_dateの代入自体は
    task_kindによる分岐をしていないため、コード変更なしで両立している）。

    Parameters
    ----------
    task_id : str
        対象タスクのid。
    classified : dict
        classifier.pyの出力(dict)。database.mdのマッピングに準拠。

    Returns
    -------
    dict
        更新後のレコード。

    Raises
    ------
    ValueError
        type='task'かつtask_kind='deadline_driven'なのにdue_dateがない場合
        （入力不足。organize.pyの補完対話で解決する）。
    TaskNotFoundError
        task_idが存在しない場合。
    """
    is_task = classified.get("type") == "task"

    if (
        is_task
        and classified.get("task_kind") == "deadline_driven"
        and not classified.get("due_date")
    ):
        raise ValueError(
            f"task_id='{classified.get('task_id')}': "
            "task_kind='deadline_driven'なのにdue_dateが未設定です（入力不足）。"
        )

    now = datetime.now(timezone.utc).isoformat()

    update_data = {
        "type": classified.get("type"),
        "task_type": classified.get("task_kind") if is_task else None,
        "category": classified.get("category"),
        "due_date": classified.get("due_date") if is_task else None,
        "estimated_minutes": classified.get("estimated_minutes") if is_task else None,
        "desire_level": classified.get("desire_level") if is_task else None,
        "energy_level": classified.get("energy_level") if is_task else None,
        "confidence": classified.get("confidence"),
        "importance_level": classified.get("importance_level") if is_task else None,
        "classification_status": "classified",
        "updated_at": now,
    }

    client = get_supabase_client()
    response = (
        client.table("tasks").update(update_data).eq("id", task_id).eq("user_id", get_current_user_id()).execute()
    )

    if not response.data:
        raise TaskNotFoundError(f"task_id='{task_id}' は見つかりませんでした。")

    return response.data[0]


def update_task_estimate(task_id: str, estimated_minutes: int) -> dict:
    """
    見積もり確認（解釈カード）でユーザーが調整した見積もり時間のみを更新する。

    見積もり確認の目的は「桁違いの誤見積もりの捕捉」に限定されるため、
    他のカラム（task_type / due_date等）はこの関数では触らない
    （requirements.md「解釈カードと見積もり確認」参照）。

    なお、feedback_logs導入後の「元の見積もりは不変に保つ」ルール
    （docs/database.md）は「actual_minutes記録による破壊的減算をしない」という
    意味であり、分類直後にユーザー自身が見積もりを訂正するこの操作は
    「元の見積もりの確定」にあたるため矛盾しない。

    Parameters
    ----------
    task_id : str
        更新対象タスクの id（UUID）。
    estimated_minutes : int
        ユーザーが確認・修正した見積もり時間（分）。1以上の整数のみ許容する。

    Returns
    -------
    dict
        更新後のレコード。

    Raises
    ------
    ValueError
        estimated_minutes が正の整数でない場合。
    TaskNotFoundError
        指定した task_id のレコードが存在しない場合。
    """
    # boolはintのサブクラスのため明示的に弾く
    if isinstance(estimated_minutes, bool) or not isinstance(estimated_minutes, int):
        raise ValueError(f"estimated_minutes={estimated_minutes!r} は整数ではありません。")
    if estimated_minutes <= 0:
        raise ValueError(f"estimated_minutes={estimated_minutes} は1以上を指定してください。")

    now = datetime.now(timezone.utc).isoformat()

    client = get_supabase_client()
    response = (
        client.table("tasks")
        .update({"estimated_minutes": estimated_minutes, "updated_at": now})
        .eq("id", task_id).eq("user_id", get_current_user_id())
        .execute()
    )

    if not response.data:
        raise TaskNotFoundError(f"task_id='{task_id}' は見つかりませんでした。")

    return response.data[0]


def mark_classification_failed(task_id: str) -> dict:
    """
    分類APIエラー・JSON解析失敗時に classification_status を 'failed' にする。

    次回の一括分類処理で再試行対象となる（リトライ上限は未決定、requirements.md参照）。
    """
    now = datetime.now(timezone.utc).isoformat()

    client = get_supabase_client()
    response = (
        client.table("tasks")
        .update({"classification_status": "failed", "updated_at": now})
        .eq("id", task_id).eq("user_id", get_current_user_id())
        .execute()
    )

    if not response.data:
        raise TaskNotFoundError(f"task_id='{task_id}' は見つかりませんでした。")

    return response.data[0]

def mark_tasks_classifying(task_ids: list[str]) -> None:
    """
    一括分類処理の開始時に、対象タスクをまとめて classification_status='classifying' にする。

    Parameters
    ----------
    task_ids : list[str]
        分類対象タスクのidリスト。
    """
    if not task_ids:
        return

    now = datetime.now(timezone.utc).isoformat()

    client = get_supabase_client()
    client.table("tasks").update(
        {"classification_status": "classifying", "updated_at": now}
    ).in_("id", task_ids).eq("user_id", get_current_user_id()).execute()

def update_task_status(task_id: str, status: str) -> dict:
    """
    完了報告等でタスクのステータスを更新する。

    updated_at / last_touched_at も同時に現在時刻へ更新する。

    Parameters
    ----------
    task_id : str
        更新対象タスクの id（UUID）。
    status : str
        新しいステータス。"todo" / "in_progress" / "done" / "blocked" のいずれか。

    Returns
    -------
    dict
        更新後のレコード。

    Raises
    ------
    InvalidStatusError
        status が許容値（VALID_STATUSES）以外の場合。
    TaskNotFoundError
        指定した task_id のレコードが存在しない場合。
    """
    if status not in VALID_STATUSES:
        raise InvalidStatusError(
            f"status='{status}' は不正な値です。"
            f"許容値: {sorted(VALID_STATUSES)}"
        )

    now = datetime.now(timezone.utc).isoformat()

    client = get_supabase_client()
    response = (
        client.table("tasks")
        .update({
            "status": status,
            "updated_at": now,
            "last_touched_at": now,
        })
        .eq("id", task_id).eq("user_id", get_current_user_id())
        .execute()
    )

    if not response.data:
        raise TaskNotFoundError(f"task_id='{task_id}' は見つかりませんでした。")

    return response.data[0]

def delete_task(task_id: str) -> dict:
    """
    タスクを1件削除する。

    用途は「まとめて整理」の補完対話（organize.py）で、memo/idea判定された入力を
    ユーザーが「タスクとして残さない」と選んだ場合の削除（2026-07-06追加）。
    feedback_logsのFK（ON DELETE CASCADE）により、記録があれば一緒に消える。

    Parameters
    ----------
    task_id : str
        削除対象タスクの id（UUID）。

    Returns
    -------
    dict
        削除されたレコード。

    Raises
    ------
    TaskNotFoundError
        指定した task_id のレコードが存在しない場合。
    """
    client = get_supabase_client()
    response = client.table("tasks").delete().eq("id", task_id).eq("user_id", get_current_user_id()).execute()

    if not response.data:
        raise TaskNotFoundError(f"task_id='{task_id}' は見つかりませんでした。")

    return response.data[0]


def extend_task_due_date(task_id: str, new_due_date: str) -> dict:
    """
    意欲型タスクの目標日（ソフト締切）到達時、「①目標日を延長する」を選んだ場合に
    due_dateを新しい日付へ更新する（requirements.md「意欲型タスクのソフト締切」参照）。

    締切型（deadline_driven）のdue_date変更にもそのまま使えるが、現時点の
    呼び出し元はapp/agents/soft_deadline.py（意欲型の4択）のみを想定している。

    Parameters
    ----------
    task_id : str
        対象タスクのid（UUID）。
    new_due_date : str
        新しい目標日（YYYY-MM-DD形式）。

    Returns
    -------
    dict
        更新後のレコード。

    Raises
    ------
    ValueError
        new_due_dateがYYYY-MM-DD形式として解釈できない場合。
    TaskNotFoundError
        指定したtask_idのレコードが存在しない場合。
    """
    try:
        date.fromisoformat(new_due_date)
    except ValueError as e:
        raise ValueError(f"new_due_date={new_due_date!r} はYYYY-MM-DD形式ではありません。") from e

    now = datetime.now(timezone.utc).isoformat()

    client = get_supabase_client()
    response = (
        client.table("tasks")
        .update({"due_date": new_due_date, "updated_at": now})
        .eq("id", task_id).eq("user_id", get_current_user_id())
        .execute()
    )

    if not response.data:
        raise TaskNotFoundError(f"task_id='{task_id}' は見つかりませんでした。")

    return response.data[0]


def clear_task_due_date(task_id: str) -> dict:
    """
    意欲型タスクの目標日（ソフト締切）到達時、「②期限なしで続ける」を選んだ場合に
    due_dateをNULLへ戻す（requirements.md「意欲型タスクのソフト締切」参照）。
    """
    now = datetime.now(timezone.utc).isoformat()

    client = get_supabase_client()
    response = (
        client.table("tasks")
        .update({"due_date": None, "updated_at": now})
        .eq("id", task_id).eq("user_id", get_current_user_id())
        .execute()
    )

    if not response.data:
        raise TaskNotFoundError(f"task_id='{task_id}' は見つかりませんでした。")

    return response.data[0]


def archive_task(task_id: str) -> dict:
    """
    意欲型タスクの目標日（ソフト締切）到達時、「③手放す（アーカイブ）」を選んだ場合に
    is_archivedをTrueにする（requirements.md「意欲型タスクのソフト締切」参照）。

    delete_task()と違い、レコード自体は残す（あとから復元できるようにするため。
    unarchive_task()参照）。アーカイブ済みタスクはスケジューラ・一覧表示の
    アクティブ対象から除外する（scheduler.py._fetch_active_tasks()参照）。

    注意
    ----
    tasksテーブルにis_archived列が未作成の場合、このUPDATEはエラーになる。
    事前にdocs/database.mdのALTER TABLE文をSupabase側で実行しておくこと。
    """
    now = datetime.now(timezone.utc).isoformat()

    client = get_supabase_client()
    response = (
        client.table("tasks")
        .update({"is_archived": True, "updated_at": now})
        .eq("id", task_id).eq("user_id", get_current_user_id())
        .execute()
    )

    if not response.data:
        raise TaskNotFoundError(f"task_id='{task_id}' は見つかりませんでした。")

    return response.data[0]


def unarchive_task(task_id: str) -> dict:
    """
    アーカイブしたタスクを復元する（「一度手放しても、あとからいつでも復元できます」
    という案内文と対応させるため。2026-07-06追加時点ではCLIからの呼び出し元は
    なく、将来の編集機能・一覧CLIからの復元操作向けに用意する）。
    """
    now = datetime.now(timezone.utc).isoformat()

    client = get_supabase_client()
    response = (
        client.table("tasks")
        .update({"is_archived": False, "updated_at": now})
        .eq("id", task_id).eq("user_id", get_current_user_id())
        .execute()
    )

    if not response.data:
        raise TaskNotFoundError(f"task_id='{task_id}' は見つかりませんでした。")

    return response.data[0]


def convert_to_deadline_driven(task_id: str) -> dict:
    """
    意欲型タスクの目標日（ソフト締切）到達時、「④締切型に変換する」を選んだ場合に
    task_typeをdeadline_drivenへ変更する（requirements.md「意欲型タスクのソフト締切」
    参照）。「できれば今月中」が本物の締切に変わった場合の出口。

    due_date自体は変更しない（すでに設定されている目標日をそのままハード締切
    として扱う）。呼び出し前提として、対象タスクにdue_dateが設定済みであること
    （ソフト締切到達時のフローからのみ呼ばれるため、呼び出し元で保証する）。
    """
    now = datetime.now(timezone.utc).isoformat()

    client = get_supabase_client()
    response = (
        client.table("tasks")
        .update({"task_type": "deadline_driven", "updated_at": now})
        .eq("id", task_id).eq("user_id", get_current_user_id())
        .execute()
    )

    if not response.data:
        raise TaskNotFoundError(f"task_id='{task_id}' は見つかりませんでした。")

    return response.data[0]


def update_declared_daily_minutes(task_id: str, minutes: int) -> dict:
    """
    締切型タスクでestimated_minutes=NULL（見積もり不能）の場合の「ペース宣言方式」で、
    ユーザーが宣言した「1日何分ずつ進めるか」を更新する（requirements.md
    「estimated_minutes=NULL（見積もり不能タスク）の扱い」参照）。

    逆算（today_needed）が計算できない見積もり不能タスクについて、この宣言値を
    today_neededの代わりに使う（app/agents/scheduler.compute_today_needed()参照）。
    「今日の計画提案」のたびに前回値をEnterで再利用する運用のため、この関数は
    値が変わった時だけ呼ばれる想定（前回値のまま進める場合はDB更新自体をしない）。

    Parameters
    ----------
    task_id : str
        対象タスクのid（UUID）。
    minutes : int
        1日あたりの宣言ペース（分）。1以上の整数のみ許容する。

    Returns
    -------
    dict
        更新後のレコード。

    Raises
    ------
    ValueError
        minutes が正の整数でない場合。
    TaskNotFoundError
        指定した task_id のレコードが存在しない場合。

    注意
    ----
    tasksテーブルにdeclared_daily_minutes列が未作成の場合、このUPDATEはエラーになる。
    事前にdocs/database.mdのALTER TABLE文をSupabase側で実行しておくこと。
    """
    if isinstance(minutes, bool) or not isinstance(minutes, int):
        raise ValueError(f"minutes={minutes!r} は整数ではありません。")
    if minutes <= 0:
        raise ValueError(f"minutes={minutes} は1以上を指定してください。")

    now = datetime.now(timezone.utc).isoformat()

    client = get_supabase_client()
    response = (
        client.table("tasks")
        .update({"declared_daily_minutes": minutes, "updated_at": now})
        .eq("id", task_id).eq("user_id", get_current_user_id())
        .execute()
    )

    if not response.data:
        raise TaskNotFoundError(f"task_id='{task_id}' は見つかりませんでした。")

    return response.data[0]


def list_tasks(include_inactive: bool = False) -> list[dict]:
    """
    保存済みレコード（タスク・メモ・アイデア・未分類）を一覧取得する（2026-07-07追加）。

    FastAPI経由の一覧画面（S9）向けに、app/dev/list_tasks.pyのlist_records()から
    「表示（print）」の部分を除いた、データ取得のみのバージョン。グループ分け・
    整形はAPIレスポンスを受け取る側（今回はFastAPIのレスポンスモデルまたは
    React Native側）に委ねる。

    Parameters
    ----------
    include_inactive : bool, default False
        Trueの場合、完了(done)・保留(blocked)・アーカイブ済みも含めて返す。
        Falseの場合はアクティブなレコードのみ（list_records()の既定動作と同じ）。

    Returns
    -------
    list[dict]
        tasksテーブルの生レコード一覧（due_date昇順→created_at昇順）。
    """
    client = get_supabase_client()
    query = (
        client.table("tasks")
        .select("*")
        .eq("user_id", get_current_user_id())
        .order("due_date", desc=False)
        .order("created_at", desc=False)
    )
    if not include_inactive:
        query = query.not_.in_("status", ["done", "blocked"])
    response = query.execute()
    rows = response.data or []
    if not include_inactive:
        rows = [r for r in rows if not r.get("is_archived")]
    return rows


def get_task(task_id: str) -> dict:
    """
    タスク詳細（S10）向けに、id指定で1件取得する（2026-07-07追加）。

    Parameters
    ----------
    task_id : str
        取得対象の id（UUID）。

    Returns
    -------
    dict
        該当レコード。

    Raises
    ------
    TaskNotFoundError
        指定した task_id のレコードが存在しない場合。
    """
    client = get_supabase_client()
    response = client.table("tasks").select("*").eq("id", task_id).eq("user_id", get_current_user_id()).execute()
    if not response.data:
        raise TaskNotFoundError(f"task_id='{task_id}' は見つかりませんでした。")
    return response.data[0]


if __name__ == "__main__":
    # コマンドラインからタスクを追加する（未分類のまま保存。分類AIは呼ばないため
    # 追加自体にAPI課金は発生しない。分類は「まとめて整理」で行う）。
    # 2026-07-06変更: 固定のデモ4件を投入する動作をやめ、引数のタイトルを保存する
    # 方式にした（デモデータがDBに残って掃除が必要になる問題を避けるため）。
    #
    # 使い方: python -m app.db.tasks_repository "30分課題進める" "病院を予約する"
    import sys

    if len(sys.argv) < 2:
        print('使い方: python -m app.db.tasks_repository "タスク1" "タスク2" ...')
        print("（引数に渡した文がそのまま未分類タスクとして保存されます）")
        sys.exit(1)

    for title in sys.argv[1:]:
        saved = save_unclassified_task(title)
        print(f"追加しました: 「{saved.get('title')}」(id={saved.get('id')})")
    print("\n※ まだ未分類です。「python -m app.agents.organize」でまとめて整理できます。")