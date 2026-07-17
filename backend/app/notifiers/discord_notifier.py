"""
app/notifiers/discord_notifier.py — Discord Webhook経由の通知送信（MVP向け通知チャネル）

2026-07-04決定: 通知手段はフェーズごとに以下のように段階導入する方針とした。
- MVP（今）    : Discord Webhook（このモジュール）
- ベータ版     : OSプッシュ通知やアプリ内通知を検討
- 正式版       : モバイルアプリのプッシュ通知（Firebase等）

Claude APIの呼び出し部分をclassifier.pyに閉じ込めているのと同じ考え方で、
「通知を送る」という処理をこのモジュールに閉じ込める。将来ベータ版・正式版で
送信先チャネルが変わっても、呼び出し側（maintenance.py等）は
send_notification的な関数を差し替えるだけで済むようにする（tech-stack.md
「APIは交換可能な設計」方針）。

送信失敗時の方針: 通知はあくまで付随機能であり、送信に失敗しても
呼び出し元（AI不要の定期メンテナンスチェック等）の処理をブロックしては
いけない。そのため例外は送出せず、成否をbool値で返す
（classify_pending_tasks()の縮退動作と同じ考え方）。
"""

import os

import requests
from dotenv import load_dotenv

load_dotenv()

DISCORD_WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL")

# Discord Webhook APIへのリクエストタイムアウト（秒）。
# n8n等のバッチ処理から呼ばれる想定のため、長時間ブロックしないよう短めに設定する。
REQUEST_TIMEOUT_SECONDS = 10


def send_discord_notification(message: str, webhook_url: str | None = None) -> bool:
    """
    Discord Webhookへメッセージを送信する。

    Parameters
    ----------
    message : str
        送信するメッセージ本文（Discordの1メッセージあたり2000文字上限に注意。
        MVP時点の通知文面は短いため、切り詰め処理は行わない）。
    webhook_url : str, optional
        Discord Webhook URL。省略時は環境変数 DISCORD_WEBHOOK_URL を使う
        （.env.example参照。Discordのサーバー設定 → 連携サービス → ウェブフックから
        発行したURLを設定する）。

    Returns
    -------
    bool
        送信に成功したかどうか。webhook_url未設定・ネットワークエラー・
        Discord側のエラー応答の場合はFalseを返す（例外は送出しない）。
    """
    url = webhook_url or DISCORD_WEBHOOK_URL
    if not url:
        print("警告: DISCORD_WEBHOOK_URL が設定されていません。通知を送信できません。")
        return False

    if not message:
        return False

    try:
        response = requests.post(
            url,
            json={"content": message},
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        # Discord Webhookは成功時 204 No Content を返す。
        response.raise_for_status()
        return True
    except requests.RequestException as e:
        print(f"警告: Discord通知の送信に失敗しました: {e}")
        return False


if __name__ == "__main__":
    # 簡易動作確認: .envのDISCORD_WEBHOOK_URLへテストメッセージを送る
    ok = send_discord_notification("[動作確認] AI秘書からのテスト通知です。")
    print("送信成功" if ok else "送信失敗")
