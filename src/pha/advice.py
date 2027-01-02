"""Morning advice written by the configured LLM from aggregated values (off by default).

The roles follow the structure of Google's personal health agent research: read the
numbers, check them against established guidance, then coach one or two small actions.
Only aggregated values are sent; the request and reply are logged like explanations.
"""
from contextlib import closing
import json

import pandas as pd

from . import correlate, events, features, ingest, llm, report, resources

# Summaries of public guidance, kept short and conservative. Sources:
# 厚生労働省「健康づくりのための睡眠ガイド2023」「健康づくりのための身体活動・運動ガイド2023」.
GUIDELINES = """\
- 睡眠（厚生労働省 睡眠ガイド2023）：成人は個人差を前提に6時間以上を目安として必要な睡眠時間を確保する。
  高齢者は寝床で過ごす時間が8時間以上にならないようにする。睡眠で休養がとれている感覚（睡眠休養感）を大切にする。
  カフェインは1日400mgを超えると眠りにくくなる可能性がある。眠るための飲酒（寝酒）や晩酌での深酒、
  就寝直前の夜食は睡眠の質を下げる可能性がある。朝の光、日中の活動、規則正しい起床時刻、
  暗く静かで快適な寝室が良い睡眠を助ける。
- 身体活動（厚生労働省 身体活動・運動ガイド2023、成人）：今より少しでも多く体を動かす。
  歩行またはそれと同等以上の身体活動を1日60分以上（1日約8,000歩以上が目安）。
  息が弾み汗をかく程度の運動を週60分以上。筋力トレーニングを週2〜3日。座りっぱなしの時間が長くなりすぎないようにする。
- 回復の指標：心拍変動の低下や安静時心拍数の上昇は、睡眠不足、疲労、飲酒、体調の変化などと同時に起きやすい。
  1日だけの変化より、数日続く変化を重視する。"""

PROMPT = """あなたは、ウェアラブル機器の記録をもとに毎朝ひとことの助言を書く健康コーチです。
次の3段階で考え、最終的な文章だけを出力してください。
1. データを読む：今朝の値と普段との差、直近2週間の推移、本人のデータで見つかった傾向を確認する。
2. 根拠と照らす：下の指針の要点と、本人のデータの両方に合う内容だけを選ぶ。どちらにもない一般論は書かない。
3. 行動に落とす：今日できる小さな行動を1〜2個に絞る。本人が取り組み中の提案や実験があれば、それを優先して後押しする。

書き方：
- 最初に、今朝の状態を1文でまとめる（例：「睡眠は十分ですが、心拍変動が普段より低めです」）。
- 続けて「今日の行動」を1〜2個、箇条書きで書く。各項目の末尾に（根拠：…）として、使った数値か指針を短く添える。
- 数値は渡された表記のまま引用し、桁や単位を変えない。英語の項目名、JSON の書き方を本文に書かない。
- 因果は断定せず「〜と重なっています」「〜の可能性」と書く。生活習慣の記録や本人の傾向がなければ触れない。
- 診断、病名、薬、治療、サプリメントには触れない。体調が悪い記録や、数日続く大きな変化があれば、無理をせず休むよう勧め、
  気になる症状があれば医療機関に相談するよう一言添える。
- データ品質の注意（装着不足など）があれば、その指標に基づく助言は控えめにする。
- 日本語で250字以内。見出しは付けない。Markdown は箇条書きの「- 」だけを使う。

指針の要点：
{guidelines}"""

TREND = ("tst_min", "efficiency_pct", "sleep_score", "recovery_score", "hrv", "rhr",
         report.BED, "steps", "exercise_min")
OUTCOMES = ("hrv", "rhr", "efficiency_pct", "sleep_score")
EVENT_KINDS = ("caffeine", "alcohol", "late_meal", "stress", "nap_note", "exercise_note")
TREND_DAYS = 14


def enabled(paths) -> bool:
    try:
        config = llm._load(paths)
    except ValueError:
        return False
    return config.get("consent") is True and config.get("advice") is True


def set_enabled(paths, on: bool):
    """Turn the morning advice on or off. Requires the explanation consent first."""
    from datetime import UTC, datetime
    config = llm._load(paths)
    if on and config.get("consent") is not True:
        raise ValueError(llm.DISABLED)
    config.update(advice=on, advice_consented_at=datetime.now(UTC).isoformat() if on else None)
    llm.write_config(paths, config)


def _trend(frame, end):
    recent = frame.loc[end - pd.Timedelta(days=TREND_DAYS - 1): end]
    result = {}
    for key in TREND:
        if key not in recent:
            continue
        values = [f"{day:%m/%d} {report._fmt(key, value)}"
                  for day, value in recent[key].items() if pd.notna(value)]
        if values:
            result[report.LABEL[key]] = values
    return result


