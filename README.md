<p align="center">
  <img src="assets/logo/clean/logo-gradient.png" alt="Minolka logo" width="360">
</p>

<h1 align="center">Minolka</h1>

<p align="center">
  会話で投げたタスクを、AIが仕分け、ルールベースのスケジューラが今日の計画に落とし込む個人向けAI秘書
</p>

<p align="center">
  <img src="https://img.shields.io/badge/backend-Python%20%2F%20FastAPI-3776AB" alt="backend">
  <img src="https://img.shields.io/badge/frontend-React%20Native%20(Expo)-61DAFB" alt="frontend">
  <img src="https://img.shields.io/badge/DB-Supabase%20(Postgres)-3ECF8E" alt="db">
  <img src="https://img.shields.io/badge/type-portfolio%20project-lightgrey" alt="portfolio">
</p>

---

> **このリポジトリについて**: これは個人開発プロジェクト「Minolka」の
> **ポートフォリオ用スナップショット**です。サービスをそのまま公開している
> わけではなく、設計・アーキテクチャ・コード品質を伝えるために、開発リポジトリ
> から抜粋・整理しています（プロンプト本文や一部の開発ツール、収益戦略に
>関わる資料は非公開としています。詳細は [docs/engineering-notes.md](docs/engineering-notes.md) 参照）。

## これは何か

思いついたタスクを自然文のまま話しかけるだけで、AIが構造化データへ仕分けし、
ルールベースのスケジューラが「今日は何をやるか」を提案する個人向けAI秘書です。

一般的なAIスケジューラ（Motion / Reclaim 等）が「締切・会議の最適化とカレンダー
充填」を価値とするのに対し、Minolkaは **やらなければならないこと（締切型）と
やりたいこと（意欲型）を同じテーブルで扱い、両方を少しずつ前に進める** ことを
差別化軸に据えています。1日の時間配分の最終判断は常にユーザーが行い、AIと
ルールは判断材料を整理して提示する「秘書役」に徹します。

対象ユーザーはAIツールに詳しい層ではなく、日々のタスクに追われがちな一般
ユーザーを想定しています。

## 設計思想

Minolkaの最も重要な設計判断は、**AIが担うのは「曖昧な自然言語を構造化
データへ翻訳する仕分け」だけ**、という境界を明確に引いたことです。

- スケジューリング・優先順位の再計算・通知タイミングの判断はすべて
  ルールベースで実装 → 高速・挙動が説明可能・何度再計算してもAPI課金が
  発生しない
- LLM呼び出しは `backend/app/agents/classifier.py` 1ファイルに隔離し、
  モデルをいつでも差し替えられるように抽象化。分類コストは無料ティア/
  有料ティアでモデルを出し分け（Haiku 4.5 / Sonnet 5）てランニングコストを
  抑制

根底にあるのは、**「AIが代わりに考える」のではなく「AIはユーザーの自立を
支援する秘書である」** という思想です。心理的負担を減らす設計（自動でAIが
動き出さず、「まとめて整理」という明示的な操作でのみ分類が走る等）、
見積もりは外れて当然という前提に立った実生活前提のスケジューリング、
1回のタスク完了ではなく日々の記録を通じた長期的な伴走——この3つを、
機能を作るたびに立ち返る基準にしています。

設計の詳しい背景は [docs/design-philosophy.md](docs/design-philosophy.md) を参照してください。

## 主な機能

| 機能 | 概要 |
|---|---|
| クイック入力 | 自由文をそのまま未分類タスクとして保存（AI呼び出しなし） |
| まとめて整理 | ユーザー操作をトリガーに一括分類。締切日不明の補完・見積もり確認をその場で対話的に解消 |
| 逆算スケジューラ | 締切から逆算した必要ペースをルールベースで算出（ペース宣言にも対応） |
| 意欲型の保護枠 | 「やりたいこと」の時間が締切型タスクに常食されないよう、保護枠を保証しつつ理由を提示 |
| 意欲型のソフト締切 | 目標日到達時のおすすめ提示型4択、停滞/習慣化などの傾向診断、事前通知 |
| スキマモード | 意欲型 × エネルギー低下時に自動判定される専用フロー |
| 再見積もり | 元の見積もりを不変に保ったまま、実効見積もりだけを追記ログで更新 |
| 定期メンテナンス・通知 | n8n経由でAI不要の定期処理とDiscord通知（毎時トリガー＋時刻一致判定） |

## アーキテクチャ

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

- **認証**: ログイン・セッション管理はReact NativeからSupabase Auth公式SDKへ直接接続。
  それ以外の全リクエストはアクセストークンを`Authorization: Bearer`で送り、
  FastAPI側でリクエストスコープのSupabaseクライアントを組み立てる。
