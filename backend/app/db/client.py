"""
app/db/client.py — Supabase 接続クライアント

Phase 3（2026-07-07）: Service Role Key での接続（RLSバイパス）から、
Supabase Auth でログインしたユーザーの Anon Key + JWT セッションでの接続に
切り替えた。以後は auth.uid() = user_id の RLS ポリシーが実際に効く
（旧方式・切替の経緯は decisions.md 2026-07-01 / 2026-07-07 参照）。

CLIスクリプト向け: ログイン用のメール/パスワードは .env の AUTH_EMAIL /
AUTH_PASSWORD を使い、プロセスにつき1回だけログインするシングルトン方式
（従来通り）。

FastAPI向け（2026-07-07追加）: 複数ユーザーが同時にリクエストする
APIサーバーでは、上記のプロセス全体で1ユーザー固定のシングルトンは使えない
（全リクエストが同じユーザー扱いになってしまう）。そのため、リクエストごとに
そのユーザーのSupabaseアクセストークンで新しいクライアントを作る
build_request_client() を追加し、contextvars で保持する。
get_supabase_client() / get_current_user_id() は既存のCLIスクリプトから
そのままの呼び出し方で使えるように、「リクエストスコープの値があればそれを
返し、なければ従来のCLI用シングルトンにフォールバックする」という後方互換の
実装にしている（tasks_repository.py等の呼び出し側コードは変更不要）。
"""

import contextvars
import os
from functools import lru_cache
from typing import Optional

from dotenv import load_dotenv
from supabase import create_client, Client

load_dotenv()

SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_ANON_KEY = os.getenv("SUPABASE_ANON_KEY")
AUTH_EMAIL = os.getenv("AUTH_EMAIL")
AUTH_PASSWORD = os.getenv("AUTH_PASSWORD")


class InvalidAccessTokenError(Exception):
    """FastAPI経由で渡されたSupabaseアクセストークンが無効な場合に送出する例外"""
    pass


class MissingRequestContextError(Exception):
    """サーバーモードで、リクエストコンテキスト未設定のままDBアクセスした場合の例外。

    2026-07-08追加（コードレビューS-2対応）: FastAPIサーバー内で
    set_request_context()を経由しない経路（依存関数の付け忘れ・起動時処理・
    バックグラウンド処理等）がCLI用シングルトンへ暗黙にフォールバックすると、
    .envのAUTH_EMAILユーザーとしてログインし「他人のリクエスト処理中に
    別ユーザーのデータを読み書きする」事故につながる。サーバーモードでは
    フォールバックを禁止し、設定漏れをこの例外で即座に検出する。
    """
    pass


# サーバーモードフラグ。FastAPI（app/main.py）がenable_server_mode()で有効化する。
# uvicornを直接起動する運用でも漏れなく有効になるよう、環境変数でも指定できる。
_server_mode = os.getenv("MINOLKA_SERVER_MODE") == "1"


def enable_server_mode() -> None:
    """CLIシングルトンへのフォールバックを禁止する（FastAPI起動時に呼ぶ）。"""
    global _server_mode
    _server_mode = True


# --- FastAPIのリクエストスコープ用（2026-07-07追加） -----------------------
#
# contextvarsを使うのは、Starlette/FastAPIがリクエストごとに独立した
# コンテキストを持つため（同時に複数リクエストが来てもユーザーが混ざらない）。
_request_client_ctx: "contextvars.ContextVar[Optional[Client]]" = contextvars.ContextVar(
    "minolka_request_client", default=None
)
_request_user_id_ctx: "contextvars.ContextVar[Optional[str]]" = contextvars.ContextVar(
    "minolka_request_user_id", default=None
)


def build_request_client(access_token: str) -> tuple[Client, str]:
    """
    APIリクエスト1回分のSupabaseクライアントを作る。

    渡されたアクセストークン（React Native側でSupabase Auth SDKからログインして
    得たJWT）をPostgRESTの認証ヘッダーに設定するため、以後のテーブル操作は
    そのユーザーとしてRLSが適用される。あわせてトークンの正当性を検証し、
    user_idを取得する。

    Parameters
    ----------
    access_token : str
        `Authorization: Bearer <token>` から取り出したJWT。

    Returns
    -------
    tuple[Client, str]
        (このリクエスト用のSupabaseクライアント, user_id)

    Raises
    ------
    InvalidAccessTokenError
        トークンが無効・期限切れ等でユーザー情報が取得できない場合。
    """
    if not SUPABASE_URL or not SUPABASE_ANON_KEY:
        raise ValueError(
            "SUPABASE_URL / SUPABASE_ANON_KEY が .env に設定されていません。"
        )

    client = create_client(SUPABASE_URL, SUPABASE_ANON_KEY)
    client.postgrest.auth(access_token)

    try:
        user_response = client.auth.get_user(access_token)
    except Exception as e:
        raise InvalidAccessTokenError(
            f"アクセストークンの検証に失敗しました: {e}"
        ) from e

    if user_response is None or user_response.user is None:
        raise InvalidAccessTokenError(
            "アクセストークンが無効です。再ログインしてください。"
        )
    return client, user_response.user.id


