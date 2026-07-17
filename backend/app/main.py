"""
app/main.py — FastAPIエントリポイント（2026-07-07新設、Sprint 1）

React Native（Expo）アプリからの唯一の入口。既存のCLIベースのロジック
（app/agents, app/db, app/utils）はそのまま再利用し、ここではHTTP経由の
薄いラッパーだけを行う（requirements.md「AI呼び出しタイミング」等の既存仕様は
一切変更しない）。

認証方式（decisions.md 2026-07-07「フロントエンド技術スタックはReact Native
（Expo）に決定」の追記を参照）:
- ログイン・セッション管理は React Native から Supabase Auth 公式SDKへ
  直接接続する（ここには実装しない）
- それ以外の全リクエストは、ログインで得たSupabaseアクセストークンを
  `Authorization: Bearer <token>` ヘッダーで送ってもらい、このAPI側で
  app.db.client.build_request_client() を使って検証・リクエストスコープの
  Supabaseクライアントを組み立てる

Sprint 1の範囲: 認証基盤＋クイック入力（S2）＋一覧・詳細（S9/S10）。
Sprint 2の範囲: まとめて整理（POST /organize/classify等。2026-07-07追加）。
今日の計画提案（Sprint 3）・進捗記録やスキマモード等（Stage 2）は別途追加する
（docs/roadmap.md参照）。

起動方法（開発時）:
    uvicorn app.main:app --reload
"""

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from app.agents import organize
from app.db import tasks_repository
from app.db.client import (
    InvalidAccessTokenError,
    build_request_client,
    enable_server_mode,
    set_request_context,
)

# 2026-07-08追加（コードレビューS-2対応）: FastAPIプロセス内では、リクエスト
# コンテキスト未設定のままのDBアクセスをCLI用シングルトン（.envユーザー）へ
# フォールバックさせず、例外で検出する。
enable_server_mode()

app = FastAPI(title="Minolka API", version="0.1.0")

# 2026-07-15追加: React Native（Expo web）の開発サーバーはブラウザ上で動くため、
# 別オリジン（localhost:8081等）からのfetchはCORSの対象になる。開発中は
# Expoのデフォルトポート群のみ許可する（本番のネイティブアプリ経由の通信は
# ブラウザを介さないため元々CORSの対象外）。
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"http://(localhost|127\.0\.0\.1):\d+",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 2026-07-08変更: 生のHeader引数からHTTPBearer（FastAPI標準のBearer認証）へ変更。
# 理由: Swagger UI（/docs）は「Authorization」という名前のヘッダーパラメータを
# 仕様として無視するため、旧実装では/docsから認証付きの動作確認ができなかった。
# HTTPBearerにすると/docsに「Authorize」ボタンが付き、トークン本体を1回貼るだけで
# 全エンドポイントに適用される。auto_error=Falseにして、ヘッダー欠落時も
# 422ではなく401を返す（エラー形式の一貫性、コードレビューB-83の一部対応）。
_bearer_scheme = HTTPBearer(auto_error=False)


async def get_current_user_id_from_request(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
) -> str:
    """
    このリクエストの呼び出し元ユーザーを認証するFastAPI依存関数。

    Authorizationヘッダーからアクセストークンを取り出し、
    build_request_client()で検証・リクエストスコープのSupabaseクライアントを
    作った上でcontextvarsに設定する（app.db.client参照）。以降、このリクエスト内で
    呼ばれるapp.db.*の関数は自動的にこのユーザーとして動作する
    （呼び出し側のコード変更は不要）。

    Raises
    ------
    HTTPException(401)
        Authorizationヘッダーが不正、またはトークンが無効な場合。
    """
    if credentials is None:
        raise HTTPException(
            status_code=401,
            detail="Authorizationヘッダー（Bearer <token>）が必要です。",
        )
    access_token = credentials.credentials.strip()

    try:
        client, user_id = build_request_client(access_token)
    except InvalidAccessTokenError as e:
        # 2026-07-08変更（コードレビューB-32対応）: 内部例外の文言をそのまま
        # クライアントへ返さない（詳細はサーバーログ側に残す想定）。
        raise HTTPException(
            status_code=401,
            detail="アクセストークンが無効です。再ログインしてください。",
        ) from e

    set_request_context(client, user_id)
    return user_id


