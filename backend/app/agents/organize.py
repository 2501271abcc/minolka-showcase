"""
app/agents/organize.py — 「まとめて整理」フロー（解釈カード＋見積もり確認）

requirements.md「解釈カードと見積もり確認」・decisions.md 2026-07-04設計レビュー準拠。

- 未分類タスクをまとめて分類した直後に、解釈カード
  （「こう理解しました: 締切型・7/10まで・約30分」）を定型文で提示する（LLM不使用）。
- 見積もり確認（時間のみ調整）の対象条件:
  `締切型 AND 見積もり確信度が低い AND (importance_level >= 7 OR 締切7日以内)`
  - 「締切型」は必須ゲート、「確信度低」が主条件、importance/締切近さは絞り込み
  - 確信度はルールベースの代理判定（app/utils/estimate_confidence.py）:
    入力文に時間表現があれば高確信、なければ低確信
- 1回の整理につき確認は最大MAX_ESTIMATE_CONFIRMATIONS件（締切が近い順）。
  残りはAI見積もりのまま走らせ、actual_minutes記録による自然補正に任せる。
  目的は「桁違いの誤見積もり（2時間vs20時間）を捕まえる」ことのみに限定する。
- 提示場所は専用の「整理」フローのみとする（2026-07-06決定）。今日の計画提案
  （run_interactive_schedule）では表示しない。計画開始時に未分類があれば
  「今すぐ整理/このまま続ける」を促すだけで、分類AIの自動実行はしない
  （同日決定。計画時のフローを軽く保ち、AI整理という一連の体験を完結させる）。

解釈カードの「ワンタップ修正」のうち、見積もり時間以外（締切型/意欲型の変更、
締切日の修正等）の編集機能は別途実装（requirements.md「確信度の扱い」参照）。
今回は見積もり時間の確認・修正のみをスコープとする。

実行方法（プロジェクトルートで）:
    python -m app.agents.organize
"""

from datetime import date

from app.agents.scheduler import _fetch_pending_tasks, classify_pending_tasks
from app.db.client import get_current_user_id, get_supabase_client
from app.db.tasks_repository import (
    update_task_classification,
    update_task_estimate,
)
from app.utils.estimate_confidence import is_estimate_low_confidence

# 見積もり確認の対象を絞り込む閾値（requirements.md「解釈カードと見積もり確認」の
# 確定仕様。運用しながら見直す場合はrequirements.md側も更新する）。
IMPORTANCE_CONFIRM_THRESHOLD = 7
DUE_SOON_CONFIRM_DAYS = 7

# 1回の「まとめて整理」あたりの見積もり確認の上限件数。
# 仕様は「最大2〜3件」（requirements.md）。確認は桁違いの誤見積もりの捕捉が目的で、
# 摩擦を抑えつつ確認機会を最大化するため上限側の3件を暫定採用する（2026-07-06）。
MAX_ESTIMATE_CONFIRMATIONS = 3

TASK_TYPE_LABELS = {
    "deadline_driven": "締切型",
    "desire_driven": "意欲型",
}


def _fetch_tasks_by_ids(task_ids: list[str]) -> list[dict]:
    """指定idのタスクを取得する（今回の整理で分類された行の再取得用）。"""
    if not task_ids:
        return []
    client = get_supabase_client()
    response = (
        client.table("tasks")
        .select("*")
        # 2026-07-08追加（S-1対応）: RLSに加えアプリ層でも自ユーザーに絞る多層防御
        .eq("user_id", get_current_user_id())
        .in_("id", task_ids)
        .execute()
    )
    return response.data or []