- **多層防御**: RLSに加えて、全リポジトリ関数のクエリに`user_id`を明示条件として追加。
- **分類入力の防御**: タスクをまとめて分類する際、タイトルの改行・制御文字除去や
  JSON構造への埋め込み方式で、プロンプト構造インジェクションを防止。
  出力側もtask_idの突合検証を行う。

詳細は [docs/architecture.md](docs/architecture.md) を参照してください。

## 技術スタック

| 技術 | 用途 | 採用理由 |
|---|---|---|
| Python / FastAPI | APIサーバー | 軽量・高速。React Nativeアプリの唯一の入口 |
| React Native (Expo) | モバイルフロントエンド | iOS/Android共通コードベース、EAS Buildでの配布が容易 |
| Supabase (Postgres + Auth) | DB・認証 | 無料枠が広く、マルチユーザー対応も容易 |
| Claude API | 仕分けAIのみ | Tool useで構造化JSON出力、モデルをコストティアで出し分け |
| n8n | 通知・定期メンテナンス | 空き時間はユーザー入力依存のため、AI不要の処理と通知を専任させる設計 |

## エンジニアリング上のこだわり

- **多層防御**: RLSに加え、アプリ層の全クエリに`user_id`を明示条件として付与
- **ステートレスな分類補完設計**: 分類待ち状態をサーバーに持たせず、クライアントが結果を送り返す設計
- **見積もりは不変、実効値は導出**: 元の見積もりを変更せず、再見積もり・実績を追記専用ログで管理
- **サーバーモードでの暗黙フォールバック禁止**: CLI用シングルトンへの意図しないフォールバックを構造的に禁止し、ユーザー取り違え事故を防止
- **n8nを薄いトリガーに限定**: ビジネスロジックはワークフローツール側に置かず、テスト可能なPythonコードに寄せる

具体的なコードと合わせた詳細は [docs/engineering-notes.md](docs/engineering-notes.md) を参照してください。

## 開発プロセス

個人開発プロジェクトです。Claude Codeに実装と方針の提示を任せ、ChatGPTと
議論しながら方向性を決める、という2つのAIを役割分担させた開発体制で
進めています。開発中は設計判断とその理由を継続的に記録しており、本リポジトリ
の `docs/` はその記録から要点を抽出・書き直したものです（記録の原本は
非公開）。

## ロードマップ（高レベル）

- 完了: 仕分けAI・DB保存・逆算スケジューラ・意欲型保護枠・ソフト締切・
  スキマモード・再見積もり・Supabase Auth導入・バックエンドAPI化（認証基盤・
  クイック入力・一覧/詳細・まとめて整理）
- 進行中: 「今日の計画提案」のAPI化
- 今後: モバイルアプリとバックエンドの本接続、通知機能の本番運用化

## セットアップ

### バックエンド（FastAPI）

```bash
cd backend
pip install -r requirements.txt
cp .env.example .env
# .envを開いて ANTHROPIC_API_KEY / SUPABASE_URL 等を入力
uvicorn app.main:app --reload
```

起動後、`http://127.0.0.1:8000/docs` のSwagger UIから認証付きで動作確認できます。

### モバイルアプリ（React Native / Expo）

```bash
cd mobile
npm install
npx expo start
```

詳細は各パッケージの README（[backend/README.md](backend/README.md) /
[mobile/README.md](mobile/README.md)）を参照してください。

## ディレクトリ構成

```
minolka-showcase/
├── backend/                 # FastAPIバックエンド
│   └── app/
│       ├── agents/          # 仕分けAI・スケジューラ・整理フロー等のロジック
│       ├── db/                # Supabase接続・各テーブルのリポジトリ
│       ├── notifiers/          # Discord Webhook通知
│       ├── utils/                # 優先度計算・プロンプト生成等
│       ├── dev/                    # 実データ検証スクリプト（抜粋）
│       └── main.py                  # FastAPIエントリポイント
├── mobile/                  # React Native (Expo) モバイルアプリ
├── automation/              # n8nワークフロー定義
├── docs/                    # アーキテクチャ・設計思想・エンジニアリングノート
└── assets/                  # ロゴ等のブランド素材
```

## ドキュメント

| ファイル | 内容 |
|---|---|
| [docs/design-philosophy.md](docs/design-philosophy.md) | 設計思想の詳細（締切型/意欲型、AIの役割を絞る理由） |
| [docs/architecture.md](docs/architecture.md) | システム構成・データモデル・認証フローの詳細 |
| [docs/engineering-notes.md](docs/engineering-notes.md) | 開発中に判断に迷った点・工夫点のケーススタディ |

## 開発者について

個人開発でMinolkaを設計・実装しています。設計思想やアーキテクチャ、
今回の技術選定の背景について、より詳しくお話しできる機会があれば
ぜひご連絡ください。