def set_request_context(client: Client, user_id: str) -> None:
    """このリクエストのSupabaseクライアントとuser_idをcontextvarsに設定する。"""
    _request_client_ctx.set(client)
    _request_user_id_ctx.set(user_id)


# --- CLIスクリプト向け（従来通りのシングルトン） --------------------------

@lru_cache(maxsize=1)
def _cli_singleton_client() -> Client:
    """
    CLI実行時用のSupabaseクライアント（シングルトン）。

    Anon Key でクライアントを作成し、AUTH_EMAIL / AUTH_PASSWORD で
    サインインする。以後のこのクライアント経由のリクエストはすべて
    ログインユーザーの JWT を伴うため、RLS ポリシー（auth.uid() = user_id）
    が実際に適用される。
    """
    if not SUPABASE_URL:
        raise ValueError(
            "SUPABASE_URL が .env に設定されていません。"
        )
    if not SUPABASE_ANON_KEY:
        raise ValueError(
            "SUPABASE_ANON_KEY が .env に設定されていません。"
            "SupabaseダッシュボードのProject Settings > API から取得してください。"
        )
    if not AUTH_EMAIL or not AUTH_PASSWORD:
        raise ValueError(
            "AUTH_EMAIL / AUTH_PASSWORD が .env に設定されていません。"
            "Supabase Authに作成済みのユーザーのメール/パスワードを設定してください。"
        )

    client = create_client(SUPABASE_URL, SUPABASE_ANON_KEY)
    client.auth.sign_in_with_password({"email": AUTH_EMAIL, "password": AUTH_PASSWORD})
    return client


@lru_cache(maxsize=1)
def _cli_singleton_user_id() -> str:
    """CLI実行時用のログインユーザーのuser_id（UUID）を取得する。"""
    client = _cli_singleton_client()
    user_response = client.auth.get_user()
    if user_response is None or user_response.user is None:
        raise ValueError(
            "ログインユーザーの情報が取得できませんでした。"
            "AUTH_EMAIL / AUTH_PASSWORD が正しいか確認してください。"
        )
    return user_response.user.id


def get_supabase_client() -> Client:
    """
    Supabase クライアントを取得する。

    FastAPIのリクエスト処理中（set_request_context()呼び出し後）は
    そのリクエスト用のクライアントを返す。それ以外（CLIスクリプト実行時）は
    従来通りAUTH_EMAIL/AUTH_PASSWORDでログインするシングルトンにフォールバックする。
    """
    ctx_client = _request_client_ctx.get()
    if ctx_client is not None:
        return ctx_client
    if _server_mode:
        raise MissingRequestContextError(
            "サーバーモードでは、リクエストコンテキスト外からのDBアクセスは"
            "できません。エンドポイントにget_current_user_id_from_request依存を"
            "追加してください（app/main.py参照）。"
        )
    return _cli_singleton_client()


def get_current_user_id() -> str:
    """
    ログイン中ユーザーの user_id（UUID）を取得する。

    FastAPIのリクエスト処理中はそのリクエストのuser_idを返す。
    それ以外（CLIスクリプト実行時）は従来通りのシングルトンにフォールバックする
    （旧 TEST_USER_ID の代替。ログイン済みセッションから取得するため、
    Supabase Auth側でユーザーを作り直しても .env の UUID を手動更新する
    必要がなくなる）。
    """
    ctx_user_id = _request_user_id_ctx.get()
    if ctx_user_id is not None:
        return ctx_user_id
    if _server_mode:
        raise MissingRequestContextError(
            "サーバーモードでは、リクエストコンテキスト外からのユーザー解決は"
            "できません。エンドポイントにget_current_user_id_from_request依存を"
            "追加してください（app/main.py参照）。"
        )
    return _cli_singleton_user_id()


def check_connection() -> bool:
    """
    接続確認用の簡易チェック。

    tasks テーブルに対して件数取得のみ行い、
    接続が成功しているかどうかを確認する。
    """
    client = get_supabase_client()
    try:
        response = client.table("tasks").select("id", count="exact").limit(1).execute()
        print(f"接続成功: tasks テーブルの件数 = {response.count}")
        return True
    except Exception as e:
        print(f"接続失敗: {e}")
        return False


if __name__ == "__main__":
    check_connection()