"""
app/agents/scheduler.py — スケジューラ（ルールベース、日次提案にLLMは使わない）

ユーザーが計画を開始したタイミング（「今日の計画提案」）で、以下の流れで
当日のスケジュール案を生成する（2026-07-06改訂: スケジュール生成前の自動分類を廃止。
「毎朝の自動生成」ではなく、空き時間を入力したユーザー操作起点で動く）。
1. 未分類タスクがあれば「先にAI整理するか」を促す（分類AIの実行はユーザーが
   「まとめて整理」を選んだ場合のみ。app/agents/organize.py参照。
   整理しないまま進んだ場合、未分類タスクは当日の候補から除外される縮退動作）
2. ユーザーが入力した空き時間(free_minutes)に対し、締切型タスクのtoday_needed合計・
   危険度3段階などの判断材料を先出しする（compute_decision_material()）
3. 意欲型の保護枠（%）を先に確保する。保護枠に収まる意欲型タスクを1件選ぶ
4. 残り時間（free_minutes − 保護枠）へ、締切型タスクをpriority_score順に
   today_neededを満たせるだけ割り当てる（2026-07-03決定の逆算方式は維持）
5. 衝突時（保護枠＋締切型必要量 > 入力時間）は自動解決せず、選ばれなかった
   締切型タスクについて「今日削ると明日は+Y分/日になる」という因果情報を添える
6. 締切型必須分・意欲型保護枠を確保してもなお時間が余った場合、surplus_mode設定
   （締切型前倒し/意欲型追加/AIに任せる）に従って再配分する（2026-07-05追加）
7. 定型文で提示テキストを組み立てる（LLM不使用）

AI（Claude API）は相談・振り返り・計画立案など推論が必要な場面のみで使う方針のため、
このファイルでは classify_batch() 以外でAPIを呼ばない。「AIに任せる」（surplus_mode
=auto）も実体はrisk_levelに基づくルールベースの分岐であり、LLM呼び出しは発生しない。

配分順序の転換（2026-07-05決定、docs/decisions.md「意欲型タスクの『保護枠』導入と
当日配分フローの変更」参照）:
旧方式は「締切型を割り当てた余り時間に意欲型を1件提案」だったため、忙しい時期ほど
意欲型がゼロになり、差別化軸（やるべきこととやりたいことの両立）と矛盾していた。
新方式では意欲型の保護枠を先に確保し、締切型は残り時間の中でpriority_score順に
today_neededを満たせるだけ割り当てる（打ち切り方針自体は2026-07-03決定のまま維持）。

today_neededの合計が空き時間（保護枠控除後）を超える場合の配分方針（2026-07-03決定、
2026-07-05に「保護枠控除後の残り時間」に対して適用する形へ拡張）:
priority_score順に、today_neededを満たせるだけ割り当てていき、残り時間が
尽きた時点で打ち切る（全タスク比率での按分は不採用）。収まらなかった
締切型タスクは今日の提案からは外れるが、翌日以降はremaining_daysが
1日減った状態でtoday_neededが再計算されるため、締切が近いタスクほど
today_neededが増えていき、優先度も上がっていく。

分類バッチ1回あたりの上限件数（2026-07-04決定）:
広告チケット1枚あたりのAPIコストを広告収益内に収めるため、classify_batch()に
一度に渡すタスク数をMAX_CLASSIFY_BATCH_SIZE件までに制限する。超える分は
複数回に分けてAPIを呼び出す（1回のAPI呼び出しごとにclassifying→classified/failedの
更新を都度行うため、途中のチャンクが失敗しても後続チャンクの分類はブロックしない）。
実測（app/dev/estimate_classify_cost.py）と広告収益の暫定前提に基づく数値。
詳細はdocs/monetization.md「分類バッチ1回あたりの上限件数」参照。
"""

import math
from datetime import date, timedelta

from app.agents.classifier import classify_batch
from app.db.client import get_current_user_id, get_supabase_client
from app.db.estimate_revision_repository import get_latest_revised_totals
from app.db.feedback_repository import get_actual_minutes_totals
from app.db.tasks_repository import (
    mark_classification_failed,
    mark_tasks_classifying,
    update_task_classification,
)
from app.utils.priority import calculate_priority_score

# 2026-07-04決定（docs/monetization.md参照）。広告チケット1枚あたりの
# APIコストを広告収益内に収めるための暫定上限。広告SDK導入後、実際の
# eCPMが判明次第見直す。
MAX_CLASSIFY_BATCH_SIZE = 10

# 危険度3段階の判定閾値（2026-07-05時点の暫定値。requirements.md未決定事項
# 「危険度3段階の判定閾値の具体値」参照。運用しながら見直す想定）。
# 締切型タスクのtoday_needed合計 と 入力時間(free_minutes) の比率で判定する。
RISK_LEVEL_SAFE_RATIO = 0.7
RISK_LEVEL_BUSY_RATIO = 1.0

RISK_LEVEL_SAFE = "余裕あり"
RISK_LEVEL_BUSY = "やや忙しい"
RISK_LEVEL_DANGER = "このままだと締切に間に合わない可能性"

# 判断材料表示で「締切が近い」とみなす残り日数（2026-07-05時点の暫定値）。
# maintenance.pyのDUE_SOON_THRESHOLD_DAYS（通知要否判定用、1日）とは目的が異なるため
# 独立した定数として持つ。
NEAR_DEADLINE_THRESHOLD_DAYS = 3

# 意欲型保護枠(%)が未指定の場合のデフォルト値（app/db/user_profile_repository.py
# のDEFAULT_PROTECTION_PERCENTと合わせる）。
DEFAULT_DESIRE_PROTECTION_PERCENT = 20.0

# コンディション入力（調子、2026-07-05追加）。現時点ではenergy_levelとの
# 突き合わせロジックは未実装（requirements.md「energy_levelの判定基準」が
# 未決定のため）。入力を受け取り記録するところまでを今回のスコープとする。
VALID_CONDITIONS = {"良い", "普通", "低め"}
DEFAULT_CONDITION = "普通"

