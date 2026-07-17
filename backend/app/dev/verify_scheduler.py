"""
app/dev/verify_scheduler.py — scheduler.py「逆算方式」書き換えの実データ検証スクリプト

目的:
- 2026-07-03に書き換えたtoday_needed逆算計算・上限付き緊急度ボーナス・
  today_needed合計超過時の打ち切り配分・意欲型remaining_minutes減算バグ修正を、
  実際のSupabase + generate_daily_schedule()の実行を通して検証する。
- classifier.py（分類AI）は経由しない。分類済み状態のテスト行を直接INSERTすることで、
  「今回変更した scheduler.py / priority.py のロジックだけ」を切り分けて検証する。
  そのためAPI課金は発生しない（Claude APIは呼ばれない）。

実行方法（プロジェクトルートで）:
    python -m app.dev.verify_scheduler                       # デフォルトfree_minutes=150で検証
    python -m app.dev.verify_scheduler --free-minutes 200     # 空き時間を変えて検証
    python -m app.dev.verify_scheduler --keep                 # 検証後もテストデータを残す
    python -m app.dev.verify_scheduler --cleanup-only         # テストタスク（[検証]〜）だけ削除
    python -m app.dev.verify_scheduler --cleanup-demo-data     # Phase 2の動作確認デモタスク4件を削除

検証シナリオ（テストタスクA〜E、free_minutesはCLIで指定可能・デフォルト150）:
    A. 今日締切・重要度9・60分       → today_needed=60（全量）
    B. 期限超過3日・重要度2・30分    → today_needed=30（全量、is_overdue=True）
       重要度が低くても期限超過というだけでAより優先されないことを確認する
    C. 3日後締切・重要度5・90分      → today_needed=ceil(90/3)=30
    D. 明日締切・重要度7・300分      → today_needed=300（空き時間を超える巨大タスク。
       これが優先順位2位に来ることで、C・Bが「収まるのに繰り上げられない」ことを確認する）
    E. 意欲型・desire_level=high・重要度6・40分

    priority_score降順（テストタスクのみの場合）: A(120) > D(90) > C(65) > B(55)

注意:
    A〜Dの「選ばれる/選ばれない」（コアロジックのチェック1〜4）は、他にアクティブな
    タスクがDBにあっても基本的に成り立つ（A・Dの優先順位がテーブル中で常に上位・
    中位である前提が崩れない限り）。一方、E選択やremaining_minutesの値は、
    他のアクティブなタスクの有無・内容によって変わるため、参考情報として表示するのみで
    OK/NG判定はしない。実行時に「他のアクティブタスク」も一覧表示するので、
    数値が想定と違う場合はそちらを確認すること。
"""

import argparse
import sys
from datetime import date, timedelta

from app.agents.scheduler import (
    _fetch_active_tasks,
    compute_today_needed,
    generate_daily_schedule,
    format_schedule_text,
    is_overdue,
)
from app.db.client import get_supabase_client
from app.db.tasks_repository import TEST_USER_ID
from app.utils.priority import calculate_priority_score

TITLE_PREFIX = "[検証]"
TODAY = date.today()

# Phase 1/2の動作確認で `python -m app.db.tasks_repository` の __main__ 実行時に
# 投入されたデモタスク。実データ検証のノイズになるため、任意で削除できるようにする。
PHASE2_DEMO_TITLES = [
    "明日までにレポートを提出する",
    "7月10日までに履歴書を完成させる",
    "ピアノを練習する",
    "AI秘書のアイデアを考える",
]


def _iso(d: date) -> str:
    return d.isoformat()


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
            "title": f"{TITLE_PREFIX}A 今日締切・重要度9",
            "task_type": "deadline_driven",
            "due_date": _iso(TODAY),
            "estimated_minutes": 60,
            "importance_level": 9,
            "desire_level": None,
        },
        {
            **common,
            "title": f"{TITLE_PREFIX}B 期限超過3日・重要度2",
            "task_type": "deadline_driven",
            "due_date": _iso(TODAY - timedelta(days=3)),
            "estimated_minutes": 30,
            "importance_level": 2,
            "desire_level": None,
        },
        {
            **common,
            "title": f"{TITLE_PREFIX}C 3日後締切・重要度5",
            "task_type": "deadline_driven",
            "due_date": _iso(TODAY + timedelta(days=3)),
            "estimated_minutes": 90,
            "importance_level": 5,
            "desire_level": None,
        },
        {
            **common,
            "title": f"{TITLE_PREFIX}D 明日締切・重要度7・巨大タスク",
            "task_type": "deadline_driven",
            "due_date": _iso(TODAY + timedelta(days=1)),
            "estimated_minutes": 300,
            "importance_level": 7,
            "desire_level": None,
        },
        {
            **common,
            "title": f"{TITLE_PREFIX}E 意欲型・high",
            "task_type": "desire_driven",
            "due_date": None,
            "estimated_minutes": 40,
            "importance_level": 6,
            "desire_level": "high",
        },
    ]


def insert_test_tasks() -> list[dict]:
    if not TEST_USER_ID:
        print("エラー: .env に TEST_USER_ID が設定されていません。")
        sys.exit(1)

    client = get_supabase_client()
    rows = _test_task_rows()
    response = client.table("tasks").insert(rows).execute()
    inserted = response.data or []
    print(f"テストタスクを{len(inserted)}件投入しました。")
    for t in inserted:
        print(f"  - {t['title']} (id={t['id']})")
    return inserted