def format_interpretation_card(task: dict) -> str:
    """
    分類済みレコード1件の解釈カード（定型文）を組み立てる。LLMは使わない。

    例: 「レポート提出」→ 締切型・2026-07-10まで・約120分（カテゴリ: 学習）
        「読みたい本のリスト」→ メモ（カテゴリ: 雑務）

    memo/ideaは保存はするがスケジュールには寄与しない（2026-07-06決定）。
    カードでは種別とカテゴリだけを示す。
    """
    record_type = task.get("type")
    if record_type in ("memo", "idea"):
        label = "メモ" if record_type == "memo" else "アイデア"
        category = task.get("category") or "未設定"
        return f"「{task.get('title')}」→ {label}（カテゴリ: {category}）"

    label = TASK_TYPE_LABELS.get(task.get("task_type"), "分類不明")
    parts = [label]
    if task.get("due_date"):
        parts.append(f"{task['due_date']}まで")
    if task.get("estimated_minutes") is not None:
        parts.append(f"約{task['estimated_minutes']}分")
    else:
        parts.append("見積もりなし")
    if task.get("desire_level"):
        parts.append(f"やりたい度: {task['desire_level']}")
    category = task.get("category") or "未設定"
    return f"「{task.get('title')}」→ {'・'.join(parts)}（カテゴリ: {category}）"


def _is_due_within(task: dict, today: date, days: int) -> bool:
    """締切がtoday+days日以内（期限超過含む）かどうか。due_dateがなければFalse。"""
    due = task.get("due_date")
    if not due:
        return False
    if isinstance(due, str):
        due = date.fromisoformat(due)
    return (due - today).days <= days


def select_estimate_confirmation_targets(
    tasks: list[dict], today: date | None = None
) -> list[dict]:
    """
    見積もり確認の対象タスクを抽出する。

    条件: 締切型 AND 低確信 AND (importance_level >= 7 OR 締切7日以内)。
    締切が近い順に並べ、最大MAX_ESTIMATE_CONFIRMATIONS件に絞る。

    Parameters
    ----------
    tasks : list[dict]
        今回の整理で分類されたタスクのリスト。
    today : date, optional
        判定基準日。省略時は実行日。テスト用に固定日付を渡せる。

    Returns
    -------
    list[dict]
    """
    if today is None:
        today = date.today()

    candidates = [
        t
        for t in tasks
        if t.get("task_type") == "deadline_driven"
        and is_estimate_low_confidence(t)
        and (
            (t.get("importance_level") or 0) >= IMPORTANCE_CONFIRM_THRESHOLD
            or _is_due_within(t, today, DUE_SOON_CONFIRM_DAYS)
        )
    ]
    candidates.sort(key=lambda t: t.get("due_date") or "9999-12-31")
    return candidates[:MAX_ESTIMATE_CONFIRMATIONS]


def _confirm_estimate_interactive(task: dict) -> None:
    """
    1件の見積もり確認を対話的に行う。Enterでそのまま（DB更新なし）、
    分数を入力した場合のみestimated_minutesを更新する。
    """
    estimated = task.get("estimated_minutes")
    raw = input(
        f"  「{task.get('title')}」の見積もりは約{estimated}分としました。"
        "合っていますか？（Enterでそのまま、違う場合は分数を入力） "
    ).strip()
    if not raw:
        return
    try:
        minutes = int(raw)
        update_task_estimate(task["id"], minutes)
        print(f"  → 見積もりを{minutes}分に更新しました。")
    except ValueError:
        print("  → 分数として認識できなかったため、見積もりはそのままにしました。")


def _resolve_missing_due_date(failure: dict) -> bool:
    """
    「締切型なのに締切日不明」で保存できなかったタスクを、ユーザー補完で確定させる。

    締切日を入力すれば締切型として、Enterなら意欲型として保存する
    （2026-07-06決定: AIがわかるところまで埋め、足りない情報だけユーザーに
    補完してもらう。放置すると同じ失敗を毎回繰り返しAPIコストを消費し続けるため）。

    Returns
    -------
    bool
        保存できたらTrue（保留のままならFalse）。
    """
    raw = input(
        f"  「{failure['title']}」は締切がありそうですが、締切日がわかりませんでした。"
        "いつまでですか？（YYYY-MM-DD、締切がなければEnterで意欲型として保存） "
    ).strip()

    data = dict(failure["data"])
    if raw:
        try:
            data["due_date"] = date.fromisoformat(raw).isoformat()
        except ValueError:
            print("  → 日付として認識できなかったため、保留にしました（次回の整理でもう一度試します）。")
            return False
    else:
        data["task_kind"] = "desire_driven"
        data["due_date"] = None

    update_task_classification(failure["task_id"], data)
    label = "締切型" if raw else "意欲型"
    print(f"  → {label}として保存しました。")
    return True