# 余った時間の使い道設定（2026-07-05追加、動作確認時のフィードバックを反映）。
# 締切型を必須分・意欲型を保護枠分それぞれ確保してもなお時間が余る場合の
# 再配分方針。保護枠%と違い、ユーザーが明示的に変更するまで再利用され続ける
# 恒久設定として扱う（app/db/user_profile_repository.pyのget/save_surplus_mode参照）。
SURPLUS_MODE_DEADLINE = "deadline"  # 締切型タスクの前倒し
SURPLUS_MODE_DESIRE = "desire"  # 意欲型タスクをさらに進める
SURPLUS_MODE_AUTO = "auto"  # 危険度に応じてルールベースで自動判定（AI＝ルール計算、LLM不使用）
VALID_SURPLUS_MODES = {SURPLUS_MODE_DEADLINE, SURPLUS_MODE_DESIRE, SURPLUS_MODE_AUTO}
DEFAULT_SURPLUS_MODE = SURPLUS_MODE_AUTO

SURPLUS_MODE_LABELS = {
    SURPLUS_MODE_DEADLINE: "締切型を前倒しする",
    SURPLUS_MODE_DESIRE: "意欲型を進める",
    SURPLUS_MODE_AUTO: "AIに任せる（おすすめ）",
}


def _chunked(items: list, size: int) -> list[list]:
    """リストをsize件ずつのチャンクに分割する。"""
    return [items[i : i + size] for i in range(0, len(items), size)]


def _fetch_pending_tasks() -> list[dict]:
    """
    classification_status が pending/failed、かつ実際に type が未設定のタスクを取得する。

    classification_statusの値だけに頼ると、ALTER TABLEのDEFAULT値などで
    既存の分類済みデータが誤ってpending扱いになった場合に、誤って再分類・
    上書きしてしまう危険がある（2026-07-03に実際に発生）。
    type IS NULLを二重条件にすることで、実際に未分類のデータのみを対象にする。
    """
    client = get_supabase_client()
    response = (
        client.table("tasks")
        .select("id, title")
        # 2026-07-08追加（S-1対応）: RLSに加えアプリ層でも自ユーザーに絞る多層防御
        .eq("user_id", get_current_user_id())
        .in_("classification_status", ["pending", "failed"])
        .is_("type", "null")
        .execute()
    )
    return response.data or []


def classify_pending_tasks() -> dict:
    """
    未分類/分類失敗タスクをまとめて分類する。

    2026-07-06決定: 分類AIの実行はユーザーの「まとめて整理」操作
    （app/agents/organize.py）のみとし、スケジュール生成前の自動分類は廃止した
    （広告チケット方式と整合させ、ユーザーが整理したいタイミングで広告を見る
    体験にするため。少件数で勝手にチケットを消費する不満も避けられる）。
    API呼び出し自体が失敗した場合も例外を投げず、対象タスクをすべてfailedにして
    呼び出し元の処理をブロックしない。

    2026-07-04変更: MAX_CLASSIFY_BATCH_SIZE件を超える場合は複数回のAPI呼び出しに
    分割する（広告チケット1枚あたりのAPIコストに上限を設けるため）。
    あるチャンクのAPI呼び出しが失敗しても、そのチャンクの対象タスクをfailedに
    するだけで、後続チャンクの分類は継続する（縮退動作）。

    Returns
    -------
    dict
        {
            "classified_count": int,
            "failed_count": int,
            "failures": [  # 2026-07-06追加。呼び出し側（organize.py）がユーザー補完に使う
                {
                    "task_id": 対象タスクのid,
                    "title": タスクのタイトル,
                    "reason": "missing_due_date"（締切型なのに締切日なし）
                              / "api_error"（API呼び出し自体の失敗。次回自動再試行）
                              / "missing_output"（AIの出力に含まれなかった。次回自動再試行）,
                    "data": 分類AIの出力dict（api_error/missing_outputの場合はNone）,
                },
                ...
            ],
        }
    """
    pending_tasks = _fetch_pending_tasks()
    if not pending_tasks:
        return {"classified_count": 0, "failed_count": 0, "failures": []}

    title_by_id = {t["id"]: t["title"] for t in pending_tasks}
    classified_count = 0
    failed_count = 0
    failures: list[dict] = []

    for chunk in _chunked(pending_tasks, MAX_CLASSIFY_BATCH_SIZE):
        task_ids = [t["id"] for t in chunk]
        mark_tasks_classifying(task_ids)

        try:
            result = classify_batch(chunk)
        except RuntimeError:
            # API呼び出し自体が失敗 → このチャンクだけfailedにして次のチャンクへ進む
            for task_id in task_ids:
                mark_classification_failed(task_id)
                failures.append(
                    {
                        "task_id": task_id,
                        "title": title_by_id.get(task_id, ""),
                        "reason": "api_error",
                        "data": None,
                    }
                )
            failed_count += len(task_ids)
            continue

        chunk_classified = 0
        for item in result["classified"]:
            task_id = item.get("task_id")
            try:
                update_task_classification(task_id, item)
                chunk_classified += 1
            except ValueError:
                # 締切型なのにdue_date未設定（入力不足）。締切日だけユーザーに
                # 補完してもらえば保存できるので、分類データを保持して返す
                mark_classification_failed(task_id)
                failures.append(
                    {
                        "task_id": task_id,
                        "title": title_by_id.get(task_id, ""),
                        "reason": "missing_due_date",
                        "data": item,
                    }
                )
            except Exception:
                # 想定外の失敗は従来通りfailedにして次回再試行に回す
                mark_classification_failed(task_id)
                failures.append(
                    {
                        "task_id": task_id,
                        "title": title_by_id.get(task_id, ""),
                        "reason": "missing_output",
                        "data": None,
                    }
                )

        for task_id in result["missing_task_ids"]:
            mark_classification_failed(task_id)
            failures.append(
                {
                    "task_id": task_id,
                    "title": title_by_id.get(task_id, ""),
                    "reason": "missing_output",
                    "data": None,
                }
            )

        classified_count += chunk_classified
        failed_count += len(chunk) - chunk_classified

    return {
        "classified_count": classified_count,
        "failed_count": failed_count,
        "failures": failures,
    }