def _patterns(frame):
    found = []
    pairs = correlate.correlations(frame)
    for row in pairs[pairs.status == "candidate"].itertuples():
        found.append(f"{row.description}（順位相関 {row.rho:+.2f}、{row.n:.0f}日分。傾向の候補で、因果は不明）")
    for kind in EVENT_KINDS:
        column = kind + "_count"
        if column not in frame or not (frame[column] > 0).any():
            continue
        name = events.KINDS[kind].name
        compared = False
        for outcome in OUTCOMES:
            result = correlate.compare_event(frame, kind, outcome, lag=1)
            if result["status"] != "ok":
                continue
            compared = True
            low, high = result["ci_low"], result["ci_high"]
            clear = "はっきりした差" if not (low <= 0 <= high) else "はっきりしない差"
            found.append(
                f"{name}を記録した日の翌日の{report.LABEL[outcome]}は、記録のない日と比べて中央値で "
                f"{report._fmt(outcome, result['difference'], True)}（{clear}。記録あり"
                f"{result['with']['n']}日、なし{result['without']['n']}日）")
        if not compared:
            days = int((frame[column] > 0).sum())
            found.append(f"{name}の記録は{days}日分で、翌日の指標と比べるにはまだ少ない")
    return found or "まだ見つかっていません（記録が増えると分かるようになります）"


def _plans(conn):
    rows = conn.execute("""SELECT title, intervention, outcome, start_date, end_date, status
                           FROM experiments WHERE status IN ('planned', 'running')
                           ORDER BY start_date""").fetchall()
    plans = [f"実験「{title}」（{'実施中' if status == 'running' else '予定'}、{start}〜{end}）："
             f"{intervention}。見る指標は{features.FEATURE_LABELS.get(outcome, outcome)}"
             for title, intervention, outcome, start, end, status in rows]
    plans += ["取り組み中の提案：" + text for (text,) in conn.execute(
        "SELECT text FROM suggestions WHERE status='accepted' ORDER BY id DESC LIMIT 5")]
    return plans or "なし"


def payload(conn, summary) -> dict:
    """The readable, validated data sent with the advice request."""
    llm._validate(summary, llm._schema("daily"))
    zone = resources.local_zone()
    data = llm.to_readable(summary, "daily", zone=zone)
    if summary.get("error") or not summary.get("date"):
        raise ValueError("今朝のレポートがないため助言を作れません")
    frame = correlate.analysis_table(conn)
    end = pd.Timestamp(summary["date"])
    data["直近2週間の推移（睡眠は起床日、活動はその日の値）"] = _trend(frame, end) or "記録なし"
    data["本人のデータで見つかった傾向"] = _patterns(frame.loc[:end])
    data["取り組み中の実験と提案"] = _plans(conn)
    llm._check_readable(data)
    return data


def messages(conn, summary) -> list:
    return [dict(role="system", content=PROMPT.format(guidelines=GUIDELINES)),
            dict(role="user", content=json.dumps(payload(conn, summary), ensure_ascii=False,
                                                 allow_nan=False))]


def path(paths, day):
    return paths.output_dir / "reports" / f"advice-{day}.md"


def latest(paths):
    """The newest saved advice as (wake date, text), or None."""
    days = sorted(p.stem.removeprefix("advice-") for p in path(paths, "x").parent.glob("advice-*.md"))
    for day in reversed(days):
        if (text := load(paths, day)) is not None:
            return day, text
    return None


def load(paths, day):
    try:
        return path(paths, day).read_text("utf-8").strip()
    except OSError:
        return None


def create(paths, summary, refresh=False):
    """Write and save the advice for the summary's date, reusing a saved one.

    Returns the text, or None when advice is off. Raises ValueError on failure.
    """
    if not enabled(paths):
        return None
    day = summary["date"]
    if not refresh and (saved := load(paths, day)) is not None:
        return saved  # Never send twice for the same morning.
    with closing(ingest.connect(paths)) as conn:
        request = messages(conn, summary)
    result = llm.send(paths, request)
    text = result["text"].strip()
    target = path(paths, day)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(text + "\n", "utf-8")
    tmp.replace(target)
    return text


def preview(paths, summary_day=None):
    """What would be sent this morning, for the consent screen."""
    import sqlite3
    path = paths.db_dir / ingest.DB_FILENAME
    if not path.is_file():
        raise ValueError("データがまだありません")
    # Read only: showing the preview must not create or change the database.
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        summary = report.daily_summary(conn, summary_day)
        return messages(conn, summary)



def register(subparsers):
    parser = subparsers.add_parser("advice", help="毎朝の助言（既定は無効。有効にすると毎朝集計値を AI に送ります）")
    parser.add_argument("action", choices=("status", "preview", "enable", "disable", "today"))
    parser.add_argument("--yes", action="store_true", help="enable の確認を省きます")

    def handler(args):
        from .config import get_paths
        paths = get_paths()
        try:
            if args.action == "status":
                print("有効" if enabled(paths) else "無効")
            elif args.action == "preview":
                print(json.dumps(preview(paths), ensure_ascii=False, indent=2))
            elif args.action == "enable":
                print("毎朝メールを作るときに1回、今朝の集計、直近2週間の推移、本人の傾向、"
                      "取り組み中の実験と提案を、AI による説明と同じ送信先に送ります。"
                      "内容は pha advice preview で確認できます。")
                if not (args.yes or input("同意しますか [y/N] ").strip().lower() == "y"):
                    print("変更しませんでした")
                    return 1
                set_enabled(paths, True)
                print("有効")
            elif args.action == "disable":
                set_enabled(paths, False)
                print("無効")
            else:
                with closing(ingest.connect(paths)) as conn:
                    summary = report.daily_summary(conn)
                text = create(paths, summary)
                print(text if text is not None else "無効です（pha advice enable で有効にできます）")
            return 0
        except (ValueError, OSError, EOFError) as exc:
            print(str(exc) if isinstance(exc, ValueError) else "処理できませんでした", file=__import__("sys").stderr)
            return 1

    parser.set_defaults(handler=handler)