def collect_organize_result() -> dict:
    """
    「まとめて整理」の分類フェーズをAPI向けに実行し、構造化データで返す
    （2026-07-07追加、Sprint 2: FastAPI化）。

    run_interactive_organize()のCLI版と違い、ユーザー入力を伴う処理
    （締切日不明の補完・見積もりの確認修正）はここでは行わない。
    それぞれ別リクエスト（resolve_missing_due_date() / PATCH /tasks/{id}/estimate）
    に委ねる、という設計にすることで、React Native側が
    「分類結果を画面に描画→ユーザーの入力を待つ→別リクエストで反映」
    という一般的なAPIのやり取りにできる（CLIのinput()待ちをHTTPに持ち込まない）。

    Returns
    -------
    dict
        {
            "pending_before": int,  # 整理前の未分類件数
            "classified_count": int,
            "failed_count": int,
            "missing_due_date_failures": [
                {"task_id": str, "title": str, "data": dict},  # dataはresolve_missing_due_date()にそのまま渡す
                ...
            ],
            "auto_retry_count": int,  # api_error/missing_outputで次回自動再試行になった件数
            "interpretation_cards": [
                {"task_id": str, "title": str, "text": str}, ...
            ],
            "estimate_confirmation_targets": [
                {"task_id": str, "title": str, "estimated_minutes": int}, ...
            ],
        }
    """
    pending_ids = [t["id"] for t in _fetch_pending_tasks()]
    if not pending_ids:
        return {
            "pending_before": 0,
            "classified_count": 0,
            "failed_count": 0,
            "missing_due_date_failures": [],
            "auto_retry_count": 0,
            "interpretation_cards": [],
            "estimate_confirmation_targets": [],
        }

    result = classify_pending_tasks()
    failures = result.get("failures", [])
    missing_due_date_failures = [
        {"task_id": f["task_id"], "title": f["title"], "data": f["data"]}
        for f in failures
        if f["reason"] == "missing_due_date"
    ]
    auto_retry_count = sum(
        1 for f in failures if f["reason"] in ("api_error", "missing_output")
    )

    # 今回の整理で実際に分類されたタスクだけを取り直す（run_interactive_organize()と同じ発想）。
    # 締切日不明で保留中のタスクはここには含まれない
    # （resolve_missing_due_date()を呼んだ後、フロント側が再取得する想定）。
    classified_now = [
        t
        for t in _fetch_tasks_by_ids(pending_ids)
        if t.get("classification_status") == "classified"
    ]
    interpretation_cards = [
        {"task_id": t["id"], "title": t.get("title"), "text": format_interpretation_card(t)}
        for t in classified_now
    ]
    targets = select_estimate_confirmation_targets(classified_now)
    estimate_confirmation_targets = [
        {
            "task_id": t["id"],
            "title": t.get("title"),
            "estimated_minutes": t.get("estimated_minutes"),
        }
        for t in targets
    ]

    return {
        "pending_before": len(pending_ids),
        "classified_count": result["classified_count"],
        "failed_count": result["failed_count"],
        "missing_due_date_failures": missing_due_date_failures,
        "auto_retry_count": auto_retry_count,
        "interpretation_cards": interpretation_cards,
        "estimate_confirmation_targets": estimate_confirmation_targets,
    }