def _fetch_active_tasks() -> list[dict]:
    """
    type='task' かつ status が todo/in_progress の分類済みタスクを全件取得する。

    アーカイブ済み（is_archived=True）のタスクは除外する（2026-07-06追加。
    意欲型ソフト締切4択の「③手放す」で使う）。DB側の.eq()フィルタではなく
    取得後にPython側で除外するのは、tasksテーブルにis_archived列がまだ
    追加されていない環境でも動くようにするため（列が存在しなければ
    row.get("is_archived")はNoneになり、「アーカイブされていない」扱いに
    フォールバックする。docs/database.mdのALTER TABLE文を参照）。
    """
    client = get_supabase_client()
    response = (
        client.table("tasks")
        .select("*")
        # 2026-07-08追加（S-1対応）: RLSに加えアプリ層でも自ユーザーに絞る多層防御
        .eq("user_id", get_current_user_id())
        .eq("type", "task")
        .in_("status", ["todo", "in_progress"])
        .execute()
    )
    return [t for t in (response.data or []) if not t.get("is_archived")]


def attach_remaining_minutes(tasks: list[dict]) -> None:
    """
    各タスクに残作業（分）を `_remaining_estimated` として付与する（in-place）。

    残作業 = 実効見積もり − SUM(feedback_logs.actual_minutes)。
    実効見積もりは、estimate_revisions（再見積もりログ、2026-07-06追加）に
    最新の行があればその値を使い、なければ従来通りtasks.estimated_minutesを使う
    （見積もり不能タスクの「実効見積もりなし」も同様にNoneのまま維持する）。
    消化合計が実効見積もりを超えた場合は0にクランプする（超過分は過小見積もりの
    シグナルとしてfeedback_logsに残る。2026-07-04決定、docs/decisions.md参照）。

    再見積もり（「残作業0だがまだ終わっていない」場合の「あと何分」）を
    estimated_minutes自体の上書きではなく別テーブルへの追記で扱うのは、
    元の見積もりをPhase 4の見積もり精度検証のためにいつまでも不変に保つため
    （docs/decisions.md 2026-07-06参照）。

    priority_score / today_neededと同じ「導出値」の扱いであり、DBへの書き戻しは
    しない。feedback_logs・estimate_revisionsへの問い合わせはそれぞれ全タスク
    まとめて1回で済ませる。
    """
    task_ids = [t["id"] for t in tasks if t.get("id")]
    totals = get_actual_minutes_totals(task_ids)
    revised_totals = get_latest_revised_totals(task_ids)
    for t in tasks:
        estimated = t.get("estimated_minutes")
        effective = revised_totals.get(t.get("id"), estimated)
        if effective is None:
            t["_remaining_estimated"] = None
        else:
            t["_remaining_estimated"] = max(effective - totals.get(t.get("id"), 0), 0)


def _effective_estimated_minutes(task: dict) -> int:
    """
    時間配分計算に使う「実効見積もり（分）」を返す。

    attach_remaining_minutes()で残作業が付与されていればそれを使い、
    付与されていなければ従来通りestimated_minutesをそのまま使う
    （maintenance.py等、残作業を付与しない呼び出し元との後方互換のため）。
    """
    remaining = task.get("_remaining_estimated")
    if remaining is not None:
        return remaining
    return task.get("estimated_minutes") or 0


def estimate_recommended_time(task: dict) -> int:
    """
    意欲型タスクに今日どれだけの時間を割り当てるべきかを算出する。

    締切型タスクの時間配分は逆算方式（compute_today_needed）に切り替えたが、
    意欲型タスクには締切がなくtoday_neededの概念が適用できないため、
    Phase 3時点では実効見積もり（残作業が付与されていれば残作業、なければ
    estimated_minutes）をそのまま返す簡易方式（パターンA）を維持する。
    """
    return _effective_estimated_minutes(task)


def _parse_due_date(value) -> date | None:
    if value is None:
        return None
    if isinstance(value, date):
        return value
    return date.fromisoformat(value)


def is_paced_task(task: dict) -> bool:
    """
    「ペース宣言方式」の対象タスク（締切型かつestimated_minutes=NULL＝見積もり不能）
    かどうかを判定する（2026-07-06追加。requirements.md「estimated_minutes=NULL
    （見積もり不能タスク）の扱い」参照）。

    このようなタスクは逆算（today_needed）が計算できないため、ユーザーが宣言した
    「1日何分ずつ進めるか」（tasks.declared_daily_minutes）をtoday_neededの
    代わりに使う。
    """
    return task.get("task_type") == "deadline_driven" and task.get("estimated_minutes") is None


def compute_today_needed(task: dict, today: date | None = None) -> int:
    """
    締切型タスクについて、締切に間に合うために今日必要な最低限の作業量（分）を
    逆算する（2026-07-03決定の逆算方式。requirements.md「締切型タスクの今日の
    必要作業量」参照）。

    - remaining_days = max(due_date - today, 0)
    - remaining_days == 0（締切当日・期限超過）: 残作業を全量今日に割り当てる
    - remaining_days > 0: ceil(残作業 / remaining_days)

    2026-07-06変更: feedback_logs（actual_minutes記録）の導入に伴い、
    attach_remaining_minutes()で残作業（estimated_minutes − 消化合計）が
    付与されていればそれを使う。付与されていない場合は従来通り
    estimated_minutesをそのまま使う（後方互換）。これにより「同じタスクが
    毎日X分と提案され続ける」というPhase 3の割り切りが解消される。

    2026-07-06追加: is_paced_task()がTrue（見積もり不能）の場合は逆算そのものが
    不可能なため、上記の計算をスキップし、ユーザーが宣言した1日あたりのペース
    （declared_daily_minutes）をそのまま返す（ペース宣言方式）。宣言がまだない
    場合は0を返す（「今日の計画提案」冒頭でペース宣言を促す。
    _prompt_pace_declaration_if_needed()参照）。締切までの残り日数に関わらず
    毎日同じペースを使う（継続モードの考え方の転用のため、remaining_daysには
    依存しない）。
    """
    if today is None:
        today = date.today()

    if is_paced_task(task):
        declared = task.get("declared_daily_minutes")
        return declared if declared else 0

    estimated_minutes = _effective_estimated_minutes(task)
    if estimated_minutes <= 0:
        return 0

    due_date = _parse_due_date(task.get("due_date"))
    if due_date is None:
        return 0

    remaining_days = max((due_date - today).days, 0)
    if remaining_days == 0:
        return estimated_minutes
    return math.ceil(estimated_minutes / remaining_days)


