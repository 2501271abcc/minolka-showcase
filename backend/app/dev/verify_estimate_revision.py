"""
app/dev/verify_estimate_revision.py — 再見積もり保存方式（estimate_revisions）の実データ検証スクリプト

目的:
- estimate_revisionsテーブル・estimate_revision_repository.py・
  再見積もりを反映した実効見積もり方式
  （scheduler.attach_remaining_minutes / compute_today_neededの再見積もりベース化）を、
  実際のSupabaseへの読み書きを通して検証する。
- classifier.py（分類AI）は経由しない。分類済み状態のテスト行を直接INSERTするため、
  API課金は発生しない（Claude APIは呼ばれない）。

前提:
- Supabase側でestimate_revisionsテーブルが作成済みであること（作成SQLはチャット
  またはdocs/database.mdを参照）。未作成の場合はINSERT時にエラーになる。

実行方法（プロジェクトルートで）:
    python -m app.dev.verify_estimate_revision                 # 検証を実行（終了時にテストデータ削除）
    python -m app.dev.verify_estimate_revision --keep          # 検証後もテストデータを残す
    python -m app.dev.verify_estimate_revision --cleanup-only  # テストデータ（[検証ER]〜）だけ削除

検証シナリオ:
    J. 締切型・3日後締切・見積もり90分
       記録前: 残作業90 → today_needed=ceil(90/3)=30
       90分記録（残作業0到達）後、再見積もり「あと30分」
         → estimate_revisionsに 90+30=120 を追記
         → 残作業30 → today_needed=ceil(30/3)=10
       さらに30分記録（合計120、再び残作業0到達）後、再見積もり「あと45分」
         → estimate_revisionsに 120+45=165 を追記（最新行として2件目のほうが選ばれる）
         → 残作業45
       estimated_minutes（元の見積もり90分）はこの間ずっと不変であることを確認する
    ほか、log_estimate_revision()の入力検証（0/負数/非整数を拒否）をローカルで確認する。
"""

import argparse
import sys
from datetime import date, timedelta

from app.agents.scheduler import attach_remaining_minutes, compute_today_needed
from app.db.client import get_supabase_client
from app.db.estimate_revision_repository import (
    InvalidRevisedMinutesError,
    get_latest_revised_totals,
    log_estimate_revision,
)
from app.db.feedback_repository import log_actual_minutes
from app.db.tasks_repository import TEST_USER_ID

TITLE_PREFIX = "[検証ER]"
TODAY = date.today()

# 検証結果の集計用（OK/NGの件数を最後にまとめて表示する）
_results: list[tuple[bool, str]] = []


def _check(label: str, actual, expected) -> None:
    ok = actual == expected
    _results.append((ok, label))
    mark = "OK" if ok else "NG"
    print(f"  [{mark}] {label}: 期待={expected!r} 実際={actual!r}")


def _iso(d: date) -> str:
    return d.isoformat()


def _test_task_rows() -> list[dict]:
    return [
        {
            "user_id": TEST_USER_ID,
            "type": "task",
            "status": "todo",
            "schedule_mode": "normal",
            "classification_status": "classified",
            "confidence": 1.0,
            "category": "検証用",
            "title": f"{TITLE_PREFIX}J 締切型・3日後・90分",
            "task_type": "deadline_driven",
            "due_date": _iso(TODAY + timedelta(days=3)),
            "estimated_minutes": 90,
            "importance_level": 5,
            "desire_level": None,
        },
    ]


def insert_test_tasks() -> list[dict]:
    if not TEST_USER_ID:
        print("エラー: .env に TEST_USER_ID が設定されていません。")
        sys.exit(1)

    client = get_supabase_client()
    response = client.table("tasks").insert(_test_task_rows()).execute()
    inserted = response.data or []
    print(f"テストタスクを{len(inserted)}件投入しました。")
    for t in inserted:
        print(f"  - {t['title']} (id={t['id']})")
    return inserted


def cleanup_test_data() -> None:
    """
    テストデータを削除する。

    estimate_revisions・feedback_logsはtask_idへの外部キーをON DELETE CASCADEで
    張っているため、tasks側を削除すれば記録も一緒に消える。
    """
    client = get_supabase_client()
    response = (
        client.table("tasks")
        .delete()
        .like("title", f"{TITLE_PREFIX}%")
        .eq("user_id", TEST_USER_ID)
        .execute()
    )
    deleted = response.data or []
    print(f"テストタスクを{len(deleted)}件削除しました（estimate_revisions/feedback_logsはCASCADEで削除）。")


