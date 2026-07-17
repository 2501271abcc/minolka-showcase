# Minolka mobile

React Native（Expo, expo-router）製のモバイルアプリ。ログイン・セッション管理は
Supabase Auth公式SDKへ直接接続し、それ以外の全リクエストはバックエンドAPI
（`backend/`）経由で行う。詳細は [../docs/architecture.md](../docs/architecture.md) を参照。

## セットアップ

```bash
cd mobile
npm install

# Supabase・バックエンドAPIの接続情報を設定
cp .env.local.example .env.local
# .env.local を開いて EXPO_PUBLIC_SUPABASE_URL / EXPO_PUBLIC_SUPABASE_ANON_KEY /
# EXPO_PUBLIC_API_BASE_URL を入力

npx expo start
```

## ディレクトリ構成

```
mobile/
├── app/              # expo-router によるファイルベースルーティング
│   ├── _layout.tsx    # ルートレイアウト・認証ゲート
│   ├── login.tsx        # ログイン画面
│   ├── quick-entry.tsx    # クイック入力（モーダル）
│   └── (tabs)/              # ホーム・一覧・設定タブ
├── lib/
│   ├── supabase.ts     # Supabaseクライアント初期化
│   ├── auth-context.tsx # 認証状態のReact Context
│   └── api-client.ts     # バックエンドAPIへのfetchラッパー
└── types/
    └── task.ts          # バックエンドのレスポンス形に対応する型定義
```

## 現在の実装状況

ナビゲーション・認証・クイック入力・一覧表示までは接続済みです。設定画面は
UI雛形のみで、バックエンドとの接続は未実装の項目があります（開発途中の
状態をそのまま示しています）。