def resolve_missing_due_date(task_id: str, data: dict, due_date: str | None) -> dict:
    """
    「締切型なのに締切日不明」で保存できなかったタスクを、API経由で補完する
    （_resolve_missing_due_date()のAPI版。2026-07-07追加、Sprint 2）。

    Parameters
    ----------
    task_id : str
        対象タスクのid。
    data : dict
        collect_organize_result()が返したmissing_due_date_failures[i]["data"]を
        そのまま渡す想定（分類AIの出力そのもの。呼び出し元がこの値を保持しておく
        必要がある。サーバー側では保持していないため）。
    due_date : str, optional
        YYYY-MM-DD形式。Noneまたは空文字なら意欲型として保存する
        （CLI版でEnterのみ入力した場合と同じ扱い）。

    Returns
    -------
    dict
        {"task_id": str, "task_type": "deadline_driven"|"desire_driven", "record": dict}

    Raises
    ------
    ValueError
        due_dateがYYYY-MM-DD形式として解釈できない場合。
    """
    merged = dict(data)
    if due_date:
        date.fromisoformat(due_date)  # 形式検証。不正ならValueErrorを呼び出し元に伝える
        merged["due_date"] = due_date
    else:
        merged["task_kind"] = "desire_driven"
        merged["due_date"] = None

    record = update_task_classification(task_id, merged)
    return {
        "task_id": task_id,
        "task_type": merged.get("task_kind"),
        "record": record,
    }


def run_interactive_organize() -> None:
    """
    「まとめて整理」を対話的に実行する。

    フロー:
    1. 未分類/分類失敗タスクのidを控えてから一括分類を実行する
    2. 情報不足で保存できなかったタスクをユーザー補完で解決する（2026-07-06追加。
       締切日不明→日付入力または意欲型へ。memo/ideaはそのまま保存されるため
       補完対象ではない）
    3. 今回分類されたレコード（補完で保存できた分・メモ/アイデアを含む）の
       解釈カードを一覧提示する
    4. 見積もり確認の対象（最大MAX_ESTIMATE_CONFIRMATIONS件、締切が近い順）について
       時間のみ確認・修正する
    """
    pending_ids = [t["id"] for t in _fetch_pending_tasks()]
    if not pending_ids:
        print("整理するタスクはありません（未分類のタスクが0件です）。")
        return

    print(f"未分類のタスクが{len(pending_ids)}件あります。まとめて整理します…")
    result = classify_pending_tasks()
    print(
        f"整理が完了しました（分類: {result['classified_count']}件 / "
        f"失敗: {result['failed_count']}件）。"
    )

    # 情報不足で保存できなかったタスクは、その場でユーザーに補完してもらう
    # （2026-07-06決定。放置すると毎回同じ失敗を繰り返すため）。
    failures = result.get("failures", [])
    interactive_failures = [f for f in failures if f["reason"] == "missing_due_date"]
    if interactive_failures:
        print()
        print("分類しきれなかったものがあります。少しだけ教えてください:")
        for f in interactive_failures:
            _resolve_missing_due_date(f)

    auto_retry_count = sum(
        1 for f in failures if f["reason"] in ("api_error", "missing_output")
    )
    if auto_retry_count > 0:
        print(f"（{auto_retry_count}件は分類処理でエラーになりました。次回の整理で自動的に再試行します）")

    # 今回の整理で実際に分類されたタスクだけを取り直して解釈カードを提示する
    classified_now = [
        t
        for t in _fetch_tasks_by_ids(pending_ids)
        if t.get("classification_status") == "classified"
    ]
    if not classified_now:
        return

    print()
    print("こう理解しました:")
    for t in classified_now:
        print(f"・{format_interpretation_card(t)}")

    targets = select_estimate_confirmation_targets(classified_now)
    if not targets:
        return

    print()
    print("見積もり時間だけ確認させてください（締切が近い・重要なタスクのみ）:")
    for t in targets:
        _confirm_estimate_interactive(t)


if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv()
    run_interactive_organize()