def cleanup_test_tasks() -> None:
    client = get_supabase_client()
    response = (
        client.table("tasks")
        .delete()
        .like("title", f"{TITLE_PREFIX}%")
        .eq("user_id", TEST_USER_ID)
        .execute()
    )
    deleted = response.data or []
    print(f"テストタスクを{len(deleted)}件削除しました。")


def cleanup_phase2_demo_tasks() -> None:
    client = get_supabase_client()
    response = (
        client.table("tasks")
        .delete()
        .in_("title", PHASE2_DEMO_TITLES)
        .eq("user_id", TEST_USER_ID)
        .execute()
    )
    deleted = response.data or []
    print(f"Phase 2デモタスクを{len(deleted)}件削除しました。")
    for t in deleted:
        print(f"  - {t['title']}")
    if not deleted:
        print("  該当するデモタスクは見つかりませんでした（すでに削除済みか、タイトルが一致しません）。")


def _print_other_active_tasks(test_task_ids: set) -> None:
    """検証対象（[検証]〜）以外の、現在アクティブな締切型・意欲型タスクを一覧表示する。"""
    others = [t for t in _fetch_active_tasks() if t["id"] not in test_task_ids]
    if not others:
        print("  （他にアクティブなタスクはありません）")
        return
    for t in others:
        score = calculate_priority_score(t, today=TODAY)
        if t.get("task_type") == "deadline_driven":
            needed = compute_today_needed(t, today=TODAY)
            overdue = is_overdue(t, today=TODAY)
            print(
                f"  - {t['title']} (task_type={t.get('task_type')}, "
                f"today_needed={needed}分, is_overdue={overdue}, priority_score={score})"
            )
        else:
            print(
                f"  - {t['title']} (task_type={t.get('task_type')}, "
                f"estimated_minutes={t.get('estimated_minutes')}, priority_score={score})"
            )


def run_verification(free_minutes: int) -> None:
    print(f"=== 検証開始（today={TODAY.isoformat()}, free_minutes={free_minutes}） ===\n")

    print("--- 個別ロジックの確認（DBに書き込む前のローカル計算・テストタスクのみ） ---")
    for t in _test_task_rows():
        if t["task_type"] != "deadline_driven":
            continue
        needed = compute_today_needed(t, today=TODAY)
        overdue = is_overdue(t, today=TODAY)
        score = calculate_priority_score(t, today=TODAY)
        print(
            f"  {t['title']}: today_needed={needed}分, "
            f"is_overdue={overdue}, priority_score={score}"
        )
    print()

    inserted = insert_test_tasks()
    test_task_ids = {t["id"] for t in inserted}
    print()

    print("--- テストタスク以外の、現在アクティブなタスク ---")
    _print_other_active_tasks(test_task_ids)
    print()

    try:
        print(f"--- generate_daily_schedule(free_minutes={free_minutes}) を実行 ---")
        schedule = generate_daily_schedule(free_minutes=free_minutes)
        print()
        print(format_schedule_text(schedule))
        print()
        print("deadline_tasks:", [t["title"] for t in schedule["deadline_tasks"]])
        print(
            "desire_task:",
            schedule["desire_task"]["title"] if schedule["desire_task"] else None,
        )
        print("remaining_minutes:", schedule["remaining_minutes"])
        print()

        print("--- コアロジックのチェック（他タスクの有無に関わらず成り立つはず） ---")
        selected_titles = [t["title"] for t in schedule["deadline_tasks"]]
        core_checks = [
            ("Aが選ばれている", any("A " in t for t in selected_titles)),
            ("Dが選ばれていない(打ち切り確認)", not any("D " in t for t in selected_titles)),
            ("Cが選ばれていない(繰り上げ無し確認)", not any("C " in t for t in selected_titles)),
            ("Bが選ばれていない(繰り上げ無し確認)", not any("B " in t for t in selected_titles)),
        ]
        all_ok = True
        for label, ok in core_checks:
            mark = "OK" if ok else "NG"
            if not ok:
                all_ok = False
            print(f"  [{mark}] {label}")

        print()
        print("--- 参考情報（他のアクティブタスクの有無で結果が変わるため判定なし） ---")
        e_selected = (
            schedule["desire_task"] is not None and "E " in schedule["desire_task"]["title"]
        )
        print(f"  意欲型Eが選ばれたか: {e_selected}")
        print(f"  remaining_minutes: {schedule['remaining_minutes']}")

        print()
        if all_ok:
            print("=== コアロジックは全項目OK ===")
        else:
            print("=== コアロジックにNGあり。上の「他にアクティブなタスク」一覧を確認してください ===")
    finally:
        pass


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--free-minutes", type=int, default=150, help="検証時のfree_minutes（デフォルト150）"
    )
    parser.add_argument("--keep", action="store_true", help="検証後にテストデータを残す")
    parser.add_argument(
        "--cleanup-only", action="store_true", help="後片付け（テストタスク削除）だけ行う"
    )
    parser.add_argument(
        "--cleanup-demo-data",
        action="store_true",
        help="Phase 2の動作確認デモタスク4件を削除する",
    )
    args = parser.parse_args()

    if args.cleanup_demo_data:
        cleanup_phase2_demo_tasks()
        return

    if args.cleanup_only:
        cleanup_test_tasks()
        return

    try:
        run_verification(free_minutes=args.free_minutes)
    finally:
        if args.keep:
            print("\n--keep 指定のため、テストタスクは削除せず残しています。")
            print("後で削除する場合: python -m app.dev.verify_scheduler --cleanup-only")
        else:
            print()
            cleanup_test_tasks()


if __name__ == "__main__":
    main()