def is_overdue(task: dict, today: date | None = None) -> bool:
    """締切型タスクが期限超過（due_date < today）かどうかを判定する（警告表示用）。"""
    if today is None:
        today = date.today()
    due_date = _parse_due_date(task.get("due_date"))
    if due_date is None:
        return False
    return due_date < today


def _deadline_sort_key(task: dict):
    """
    締切型タスクの並び順を決めるキー。

    priority_score 降順が基本。同点の場合は
    1. 締切が近い方 2. importance_levelが高い方 3. 登録が古い方 の順で優先。
    """
    due = task.get("due_date") or "9999-12-31"
    return (
        -(task.get("priority_score") or 0),
        due,
        -(task.get("importance_level") or 0),
        task.get("created_at") or "",
    )


def _desire_sort_key(task: dict):
    """
    意欲型タスクの並び順を決めるキー（2026-07-06追加）。

    priority_score 降順が基本。同点の場合のタイブレーカーとして、
    ソフト締切（due_date）が近い方を優先する（requirements.md「意欲型タスクの
    ソフト締切」の用途「意欲型同士のpriority_score同点時のタイブレーカー」参照）。
    ソフト締切はtoday_needed・priority_score本体の計算には影響させない
    （calculate_priority_score()側は変更しない）ため、並び順の同点判定にのみ
    ここで参照する。due_dateがないタスクは最後に回す。
    """
    due = task.get("due_date") or "9999-12-31"
    return (
        -(task.get("priority_score") or 0),
        due,
        -(task.get("importance_level") or 0),
        task.get("created_at") or "",
    )


def assess_risk_level(total_today_needed: int, free_minutes: int) -> str:
    """
    締切型タスクのtoday_needed合計と、今日頑張れる時間(free_minutes)の比率から
    危険度3段階を判定する（requirements.md「スケジュール生成ルール（意欲型保護枠方式）」
    参照）。ルールベースの比率のみで判定し、AIは使わない。

    保護枠を差し引く前のfree_minutes全体に対して判定する（判断材料は保護枠を
    質問する前に提示するため）。
    """
    if total_today_needed <= 0:
        return RISK_LEVEL_SAFE
    if free_minutes <= 0:
        return RISK_LEVEL_DANGER

    ratio = total_today_needed / free_minutes
    if ratio <= RISK_LEVEL_SAFE_RATIO:
        return RISK_LEVEL_SAFE
    if ratio <= RISK_LEVEL_BUSY_RATIO:
        return RISK_LEVEL_BUSY
    return RISK_LEVEL_DANGER


def _is_near_deadline(
    task: dict, today: date, threshold_days: int = NEAR_DEADLINE_THRESHOLD_DAYS
) -> bool:
    """締切型タスクの締切がthreshold_days日以内（今日を含む、期限超過も含む）か判定する。"""
    due_date = _parse_due_date(task.get("due_date"))
    if due_date is None:
        return False
    return (due_date - today).days <= threshold_days


def compute_decision_material(free_minutes: int, today: date | None = None) -> dict:
    """
    意欲型の保護枠を質問する前に提示する「判断材料」を計算する
    （requirements.md「判断材料の先出し」、2026-07-05実装）。

    保護枠を質問する前段階の情報のため、意欲型保護枠は考慮せず、
    raw free_minutesに対する締切型タスクの必要量で判定する。

    Returns
    -------
    dict
        {
            "total_today_needed": 締切型タスクのtoday_needed合計,
            "near_deadline_count": 締切が近い（NEAR_DEADLINE_THRESHOLD_DAYS日以内）タスク数,
            "exceeds_free_minutes": total_today_neededがfree_minutesを超えるか,
            "risk_level": 危険度3段階,
            "desire_task_count": 意欲型タスクの件数（0件なら保護枠の質問自体をスキップする判断に使う）,
        }
    """
    if today is None:
        today = date.today()

    tasks = _fetch_active_tasks()
    attach_remaining_minutes(tasks)  # today_neededを残作業ベースで計算する（2026-07-06）
    deadline_tasks = [t for t in tasks if t.get("task_type") == "deadline_driven"]
    desire_tasks = [t for t in tasks if t.get("task_type") == "desire_driven"]

    total_today_needed = sum(
        max(compute_today_needed(t, today=today), 0) for t in deadline_tasks
    )
    near_deadline_count = sum(
        1 for t in deadline_tasks if _is_near_deadline(t, today=today)
    )

    return {
        "free_minutes": free_minutes,
        "total_today_needed": total_today_needed,
        "near_deadline_count": near_deadline_count,
        "exceeds_free_minutes": total_today_needed > free_minutes,
        "risk_level": assess_risk_level(total_today_needed, free_minutes),
        "desire_task_count": len(desire_tasks),
    }


def format_decision_material(material: dict) -> str:
    """
    compute_decision_material()の結果を、保護枠を質問する前にユーザーへ提示する
    定型文に変換する（LLM不使用）。

    2026-07-05改訂: 「危険度: ○○」というラベルだけの表示から、実際の分数を
    示す表現に変更した（動作確認時のフィードバックを反映。開発者向けの表現を
    一般ユーザー向けに分かりやすくするため）。
    """
    lines = [
        f"締切に間に合わせるには、今日は締切型タスクを合計"
        f"{material['total_today_needed']}分進める必要があります。",
    ]
    if material["near_deadline_count"] > 0:
        lines.append(
            f"締切が近い（{NEAR_DEADLINE_THRESHOLD_DAYS}日以内）タスクは"
            f"{material['near_deadline_count']}件あります。"
        )

    free_minutes = material["free_minutes"]
    total = material["total_today_needed"]
    if material["risk_level"] == RISK_LEVEL_DANGER:
        shortfall = total - free_minutes
        lines.append(f"⚠ 今日使える時間: {free_minutes}分")
        lines.append(f"締切までに必要な時間: {total}分")
        lines.append(f"あと{shortfall}分不足しています。")
    elif material["risk_level"] == RISK_LEVEL_BUSY:
        lines.append(
            f"今日使える時間: {free_minutes}分 / 締切までに必要な時間: {total}分"
            "（やや忙しめです）"
        )
    else:
        lines.append(
            f"今日使える時間: {free_minutes}分 / 締切までに必要な時間: {total}分"
            "（余裕があります）"
        )
    return "\n".join(lines)