def _fetch_by_ids(task_ids: list[str]) -> dict[str, dict]:
    """テストタスクをidで取り直し、残作業を付与して{title: task}のdictで返す。"""
    client = get_supabase_client()
    response = client.table("tasks").select("*").in_("id", task_ids).execute()
    tasks = response.data or []
    attach_remaining_minutes(tasks)
    return {t["title"]: t for t in tasks}


def run_verification() -> None:
    print(f"=== 検証開始（today={TODAY.isoformat()}） ===\n")

    print("--- 入力検証（ローカルのみ、DB書き込みなし） ---")
    for bad_value in (0, -5, 1.5, "45"):
        try:
            log_estimate_revision(TEST_USER_ID, "dummy-task-id", bad_value)  # type: ignore[arg-type]
            _results.append((False, f"入力検証 {bad_value!r}"))
            print(f"  [NG] {bad_value!r} が例外になりませんでした")
        except InvalidRevisedMinutesError:
            _results.append((True, f"入力検証 {bad_value!r}"))
            print(f"  [OK] {bad_value!r} を拒否しました")
    print()

    inserted = insert_test_tasks()
    task_ids = [t["id"] for t in inserted]
    by_title = {t["title"]: t for t in inserted}
    task_j = by_title[f"{TITLE_PREFIX}J 締切型・3日後・90分"]
    print()

    print("--- 記録前（estimate_revisionsが0件の状態） ---")
    tasks = _fetch_by_ids(task_ids)
    j = tasks[task_j["title"]]
    _check("J: 残作業（記録前）", j["_remaining_estimated"], 90)
    _check("J: today_needed（記録前）", compute_today_needed(j, today=TODAY), 30)
    _check("J: 再見積もりなし → get_latest_revised_totalsは空", get_latest_revised_totals([task_j["id"]]), {})
    print()

    print("--- 90分記録（残作業0到達）→ 再見積もり「あと30分」 ---")
    log_actual_minutes(TEST_USER_ID, task_j["id"], 90)
    tasks = _fetch_by_ids(task_ids)
    j = tasks[task_j["title"]]
    _check("J: 残作業0到達（再見積もり前）", j["_remaining_estimated"], 0)

    # feedback.pyの実装と同じ計算: revised_total = これまでの消化合計(90) + あと何分(30)
    log_estimate_revision(TEST_USER_ID, task_j["id"], 90 + 30)
    tasks = _fetch_by_ids(task_ids)
    j = tasks[task_j["title"]]
    _check("J: 再見積もり後の残作業（実効見積もり120分中90分消化）", j["_remaining_estimated"], 30)
    _check("J: 再見積もり後のtoday_needed（残り30分/3日）", compute_today_needed(j, today=TODAY), 10)
    _check("J: estimated_minutesは不変（元の90分のまま）", j["estimated_minutes"], 90)
    print()

    print("--- さらに30分記録（合計120、再び残作業0到達）→ 再見積もり「あと45分」 ---")
    log_actual_minutes(TEST_USER_ID, task_j["id"], 30)
    tasks = _fetch_by_ids(task_ids)
    j = tasks[task_j["title"]]
    _check("J: 2回目の残作業0到達", j["_remaining_estimated"], 0)

    # revised_total = これまでの消化合計(120) + あと何分(45) = 165
    # 1回目の再見積もり行（120）より新しいため、最新行としてこちらが使われるはず
    log_estimate_revision(TEST_USER_ID, task_j["id"], 120 + 45)
    tasks = _fetch_by_ids(task_ids)
    j = tasks[task_j["title"]]
    _check("J: 2回目再見積もり後の残作業（実効見積もり165分中120分消化）", j["_remaining_estimated"], 45)
    _check(
        "J: get_latest_revised_totalsが最新行（165）を返す",
        get_latest_revised_totals([task_j["id"]]).get(task_j["id"]),
        165,
    )
    _check("J: estimated_minutesは2回目の再見積もり後も不変", j["estimated_minutes"], 90)
    print()

    ok_count = sum(1 for ok, _ in _results if ok)
    ng = [label for ok, label in _results if not ok]
    print(f"=== 検証結果: {ok_count}/{len(_results)} OK ===")
    if ng:
        print("NG項目:")
        for label in ng:
            print(f"  - {label}")


def main() -> None:
    parser = argparse.ArgumentParser(description="estimate_revisions最小実装の実データ検証")
    parser.add_argument("--keep", action="store_true", help="検証後もテストデータを残す")
    parser.add_argument("--cleanup-only", action="store_true", help="テストデータの削除のみ行う")
    args = parser.parse_args()

    if args.cleanup_only:
        cleanup_test_data()
        return

    try:
        run_verification()
    finally:
        if not args.keep:
            print()
            cleanup_test_data()


if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv()
    main()
