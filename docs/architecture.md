# システムアーキテクチャ

## 全体構成

```mermaid
flowchart LR
    subgraph Client
        RN["React Native (Expo)"]
    end
    subgraph Backend
        API["FastAPI\nbackend/app/main.py"]
        Classifier["仕分けAI\nbackend/app/agents/classifier.py"]
        Scheduler["スケジューラ (ルールベース)\nbackend/app/agents/scheduler.py"]
    end
    DB[("Supabase\nPostgres + Auth")]
    Claude["Claude API"]
    n8n["n8n"]
    Discord["Discord Webhook"]

    RN -- "Supabase Auth SDK (ログインのみ)" --> DB
    RN -- "Bearer token" --> API
    API --> Classifier
    API --> Scheduler
    Classifier -- "tool use / 構造化出力" --> Claude
    API -- "RLS + user_id明示 (多層防御)" --> DB
    n8n -- "毎時トリガー" --> DB
    n8n --> Discord
```

## 認証フロー

- ログイン・セッション管理は React Native から **Supabase Auth 公式SDK** に
  直接接続する（`mobile/lib/supabase.ts`, `mobile/lib/auth-context.tsx`）。
  バックエンドを経由しない。
- それ以外の全リクエスト（タスクのCRUD・分類・スケジュール取得等）は、
  Supabase Auth から取得したアクセストークンを `Authorization: Bearer <token>`
  でFastAPIに送信する（`mobile/lib/api-client.ts`）。
- FastAPI側は `backend/app/db/client.py` の `build_request_client()` で、
  リクエストごとにそのユーザーのアクセストークンを使ったSupabaseクライアントを
  組み立てる。`contextvars` を使うことで、Starletteの非同期処理下でも
  リクエスト間でユーザーが混ざらないようにしている。

CLIスクリプト（`backend/app/dev/`配下の検証用スクリプト等）向けには、
`.env` の `AUTH_EMAIL` / `AUTH_PASSWORD` でログインするシングルトン
クライアントが別途用意されており、`get_supabase_client()` / 
`get_current_user_id()` は「リクエストスコープの値があればそれを返し、
なければCLI用シングルトンにフォールバックする」という設計で、
呼び出し側のコード（リポジトリ層）を変更せずに両方の実行コンテキストに
対応している。

サーバーモード（`MINOLKA_SERVER_MODE=1` またはFastAPI起動時の
`enable_server_mode()`）では、このフォールバックを禁止し、リクエスト
コンテキストが未設定のままDBアクセスしようとすると即座に例外を送出する。
これは「依存関数の付け忘れによって、意図せずCLI用の固定ユーザーとして
他人のリクエストを処理してしまう」事故を防ぐための安全機構（詳細は
[engineering-notes.md](engineering-notes.md)）。

## データモデルの要点

タスクは `tasks` テーブルに1レコードとして保存され、主に以下の属性を持つ。

- `type`: `task` / `memo` / `idea`（memo・ideaはスケジュールに寄与しない）
- `task_type`: `deadline_driven`（締切型） / `desire_driven`（意欲型）
- `due_date`, `estimated_minutes`, `importance_level`, `desire_level`,
  `energy_level`
- `classification_status`: 分類の状態（pending / classified / failed 等）

再見積もりは `tasks.estimated_minutes` を直接書き換えず、`estimate_revisions`
テーブルに追記していく方式を採用している（append-onlyログ）。これにより
元の見積もりを不変に保ったまま、実効見積もり（残作業の算出に使う値）だけを
更新できる。同様に、実績時間も `feedback_logs` に記録し、残作業は
「実効見積もり − 実績合計」として都度導出する（導出値方式。残作業を
カラムとして持たない）。

## バックエンド構成（`backend/app/`）

| ディレクトリ | 役割 |
|---|---|
| `agents/` | 仕分けAI・ルールベーススケジューラ・整理フロー・スキマモード・ソフト締切・再見積もり反映・定期メンテナンス判定 |
| `db/` | Supabase接続クライアント、テーブルごとのリポジトリ関数 |
| `notifiers/` | Discord Webhook通知の送信 |
| `utils/` | 優先度計算・見積もり確信度判定・プロンプト生成等 |
| `dev/` | 実データ検証用CLIスクリプト（一部を抜粋して同梱。詳細は [engineering-notes.md](engineering-notes.md)） |
| `main.py` | FastAPIエントリポイント。エンドポイント定義と認証依存の組み立て |

## 分類入力の防御

複数タスクをまとめて分類AIに渡す際、タイトル文字列に改行・制御文字が
含まれているとプロンプト構造が壊れる可能性があるため、事前に除去した上で
JSON構造に埋め込んで送信する。出力側でも、Claudeから返ってきた `task_id`
が実際にリクエストした集合と一致するかを突合検証してから保存する。

## 通知・定期メンテナンス（n8n）

空き時間の有無や通知の要否はユーザー入力に依存する判断のため、AIを
呼び出さないシンプルな定期処理として `backend/app/agents/maintenance.py`
に実装し、n8n（`automation/maintenance_check_workflow.json`）から
毎時トリガーで起動する。n8n側は「1時間おきに起動するだけ」の薄いトリガーに
留め、「今この時刻に通知してよいか」の判定はすべてPython側の
`_should_notify_now()` が行う。ビジネスロジックをワークフローツール側に
持たせず、テスト可能なコードに寄せる設計にしている。

## モバイルアプリ構成（`mobile/`）

Expo（React Native, expo-router によるファイルベースルーティング）。
`app/` 配下の画面は認証状態に応じて `app/_layout.tsx` の `AuthGate` が
ルーティングを制御し、`lib/api-client.ts` がバックエンドAPIへのfetch
ラッパーとして、Supabaseセッションのアクセストークンを自動的に付与する。