def compute_causal_impact(task: dict, today: date | None = None) -> int:
    """
    タスクを今日0分のまま据え置いた場合、明日のtoday_neededがどれだけ増えるかを計算する
    （requirements.md「衝突時の因果提示」、2026-07-05実装）。

    「今日進めない」前提の比較のため、今日と明日で同じ残作業
    （attach_remaining_minutes()で付与済みの値、未付与ならestimated_minutes）を
    使って差分を計算する。
    """
    if today is None:
        today = date.today()
    tomorrow = today + timedelta(days=1)
    today_needed_now = compute_today_needed(task, today=today)
    today_needed_tomorrow = compute_today_needed(task, today=tomorrow)
    return today_needed_tomorrow - today_needed_now


def generate_daily_schedule(
    free_minutes: int,
    desire_protection_percent: float | None = None,
    condition: str = DEFAULT_CONDITION,
    surplus_mode: str = DEFAULT_SURPLUS_MODE,
) -> dict:
    """
    当日のスケジュール案を生成する（2026-07-05改訂: 意欲型保護枠方式）。

    Parameters
    ----------
    free_minutes : int
        ユーザーが入力した今日頑張れる時間（分）。カレンダー等からの自動取得はしない
        （requirements.md「空き時間の扱い」参照。ユーザーが都度手入力する方式）。
    desire_protection_percent : float, optional
        意欲型に最低何%使いたいか。Noneまたは意欲型タスクが0件の場合は保護枠0分
        として扱う（呼び出し側で質問をスキップする判断はcompute_decision_material()の
        desire_task_countを見て行う想定）。
    condition : str, optional
        今日の調子（"良い"/"普通"/"低め"）。2026-07-05時点ではenergy_levelとの
        突き合わせロジックが未実装のため、記録・出力するのみでスコアには影響しない。
    surplus_mode : str, optional
        締切型必須分・意欲型保護枠を確保してもなお時間が余った場合の使い道
        （SURPLUS_MODE_DEADLINE/DESIRE/AUTO、2026-07-05追加）。
        SURPLUS_MODE_AUTOの場合、risk_levelがRISK_LEVEL_SAFEなら意欲型へ、
        それ以外（やや忙しい/間に合わない可能性）なら締切型の前倒しへ回す
        （ルールベースの判定のみ。LLMは使わない）。

    Returns
    -------
    dict
        {
            "deadline_tasks": [選ばれた締切型タスクのリスト],
            "desire_task": 選ばれた意欲型タスク or None,
            "remaining_minutes": 最終的に余った時間（どのモードでも使い道が
                見つからなかった場合の純粋な自由時間）,
            "risk_level": 危険度3段階（保護枠控除前のfree_minutes基準）,
            "protection_minutes": 確保した意欲型保護枠（分）,
            "desire_protection_percent": 渡された保護枠(%)（未指定ならNone）,
            "condition": 今日の調子,
            "causal_notes": 打ち切られた締切型タスクの因果情報のリスト,
            "surplus_mode": 実際に適用したsurplus_mode（autoの場合も解決後の値）,
            "surplus_suggestion": 余り時間で追加提案されたタスク情報 or None,
        }
    """
    if condition not in VALID_CONDITIONS:
        condition = DEFAULT_CONDITION
    if surplus_mode not in VALID_SURPLUS_MODES:
        surplus_mode = DEFAULT_SURPLUS_MODE

    # 2026-07-06決定: ここで自動分類（classify_pending_tasks()）は呼ばない。
    # 分類はユーザーの「まとめて整理」操作のみで実行する。未分類タスクは
    # _fetch_active_tasks()のtype='task'フィルタで自然に候補から除外される（縮退動作）。
    tasks = _fetch_active_tasks()
    attach_remaining_minutes(tasks)  # 残作業（導出値）を付与（2026-07-06、feedback_logs導入）
    today = date.today()

    # priority_scoreを当日基準で最新化(DBへの書き戻しはしない。表示用の一時計算)
    for t in tasks:
        t["priority_score"] = calculate_priority_score(t, today=today)

    deadline_tasks = sorted(
        (t for t in tasks if t.get("task_type") == "deadline_driven"),
        key=_deadline_sort_key,
    )
    desire_tasks = sorted(
        (t for t in tasks if t.get("task_type") == "desire_driven"),
        key=_desire_sort_key,
    )

    total_today_needed = sum(
        max(compute_today_needed(t, today=today), 0) for t in deadline_tasks
    )
    risk_level = assess_risk_level(total_today_needed, free_minutes)

    # 2026-07-05変更: 意欲型の保護枠を先に確保してから、残り時間を締切型へ割り当てる
    # （旧方式: 締切型を割り当てた余り時間に意欲型を1件提案。decisions.md参照）。
    protection_minutes = 0
    if desire_tasks and desire_protection_percent:
        protection_minutes = round(free_minutes * desire_protection_percent / 100)

    # 2026-07-05修正: 保護枠は「全部やるか、全くやらないか」ではなく、
    # 実際にその時間だけは意欲型に使えることを保証する（動作確認時のフィードバック
    # を反映）。旧実装は「タスクの見積もり全体が保護枠に収まらなければ提案しない」
    # だったため、保護枠18分・タスク30分のケースで意欲型が1件も提案されず、
    # 「保護枠」が名前倒れになっていた。
    # 提案時間 = min(保護枠, タスクの見積もり時間)。継続モード（意欲型は毎日
    # 少しずつ進める前提、requirements.md参照）の考え方と整合する。
    desire_task = None
    desire_used_minutes = 0
    if desire_tasks and protection_minutes > 0:
        candidate = desire_tasks[0]
        needed = estimate_recommended_time(candidate)
        if needed > 0:
            desire_used_minutes = min(protection_minutes, needed)
            candidate["_today_minutes"] = desire_used_minutes
            desire_task = candidate

    # 締切型は「保護枠を差し引いた残り時間」の中でのみ配分する（保護枠は
    # 実際の意欲型タスクの所要時間に関わらず固定で確保する。「保護」の意味を
    # 保つため、余った保護枠を締切型へ回すことはしない）。
    remaining_for_deadline = free_minutes - protection_minutes
    remaining = remaining_for_deadline
    selected_deadline = []

    for t in deadline_tasks:
        needed = compute_today_needed(t, today=today)
        if needed <= 0:
            continue
        if remaining >= needed:
            # today_needed / overdueは同じ`today`基準で再計算しても結果は変わらないが、
            # 選定時点の値を提示テキスト生成でそのまま使い回すために保持しておく。
            t["_today_needed"] = needed
            t["_is_overdue"] = is_overdue(t, today=today)
            selected_deadline.append(t)
            remaining -= needed
        else:
            # today_needed合計が残り時間を超える場合の配分方針（2026-07-03決定、
            # 2026-07-05に保護枠控除後の残り時間へ適用範囲を拡張）:
            # priority_score順にtoday_neededを満たせるだけ割り当て、
            # 収まらない時点で打ち切る（全タスク比率での按分は不採用）。
            break

    # 衝突時の因果提示（2026-07-05実装）: 選ばれなかった締切型タスク（today_needed>0）
    # について、「今日削ると明日は+Y分/日になる」を計算する。
    selected_ids = {t["id"] for t in selected_deadline}
    excluded_deadline = [
        t
        for t in deadline_tasks
        if compute_today_needed(t, today=today) > 0 and t.get("id") not in selected_ids
    ]
    causal_notes = [
        {
            "id": t.get("id"),
            "title": t.get("title"),
            "today_needed": compute_today_needed(t, today=today),
            "tomorrow_increase": compute_causal_impact(t, today=today),
            "is_overdue": is_overdue(t, today=today),
            # 2026-07-06追加: ペース宣言タスクはtoday_neededが常に宣言値のまま
            # （remaining_daysに依存しない）ため、tomorrow_increaseは常に0になる。
            # 「明日以降は毎日0分多く進める必要があります」という誤解を招く表示を
            # 避けるため、format_schedule_text側で専用の文言に分岐させる。
            "is_paced": is_paced_task(t),
        }
        for t in excluded_deadline
    ]

    # surplus = 締切型必須分・意欲型保護枠をそれぞれ確保してもなお残っている時間
    # （2026-07-05追加、動作確認時のフィードバックを反映）。
    # 締切型ループ後の残り(remaining)と、保護枠のうち意欲型が使わなかった分の
    # 両方を合算する。保護枠の「未使用分」も、締切型の必須配分が終わった後の
    # 再配分フェーズでは通常のsurplusと同じ扱いにする（締切型自身の必須配分中は
    # 保護枠に手を出させない、という保証だけを守ればよいため）。
    surplus = remaining + (protection_minutes - desire_used_minutes)

    effective_surplus_mode = surplus_mode
    if effective_surplus_mode == SURPLUS_MODE_AUTO:
        effective_surplus_mode = (
            SURPLUS_MODE_DESIRE if risk_level == RISK_LEVEL_SAFE else SURPLUS_MODE_DEADLINE
        )

    surplus_suggestion = None
    if surplus > 0 and effective_surplus_mode == SURPLUS_MODE_DESIRE:
        # 既に選ばれている意欲型タスクをまず延長する（見積もり全体に届くまで）
        if desire_task is not None:
            full_estimate = estimate_recommended_time(desire_task)
            room = full_estimate - desire_task.get("_today_minutes", 0)
            if room > 0:
                extra = min(surplus, room)
                desire_task["_today_minutes"] += extra
                surplus -= extra
        # まだ余っていれば、次点の意欲型タスクを新規に提案する
        if surplus > 0:
            already_id = desire_task.get("id") if desire_task else None
            for t in desire_tasks:
                if t.get("id") == already_id:
                    continue
                needed = estimate_recommended_time(t)
                if needed > 0:
                    extra = min(surplus, needed)
                    t["_today_minutes"] = extra
                    surplus_suggestion = {"kind": "desire", "task": t, "minutes": extra}
                    surplus -= extra
                    break
    elif surplus > 0 and effective_surplus_mode == SURPLUS_MODE_DEADLINE:
        # 今日はまだ必須ではない（today_needed<=0、締切に余裕がある）締切型タスクを
        # priority_score順に前倒しで進める提案をする。
        for t in deadline_tasks:
            if t.get("id") in selected_ids:
                continue
            if compute_today_needed(t, today=today) > 0:
                continue
            remaining_est = _effective_estimated_minutes(t)
            if remaining_est > 0:
                extra = min(surplus, remaining_est)
                surplus_suggestion = {"kind": "deadline", "task": t, "minutes": extra}
                surplus -= extra
                break

    return {
        "deadline_tasks": selected_deadline,
        "desire_task": desire_task,
        "remaining_minutes": surplus,
        "risk_level": risk_level,
        "free_minutes": free_minutes,
        "protection_minutes": protection_minutes,
        "desire_protection_percent": desire_protection_percent,
        "condition": condition,
        "causal_notes": causal_notes,
        "surplus_mode": effective_surplus_mode,
        "surplus_suggestion": surplus_suggestion,
    }


