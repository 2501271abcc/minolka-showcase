"""
app/dev/verify_gap_mode.py — スキマモード（gap_mode.py）の実データ検証スクリプト

目的:
- select_gap_candidate()の選定基準（意欲型 AND energy_level='low'、
  priority_score最高の1件）を、実際のSupabaseへの読み書きを通して検証する。
- classifier.py（分類AI）は経由しない。分類済み状態のテスト行を直接INSERTするため、
  API課金は発生しない（Claude APIは呼ばれない）。

実行方法（プロジェクトルートで）:
    python -m app.dev.verify_gap_mode                 # 検証を実行（終了時にテストデータ削除）
    python -m app.dev.verify_gap_mode --keep          # 検証後もテストデータを残す
    python -m app.dev.verify_gap_mode --cleanup-only  # テストデータ（[検証GAP]〜）だけ削除

検証シナリオ:
    K. 意欲型・energy_level=low・importance=5・見積もり40分 → 候補になる
    L. 意欲型・energy_level=high・importance=9（Kよりpriority_scoreは高いが
       energy_levelがlowでないため対象外）→ 候補にならない
    M. 締切型・energy_level=low（意欲型でないため対象外）→ 候補にならない
    N. 意欲型・energy_level=low・importance=8・見積もり20分（Kよりpriority_scoreが
       高い） → K/Nの中からNが選ばれることを確認する
    Kに15分記録後、残作業が25分になることを確認する（feedback.pyと同じ
    導出計算をここでも再現）。
"""

import argparse
import sys
from datetime import date

from app.agents.gap_mode import format_gap_suggestion, select_gap_candidate
from app.agents.scheduler import attach_remaining_minutes
from app.db.client import get_supabase_client
from app.db.estimate_revision_repository import get_latest_revised_totals
from app.db.feedback_repository import get_actual_minutes_totals, log_actual_minutes
from app.db.tasks_repository import TEST_USER_ID

TITLE_PREFIX = "[検証GAP]"
TODAY = date.today()

# 検証結果の集計用（OK/NGの件数を最後にまとめて表示する）
_results: list[tuple[bool, str]] = []


def _check(label: str, actual, expected) -> None:
    ok = actual == expected
    _results.append((ok, label))
    mark = "OK" if ok else "NG"
    print(f"  [{mark}] {label}: 期待={expected!r} 実際={actual!r}")


def _test_task_rows() -> list[dict]:
    common = {
        "user_id": TEST_USER_ID,
        "type": "task",
        "status": "todo",
        "schedule_mode": "normal",
        "classification_status": "classified",
        "confidence": 1.0,
        "category": "検証用",
    }
    return [
        {
            **common,
            "title": f"{TITLE_PREFIX}K 意欲型・low・importance5・40分",
            "task_type": "desire_driven",
            "due_date": None,
            "estimated_minutes": 40,
            "importance_level": 5,
            "desire_level": "mid",
            "energy_level": "low",
        },
        {
            **common,
            "title": f"{TITLE_PREFIX}L 意欲型・high・importance9（対象外）",
            "task_type": "desire_driven",
            "due_date": None,
            "estimated_minutes": 30,
            "importance_level": 9,
            "desire_level": "high",
            "energy_level": "high",
        },
        {
            **common,
            "title": f"{TITLE_PREFIX}M 締切型・low（対象外）",
            "task_type": "deadline_driven",
            "due_date": None,
            "estimated_minutes": 30,
            "importance_level": 5,
            "desire_level": None,
            "energy_level": "low",
        },
        {
            **common,
            "title": f"{TITLE_PREFIX}N 意欲型・low・importance8・20分",
            "task_type": "desire_driven",
            "due_date": None,
            "estimated_minutes": 20,
            "importance_level": 8,
            "desire_level": "mid",
            "energy_level": "low",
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
    client = get_supabase_client()
    response = (
        client.table("tasks")
        .delete()
        .like("title", f"{TITLE_PREFIX}%")
        .eq("user_id", TEST_USER_ID)
        .execute()
    )
    deleted = response.data or []
    print(f"テストタスクを{len(deleted)}件削除しました（feedback_logs/estimate_revisionsはCASCADEで削除）。")


def _fetch_by_ids(task_ids: list[str]) -> list[dict]:
    client = get_supabase_client()
    response = client.table("tasks").select("*").in_("id", task_ids).execute()
    tasks = response.data or []
    attach_remaining_minutes(tasks)
    return tasks


def run_verification() -> None:
    print(f"=== 検証開始（today={TODAY.isoformat()}） ===\n")

    inserted = insert_test_tasks()
    task_ids = [t["id"] for t in inserted]
    by_title = {t["title"]: t for t in inserted}
    task_k = by_title[f"{TITLE_PREFIX}K 意欲型・low・importance5・40分"]
    task_n = by_title[f"{TITLE_PREFIX}N 意欲型・low・importance8・20分"]
    print()

    print("--- K・L・M・N の中から候補を選ぶ（K/Nのみが候補、Nの方がpriority_score高） ---")
    tasks = _fetch_by_ids(task_ids)
    candidate = select_gap_candidate(tasks, today=TODAY)
    _check("候補はNが選ばれる（K/Nの中でpriority_score最高）", candidate["title"], task_n["title"])
    print(f"  提示文: {format_gap_suggestion(candidate)}")
    print()

    print("--- N以外（KとMとL）だけの集合ならKが選ばれる（Nを除外して確認） ---")
    tasks_without_n = [t for t in tasks if t["id"] != task_n["id"]]
    candidate2 = select_gap_candidate(tasks_without_n, today=TODAY)
    _check("Nを除くとKが選ばれる", candidate2["title"], task_k["title"])
    print()

    print("--- Kに15分記録し、残作業が25分になることを確認 ---")
    log_actual_minutes(TEST_USER_ID, task_k["id"], 15)
    totals = get_actual_minutes_totals([task_k["id"]])
    revised = get_latest_revised_totals([task_k["id"]])
    effective = revised.get(task_k["id"], task_k["estimated_minutes"])
    remaining = max(effective - totals.get(task_k["id"], 0), 0)
    _check("K: 15分記録後の残作業", remaining, 25)
    print()

    ok_count = sum(1 for ok, _ in _results if ok)
    ng = [label for ok, label in _results if not ok]
    print(f"=== 検証結果: {ok_count}/{len(_results)} OK ===")
    if ng:
        print("NG項目:")
        for label in ng:
            print(f"  - {label}")


def main() -> None:
    parser = argparse.ArgumentParser(description="スキマモード（gap_mode.py）の実データ検証")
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
