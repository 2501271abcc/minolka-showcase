"""
app/utils/estimate_confidence.py — 見積もり確信度のルールベース代理判定

2026-07-04設計レビュー決定（docs/decisions.md参照）:
「見積もり確信度」はLLM自己申告のconfidence（較正されていない）ではなく、
ルールベースの代理判定を主とする。入力文に時間表現（「2時間」「30分で」等）が
含まれていれば高確信（＝ユーザー自身が時間を明示した）、なければ低確信
（＝AIが推測した見積もり）とみなす。

用途は見積もり確認（解釈カード）の対象絞り込みのみ:
`締切型 AND 低確信 AND (importance_level >= 7 OR 締切7日以内)`
目的は「桁違いの誤見積もり（2時間vs20時間）を捕まえる」ことに限定し、
精度の追い込みはfeedback_logs（actual_minutes記録）による自然補正に任せる。

LLMは使わない（正規表現のみ。高速・無料・説明可能）。
"""

import re

# 入力文中の時間表現を検出する正規表現。
# 「なぜ」: ユーザーが自分で時間を書いた場合のみ高確信としたい。表現ゆれ
# （全角数字・漢数字の一部・単位の表記ゆれ）をある程度吸収するが、
# 網羅は目指さない（漏れても見積もり確認が1件増えるだけで実害が小さいため）。
_TIME_PATTERNS = [
    # 「30分」「45分で」「90分くらい」（数字は半角/全角）
    r"[0-9０-９]+\s*分",
    # 「2時間」「1.5時間」「２時間半」
    r"[0-9０-９]+(?:\.[0-9０-９]+)?\s*時間",
    # 「半日」「1日がかり」「丸一日」
    r"半日|[0-9０-９一二三]+日がかり|丸[一1１]日",
    # 「30min」「2h」「1.5h」などの略記。\bは直後が日本語（例:「2hで」）だと
    # 単語境界にならず検出漏れするため、「直後にASCII英字が続かない」判定を使う
    r"[0-9０-９]+(?:\.[0-9０-９]+)?\s*(?:min|mins|minutes|hr|hrs|hours|h)(?![A-Za-z])",
]

_TIME_REGEX = re.compile("|".join(_TIME_PATTERNS), re.IGNORECASE)


def has_time_expression(text: str) -> bool:
    """
    入力文に時間表現（「2時間」「30分で」等）が含まれるか判定する。

    Parameters
    ----------
    text : str
        ユーザーが入力した元の文（tasksテーブルのtitle）。

    Returns
    -------
    bool
        時間表現があればTrue（＝見積もり高確信）。
    """
    if not text:
        return False
    return bool(_TIME_REGEX.search(text))


def is_estimate_low_confidence(task: dict) -> bool:
    """
    タスクの見積もりが「低確信」（＝見積もり確認の候補）かどうかを判定する。

    ユーザー入力の元文（title）に時間表現がなければ低確信とする。
    estimated_minutesがNULLのタスクは「見積もり不能」であり時間調整の対象外のため、
    低確信には含めない（NULL対応はペース宣言方式で別途扱う、requirements.md参照）。

    Parameters
    ----------
    task : dict
        tasksテーブルのレコード。title / estimated_minutes を参照する。

    Returns
    -------
    bool
    """
    if task.get("estimated_minutes") is None:
        return False
    return not has_time_expression(task.get("title") or "")


if __name__ == "__main__":
    # 簡易動作確認
    samples = [
        ("明日までにレポートを2時間で仕上げる", True),
        ("30分でメールを返す", True),
        ("１５分だけ片付け", True),
        ("2hでスライドを作る", True),
        ("半日かけて部屋の掃除", True),
        ("明日までにレポートを提出する", False),
        ("ピアノを練習する", False),
        ("7月10日までに履歴書を完成させる", False),
    ]
    for text, expected in samples:
        actual = has_time_expression(text)
        mark = "OK" if actual == expected else "NG"
        print(f"[{mark}] {text!r} → {actual}（期待: {expected}）")