def format_schedule_text(schedule: dict) -> str:
    """
    生成したスケジュールを定型文で提示用テキストに変換する。
    LLMは使わず、テンプレートの組み合わせのみで生成する。

    2026-07-05追加: 保護枠・コンディション・因果提示（打ち切られた締切型タスク）を
    表示に含める。
    """
    lines = []

    if schedule.get("protection_minutes"):
        lines.append(
            f"今日は{schedule.get('free_minutes')}分使えるので、そのうち"
            f"{schedule['protection_minutes']}分は「やりたいこと」の時間として確保します"
            f"（今日の調子: {schedule.get('condition')}）。"
        )

    if not schedule["deadline_tasks"] and not schedule["desire_task"]:
        lines.append("今日提案できるタスクはありません。")
        return "\n".join(lines)

    for t in schedule["deadline_tasks"]:
        minutes = t.get("_today_needed", compute_today_needed(t))
        warning = "【期限超過】" if t.get("_is_overdue") else ""
        # 2026-07-06追加: ペース宣言タスクは逆算値ではなく宣言値であることを
        # 明示し、見積もりから算出した目安と混同しないようにする。
        pace_note = "、宣言ペース" if is_paced_task(t) else ""
        lines.append(
            f"・{warning}【締切】{t['title']}（今日の目安{minutes}分{pace_note}、締切: {t.get('due_date')}）"
        )

    if schedule["desire_task"]:
        t = schedule["desire_task"]
        full_estimate = estimate_recommended_time(t)
        today_minutes = t.get("_today_minutes", full_estimate)
        if today_minutes < full_estimate:
            lines.append(
                f"・【意欲】{t['title']}（今日は{today_minutes}分だけ進めましょう。"
                f"全体の目安は{full_estimate}分です）"
            )
        else:
            lines.append(f"・【意欲】{t['title']}（目安{today_minutes}分）")

    # 2026-07-05追加: 締切型必須分・意欲型保護枠を確保してもなお時間が余った場合の
    # 追加提案（surplus_mode参照）。
    suggestion = schedule.get("surplus_suggestion")
    if suggestion:
        t = suggestion["task"]
        minutes = suggestion["minutes"]
        if suggestion["kind"] == "desire":
            lines.append(
                f"・【意欲(追加)】{t['title']}（時間が余ったので、{minutes}分ほど"
                "追加で進めるのもおすすめです）"
            )
        else:
            lines.append(
                f"・【前倒し】{t['title']}（今日はまだ急ぎませんが、時間が余ったので"
                f"{minutes}分ほど前倒しで進めておくと、後が楽になります。締切: {t.get('due_date')}）"
            )

    if schedule.get("causal_notes"):
        lines.append("")
        lines.append("時間内に収まらなかったタスクについて:")
        for note in schedule["causal_notes"]:
            if note["is_overdue"]:
                lines.append(
                    f"　- {note['title']}: 今日{note['today_needed']}分進められませんでした。"
                    "このタスクはすでに期限を過ぎているため、明日以降の必要作業時間は変わりません。"
                )
            elif note.get("is_paced"):
                # 2026-07-06追加: ペース宣言タスクは宣言値が固定のため、
                # 「明日+0分」という誤解を招く表示ではなく専用の文言にする。
                lines.append(
                    f"　- {note['title']}: 今日{note['today_needed']}分進められませんでした。"
                    "見積もり不能タスクのため、宣言したペース（1日の目安）は変わりません。"
                )
            else:
                lines.append(
                    f"　- {note['title']}: 今日{note['today_needed']}分進められなかったため、"
                    f"明日以降は毎日{note['tomorrow_increase']}分多く進める必要があります。"
                )

    # 2026-07-05追加: 「残り時間」だけでは何を指すか分かりづらいという動作確認時の
    # フィードバックを反映し、何も予定していない時間であることを明示する。
    free_minutes = schedule.get("free_minutes")
    remaining_minutes = schedule.get("remaining_minutes")
    if free_minutes is not None and remaining_minutes is not None:
        lines.append("")
        lines.append(
            f"今日の予定はここまでです。{free_minutes}分のうち{remaining_minutes}分は"
            "まだ何も予定していません（自由に使える時間です）。"
        )

    return "\n".join(lines)


