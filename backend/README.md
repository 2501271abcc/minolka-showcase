# Minolka backend

FastAPI製のバックエンド。仕分けAI（Claude API）とルールベースのスケジューラ・
整理フローを提供する。設計の背景は [../docs/architecture.md](../docs/architecture.md)・
[../docs/design-philosophy.md](../docs/design-philosophy.md) を参照。

## セットアップ

```bash
cd backend
pip install -r requirements.txt

# APIキー・Supabase接続情報を設定
cp .env.example .env
# .env を開いて ANTHROPIC_API_KEY / SUPABASE_URL / SUPABASE_ANON_KEY 等を入力

uvicorn app.main:app --reload
```

起動後、`http://127.0.0.1:8000/docs` のSwagger UIから認証付きで動作確認できます
（Supabase Auth でユーザーを作成し、アクセストークンを `Authorization: Bearer`
ヘッダーに設定してリクエストしてください）。

## ディレクトリ構成

```
backend/
├── app/
│   ├── agents/     # 仕分けAI・スケジューラ・整理フロー等のロジック
│   ├── db/          # Supabase接続・各テーブルのリポジトリ
│   ├── notifiers/    # Discord Webhook通知
│   ├── utils/         # 優先度計算・プロンプト生成等
│   ├── dev/            # 実データ検証スクリプト（抜粋）
│   └── main.py          # FastAPIエントリポイント
├── requirements.txt
└── .env.example
```

## 検証スクリプト（`app/dev/`）

実際のSupabaseへの読み書きを通して、コアロジックを検証するためのスクリプト
群から代表的なものを3本同梱しています（Claude APIは呼ばれないため、
実行してもAPI課金は発生しません）。

```bash
python -m app.dev.verify_scheduler          # 逆算スケジューラの検証
python -m app.dev.verify_estimate_revision  # 再見積もり（追記専用ログ）の検証
python -m app.dev.verify_gap_mode           # スキマモードの選定ロジック検証
```

実行には `.env` の `AUTH_EMAIL` / `AUTH_PASSWORD`（Supabase Authに作成済みの
検証用ユーザーの認証情報）が必要です。ログイン後のユーザーIDが検証対象の
`TEST_USER_ID` として自動的に解決されます。