class QuickEntryRequest(BaseModel):
    # max_lengthは2026-07-08追加（コードレビューS-7の安価な部分対応）。
    # 長文貼り付けによるDB肥大・分類トークン爆発の防御線。上限値は暫定で、
    # リモート設定導入（release-roadmap 2-7）時に外部化する。
    title: str = Field(..., min_length=1, max_length=500)


@app.post("/tasks", summary="クイック入力（S2）: 未分類タスクとして保存する")
def create_quick_entry(
    body: QuickEntryRequest,
    user_id: str = Depends(get_current_user_id_from_request),
) -> dict:
    """
    自由文をそのまま未分類タスクとして保存する（AI呼び出しなし）。

    requirements.md「AI呼び出しタイミング」の通り、ここでは分類しない。
    分類は POST /organize/classify（Sprint 2で実装予定）でユーザーが
    「まとめて整理」を操作した時のみ行う。
    """
    if not body.title.strip():
        raise HTTPException(status_code=400, detail="titleを入力してください。")
    return tasks_repository.save_unclassified_task(body.title, user_id=user_id)


@app.get("/tasks", summary="一覧（S9）: タスク・メモ・アイデアの一覧取得")
def list_tasks(
    include_inactive: bool = False,
    user_id: str = Depends(get_current_user_id_from_request),
) -> list[dict]:
    """
    保存済みレコードを一覧取得する。グループ分け・整形はクライアント側で行う。

    Parameters
    ----------
    include_inactive : bool
        Trueなら完了・保留・アーカイブ済みも含める（?include_inactive=true）。
    """
    return tasks_repository.list_tasks(include_inactive=include_inactive)


@app.get("/tasks/{task_id}", summary="タスク詳細（S10）")
def get_task(
    task_id: str,
    user_id: str = Depends(get_current_user_id_from_request),
) -> dict:
    try:
        return tasks_repository.get_task(task_id)
    except tasks_repository.TaskNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e


@app.post(
    "/organize/classify",
    summary="まとめて整理（Sprint 2）: 未分類タスクを一括分類し、解釈カード等を返す",
)
def classify_organize(
    user_id: str = Depends(get_current_user_id_from_request),
) -> dict:
    """
    app/agents/organize.pyのCLI版（run_interactive_organize）と同じ分類フェーズを
    実行し、結果を構造化データで返す（詳細はorganize.collect_organize_result()参照）。

    締切日不明の補完・見積もりの確認修正は別エンドポイントで行う
    （POST /organize/resolve-missing-due-date、PATCH /tasks/{task_id}/estimate）。
    """
    return organize.collect_organize_result()


class ResolveMissingDueDateRequest(BaseModel):
    task_id: str
    data: dict
    due_date: str | None = None


@app.post(
    "/organize/resolve-missing-due-date",
    summary="まとめて整理: 締切日不明タスクの補完（締切型として確定 or 意欲型へ）",
)
def resolve_missing_due_date(
    body: ResolveMissingDueDateRequest,
    user_id: str = Depends(get_current_user_id_from_request),
) -> dict:
    """
    POST /organize/classify のレスポンスに含まれるmissing_due_date_failuresの
    1件について、ユーザーが入力した締切日（またはEnter相当の未入力）で確定する。

    dataはmissing_due_date_failures[i]["data"]をそのまま送り返してもらう必要がある
    （サーバー側では分類直後の値を保持していないため。organize.resolve_missing_due_date
    のdocstring参照）。
    """
    try:
        return organize.resolve_missing_due_date(body.task_id, body.data, body.due_date)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except tasks_repository.TaskNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e


class EstimateUpdateRequest(BaseModel):
    estimated_minutes: int


@app.patch(
    "/tasks/{task_id}/estimate",
    summary="まとめて整理: 見積もり時間の確認・修正",
)
def update_estimate(
    task_id: str,
    body: EstimateUpdateRequest,
    user_id: str = Depends(get_current_user_id_from_request),
) -> dict:
    """
    解釈カードの見積もり確認で、ユーザーが時間を修正した場合のみ呼ぶ
    （そのままでよい場合＝CLIのEnter相当は、このエンドポイント自体を呼ばない）。
    """
    try:
        return tasks_repository.update_task_estimate(task_id, body.estimated_minutes)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except tasks_repository.TaskNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e


# 2026-07-08: コードレビューS級対応（S-2サーバーモード・S-7入力上限・B-32
# エラーメッセージ非露出）をこのファイルに適用済み。詳細はdocs/code-review-2026-07-08.md参照。