def _ask_surplus_mode() -> str:
    """余った時間の使い道設定を対話的に質問する（初回設定時のみ呼ばれる）。"""
    print("余った時間の使い方を1度だけ設定してください（あとで設定変更もできます）。")
    options = [SURPLUS_MODE_DEADLINE, SURPLUS_MODE_DESIRE, SURPLUS_MODE_AUTO]
    for i, mode in enumerate(options, start=1):
        print(f"  {i}. {SURPLUS_MODE_LABELS[mode]}")
    raw = input(f"番号を選んでください（Enterで{len(options)}: おすすめ） ").strip()
    if not raw:
        return SURPLUS_MODE_AUTO
    try:
        index = int(raw) - 1
        return options[index]
    except (ValueError, IndexError):
        print("入力が正しく認識できなかったため、「AIに任せる」を使います。")
        return SURPLUS_MODE_AUTO


def _fetch_unpaced_deadline_tasks() -> list[dict]:
    """
    ペース宣言（1日何分ずつ進めるか）の質問対象タスクを取得する（2026-07-06追加）。

    is_paced_task()がTrueのタスク（締切型かつestimated_minutes=NULL）のうち、
    アクティブなもの全件。すでに宣言済み（declared_daily_minutes設定済み）でも
    「毎回、前回値をEnterで再利用」する運用のため対象に含める。
    """
    tasks = _fetch_active_tasks()
    return [t for t in tasks if is_paced_task(t)]


def _ask_pace_declaration(task: dict) -> None:
    """
    見積もり不能な締切型タスク1件について、「1日何分ずつ進めますか？」と質問し、
    宣言値（declared_daily_minutes）を更新する（2026-07-06追加）。

    意欲型保護枠%と同じ「毎回質問し、前回値をEnterで再利用する」方式にする
    （2026-07-06決定。将来的には前回値の提案を、直近の取り組み状況から算出する
    「推奨値」へ発展させる余地を残す。app/utils/soft_deadline_recommendation.py
    のような判定ロジックを差し込む拡張ポイントとして、この関数の呼び出し口を
    保つ）。
    """
    from app.db.tasks_repository import update_declared_daily_minutes

    current = task.get("declared_daily_minutes")
    suffix = f"（前回: {current}分、Enterで同じ値） " if current else "（分数を入力、Enterでスキップ） "
    raw = input(f"「{task.get('title')}」は1日何分くらい進めますか？{suffix}").strip()

    if not raw:
        if current:
            print(f"  → 前回と同じ{current}分/日のままにします。")
        else:
            print("  → 宣言がないため、今回はこのタスクを計画に含めません。")
        return

    try:
        minutes = int(raw)
    except ValueError:
        print("  → 分数として認識できなかったため、今回はこのタスクを計画に含めません。")
        return

    try:
        update_declared_daily_minutes(task["id"], minutes)
    except ValueError as e:
        print(f"  → {e}")
        return

    print(f"  → 1日{minutes}分のペースで計画します。")


