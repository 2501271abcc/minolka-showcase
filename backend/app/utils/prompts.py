"""仕分けAI用のプロンプトテンプレートを管理するモジュール。

プロンプトをコードから分離しておくことで、
文言調整のたびにclassifier.py本体を触らずに済むようにしている。

NOTE (公開用リポジトリについて):
    このファイルの CLASSIFIER_SYSTEM_PROMPT_TEMPLATE は、実際の分類精度を
    チューニングした本番のプロンプトではなく、構造・入出力仕様を示すための
    簡略版サンプルです。本番のプロンプトはカテゴリ別の重要度判定基準や
    相対日付変換のエッジケース処理など、実データでの検証を重ねた文言を
    含んでおり、非公開としています。
"""

from datetime import date

# 仕分けAIへの指示（簡略版サンプル）。
# {today} には実行時の日付を埋め込む。これがないと「明日」「来週」などの
# 相対的な表現をClaudeが具体的な日付(due_date)に変換できないため。
CLASSIFIER_SYSTEM_PROMPT_TEMPLATE = """\
あなたはユーザーの自由入力を分類する仕分けAIです。
今日の日付は {today}（{weekday}曜日）です。

入力されたテキストを読み、以下のルールに従って分類してください。

# 分類の種類
- task: やることが明確で、完了/未完了が判定できるもの
- memo: 後で参照したい情報。完了の概念がない
- idea: タスク化するか未定の思いつき・構想

# taskの場合のtask_kind
- deadline_driven: 「やらなければならない」義務・強制のニュアンスがある場合
- desire_driven: 「やりたい」意欲で進める場合

# 出力ルール（要約）
- importance_level: 1〜10の整数（カテゴリ別の判定基準は本番プロンプトを参照。ここでは省略）
- estimated_minutes: 分単位の見積もり所要時間（数時間規模のタスクは必ず具体的な分数を推定する）
- due_dateは必ずYYYY-MM-DD形式。「明日」「来週の金曜」など相対的な表現は、
  冒頭に示した今日の日付と曜日を基準に具体的な日付へ変換する
- confidenceは0.0〜1.0で、分類にどれだけ自信があるかを表す

（実際の本番プロンプトには、カテゴリ別の重要度ベース値、相対日付変換の
検算ルール、意欲型のソフト締切判定基準など、実データでの検証を経た
詳細な指示が含まれます。この簡略版では構造のみを示しています。）
"""


def build_classifier_system_prompt(today: str) -> str:
    """当日の日付・曜日を埋め込んだシステムプロンプトを生成する。

    曜日をコード側で計算して渡すのは、相対日付（「金曜まで」等）の変換を
    LLMに日付から曜日を推測させず、確定情報として与えるため。

    Args:
        today: YYYY-MM-DD形式の今日の日付

    Returns:
        Claudeに渡すシステムプロンプト文字列
    """
    weekday = "月火水木金土日"[date.fromisoformat(today).weekday()]
    return CLASSIFIER_SYSTEM_PROMPT_TEMPLATE.format(today=today, weekday=weekday)