def _prompt_pace_declaration_if_needed() -> None:
    """
    見積もり不能な締切型タスクがあれば、計画の前にペース宣言を確認する
    （2026-07-06追加。requirements.md「estimated_minutes=NULL」参照）。
    """
    tasks = _fetch_unpaced_deadline_tasks()
    if not tasks:
        return

    print(f"見積もりが決まっていない締切型タスクが{len(tasks)}件あります。1日のペースを確認します。")
    for t in tasks:
        _ask_pace_declaration(t)
    print()


def _prompt_organize_if_pending() -> None:
    """
    未分類タスクがあれば、計画の前に「まとめて整理」を促す（2026-07-06決定）。

    分類AIを勝手に実行することはせず、「今すぐ整理」をユーザーが選んだ場合のみ
    organize.run_interactive_organize()を呼ぶ（広告チケット方式と整合させるため）。
    「このまま続ける」を選んだ場合、未分類タスクは当日の候補から除外される（縮退動作）。
    """
    pending_count = len(_fetch_pending_tasks())
    if pending_count == 0:
        return

    print(
        f"未分類タスクが{pending_count}件あります。"
        "より正確な提案のため、先にAI整理をおすすめします。"
    )
    print("  1. 今すぐ整理")
    print("  2. このまま続ける")
    raw = input("番号を選んでください（Enterで2: このまま続ける） ").strip()
    if raw == "1":
        # 循環import回避のため遅延import（organize.pyはこのファイルの
        # classify_pending_tasks/_fetch_pending_tasksをimportしている）
        from app.agents.organize import run_interactive_organize

        run_interactive_organize()
        print()
    else:
        print("（未分類タスクは今日の提案には含まれません）")


def run_interactive_schedule(user_id: str) -> None:
    """
    CLIから対話的に「今日の計画提案」を生成する（2026-07-05追加）。

    「毎朝の自動生成」ではなく、ユーザーが計画を開始したタイミングで実行される
    （空き時間を手入力する仕様のため。2026-07-06に表現を見直し）。

    フロー（requirements.md「スケジュール生成ルール（意欲型保護枠方式）」準拠）:
    0. 未分類タスクがあれば「今すぐ整理/このまま続ける」を選択（2026-07-06追加）
    0.5 意欲型のソフト締切（目標日）に到達したタスクがあれば、4択
        （延長/期限なし継続/アーカイブ/締切型に変換）で先に解決する
        （2026-07-06追加。app/agents/soft_deadline.py参照）
    0.7 見積もり不能（estimated_minutes=NULL）な締切型タスクがあれば、
        「1日何分ずつ進めますか？」のペース宣言を確認する（2026-07-06追加。
        毎回質問し、前回値をEnterで再利用する）
    1. 今日頑張れる時間を入力
    2. 判断材料（today_needed合計・危険度3段階等）を先に提示
    3. 意欲型タスクが1件以上あれば保護枠(%)を質問（前回値をEnterで再利用）
    4. コンディション（調子）を質問
    5. 余った時間の使い道設定（surplus_mode）: 未設定なら初回のみ質問して保存、
       設定済みなら質問せずuser_profilesの保存値をそのまま使う
       （保護枠%とは異なり「毎回質問して前回値を提案」ではない、2026-07-05決定。
       設定を変更したい場合はapp/dev/settings_cli.pyを使う）
    6. スケジュールを生成して提示
    """
    from app.db.user_profile_repository import (
        get_last_protection_percent,
        get_surplus_mode,
        save_last_protection_percent,
        save_surplus_mode,
    )

    _prompt_organize_if_pending()

    # 意欲型ソフト締切（目標日）到達タスクの4択解決（2026-07-06追加）。
    # 循環import回避のため遅延import（soft_deadline.py自体はscheduler.pyを
    # importしないため必須ではないが、organize.pyと同じ呼び出しスタイルに揃える）。
    from app.agents.soft_deadline import run_soft_deadline_check_interactive

    run_soft_deadline_check_interactive()

    # 見積もり不能（NULL）な締切型タスクのペース宣言確認（2026-07-06追加）。
    _prompt_pace_declaration_if_needed()

    raw_minutes = input("今日は何分くらい頑張れますか？ ")
    free_minutes = int(raw_minutes)

    material = compute_decision_material(free_minutes)
    print(format_decision_material(material))
    print()

    desire_protection_percent = None
    if material["desire_task_count"] > 0:
        last_percent = get_last_protection_percent(user_id)
        raw_percent = input(
            f"今日はやりたいこと（意欲型）に最低何%使いたいですか？"
            f"（前回: {last_percent}%、そのままEnterで同じ値） "
        )
        desire_protection_percent = (
            float(raw_percent) if raw_percent.strip() else last_percent
        )
        save_last_protection_percent(user_id, desire_protection_percent)
    else:
        print("（今日はやりたいこと（意欲型）のタスクがないため、保護枠の質問はスキップします）")

    raw_condition = input("今日の調子はどうですか？（良い/普通/低め、Enterで普通） ")
    condition = raw_condition.strip() or DEFAULT_CONDITION

    surplus_mode = get_surplus_mode(user_id)
    if surplus_mode not in VALID_SURPLUS_MODES:
        surplus_mode = _ask_surplus_mode()
        save_surplus_mode(user_id, surplus_mode)

    print()
    schedule = generate_daily_schedule(
        free_minutes,
        desire_protection_percent=desire_protection_percent,
        condition=condition,
        surplus_mode=surplus_mode,
    )
    print(format_schedule_text(schedule))


if __name__ == "__main__":
    from app.db.client import get_current_user_id

    # 2026-07-07変更: Supabase Auth導入に伴い、ログインユーザーのuser_idを使う
    _test_user_id = get_current_user_id()
    run_interactive_schedule(_test_user_id)