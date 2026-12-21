"""Explainable suggestions and user feedback."""
import json
import sys
from contextlib import closing
from datetime import UTC, date, datetime, timedelta

import pandas as pd

from pha import fmt

from . import anomaly, correlate, events, ingest
from .config import get_paths
from .resources import local_zone

STATUS = {"new": "新規", "accepted": "採用", "dismissed": "見送り", "done": "完了"}


def _today():
    return datetime.now(local_zone()).date()


def _now():
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _sleep(c):
    values = c.week.tst_min.dropna()
    if len(values) and values.median() < 420:
        return f"睡眠時間の中央値 {fmt.duration(values.median())}（{len(values)}夜、7時間未満）"


def _bedtime(c):
    values = c.week.onset_local_clock_min.dropna()
    if values.std() > 60:
        return f"就寝時刻の標準偏差 {fmt.duration(values.std())}（{len(values)}夜、1時間超）"


def _recovery(c):
    a, b = c.week.recovery_score.iloc[-2:]
    if a < 50 and b < 50:
        return f"直近2日の回復スコア {a:g}点、{b:g}点（連続50点未満）"
    for r in anomaly.detect(c.table).itertuples():
        if r.kind == "sustained" and "hrv" in r.metrics and pd.Timestamp(r.end_date) == c.day:
            return f"{r.start_date}から{r.message}（標準化値が−1.5以下の測定が3日以上）"


def _association(c, r):
    return (f"{c.table.index.min().date()}〜{c.day.date()}、{r.description}、"
            f"遅れ{r.lag}日、{r.n}組、順位相関 {r.rho:.2f}、q値（補正後のp値） {r.q:.3f}。"
            "因果関係は不明です。")


def _late(c):
    # Sleep clock starts at noon before wake date. Exercise clock starts at midnight.
    gap = c.week.onset_local_clock_min + 720 - c.table.last_exercise_end_clock_min.shift().reindex(c.week.index)
    n = gap.between(0, 120).sum()
    if n >= 3:
        reason = f"就寝前2時間以内に最後の運動が終了した夜が{n}日（3日以上）"
        for r in c.pairs.itertuples():
            if r.x == "last_exercise_end_clock_min" and pd.notna(r.rho):
                reason += "。" + _association(c, r)
        return reason


ACTIONS = {
    "tst_min": "睡眠時間を長くするために就寝を早める",
    "deep_pct": "深い睡眠の割合が変わるかを見るために就寝前にくつろぐ時間を設ける",
    "onset_local_clock_min": "就寝を早める",
    "azm": "活動量を変えるために散歩の時間を設ける",
    "exercise_min": "運動時間を少し延ばす",
    "hr_zone_vigorous_min": "強い運動の時間を短くする",
    "steps": "歩数を増やすために少し多めに歩く",
    "last_exercise_end_clock_min": "運動を早めに終える",
    "midpoint_sd_min": "睡眠の中間時刻のばらつきを減らすために就寝・起床時刻をそろえる",
    "caffeine_amount": "カフェインの摂取量を減らす",
    "caffeine_last_clock_min": "最後にカフェインをとる時刻を早める",
    "alcohol_amount": "飲酒量を減らす",
    "late_meal_count": "遅い時間の食事を避ける",
}


def _candidate(c):
    for r in c.pairs.itertuples():
        if r.status == "candidate":
            morning = "翌朝" if r.lag else "同じ朝"
            outcome = correlate.LABELS[r.y].split("（")[0]
            return (_association(c, r) + "傾向の候補（q値（補正後のp値）が0.1未満）。"
                    f"試しの案：{ACTIONS[r.x]}日を14日続け、"
                    f"{morning}の{outcome}を直前14日と比べる"
                    f"（--outcome {r.y} --lag {r.lag}）。"
                    "移動・体調などの影響が混ざっていないかを記録で確かめてから計画してください。")


def _log(c):
    if c.count == 0:
        return "生活習慣の記録が直近14日間で0件"


RULES = [
    ("sleep_short", _sleep, "就寝を15〜30分早める日を週に数日つくってみる"),
    ("bedtime_irregular", _bedtime, "就寝・起床の時刻を毎日そろえてみる"),
    ("recovery_low_streak", _recovery, "強い運動を控えめにし、睡眠時間を確保する日をつくる"),
    ("late_exercise", _late, "運動を少し早い時間に"),
    ("candidate_followup", _candidate, "この傾向を確かめる試しを計画する"),
    ("log_more", _log, "カフェイン、飲酒、遅い食事、ストレス、体調から1〜2種類を選んで記録してみる"),
]


class _Context:
    def __init__(self, conn, day):
        self.day = pd.Timestamp(day)
        self.table = correlate.analysis_table(conn, end=day)
        self.week = self.table.reindex(pd.date_range(end=day, periods=7))
        self.pairs = correlate.correlations(self.table)
        self.count = len(events.list_events(conn, day - timedelta(days=13), day))


def list_suggestions(conn, status=None):
    cursor = conn.execute("""SELECT * FROM suggestions WHERE ? IS NULL OR status=?
                             ORDER BY id DESC""", (status, status))
    keys = [col[0] for col in cursor.description]
    return [dict(zip(keys, row)) for row in cursor]


def generate(conn, day=None, context=None):
    day = _today() if day is None else date.fromisoformat(str(day))
    context = context or _Context(conn, day)
    ids = set()
    with conn:
        for rule, check, text in RULES:
            reason = check(context)
            if not reason:
                continue
            days = {"log_more": 14}.get(rule, 7)
            period = f"{day - timedelta(days=days-1)}〜{day}"
            if rule == "candidate_followup" or rule == "recovery_low_streak":
                period = f"{day}時点"
            evidence = json.dumps({"期間": period, "根拠": reason}, ensure_ascii=False)
            cursor = conn.execute("""INSERT OR IGNORE INTO suggestions
                (rule_id,created_date,text,evidence_json,updated_utc)
                SELECT ?,?,?,?,? WHERE NOT EXISTS (
                    SELECT 1 FROM suggestions WHERE rule_id=? AND status='dismissed'
                    AND dismissed_date>=?)""",
                (rule, day.isoformat(), text, evidence, _now(), rule,
                 (day - timedelta(days=14)).isoformat()))
            if cursor.rowcount:
                ids.add(cursor.lastrowid)
    return [r for r in list_suggestions(conn, "new") if r["id"] in ids]


def _update(conn, id, fields, values, note):
    with conn:
        if not conn.execute(f"""UPDATE suggestions SET {fields},
                user_note=coalesce(?,user_note), updated_utc=? WHERE id=?""",
                (*values, note, _now(), id)).rowcount:
            raise ValueError("指定された提案がありません")


def rate(conn, id, rating, note=None):
    if rating not in (-1, 0, 1, None):
        raise ValueError("評価は−1、0、1を指定してください")
    _update(conn, id, "rating=?", (rating,), note)


def set_status(conn, id, status, note=None):
    if status not in STATUS:
        raise ValueError("不明な状態です")
    dismissed = _today().isoformat() if status == "dismissed" else None
    _update(conn, id, "status=?, dismissed_date=?", (status, dismissed), note)


def _run(args):
    try:
        with closing(ingest.connect(get_paths())) as conn:
            if args.action in (None, "generate"):
                rows = generate(conn)
            elif args.action == "list":
                rows = list_suggestions(conn)
            else:
                if args.action == "rate":
                    rate(conn, args.id, args.rating, args.note)
                else:
                    status = {"accept": "accepted", "dismiss": "dismissed", "done": "done"}
                    set_status(conn, args.id, status[args.action], args.note)
                rows = [r for r in list_suggestions(conn) if r["id"] == args.id]
            if not rows:
                print("該当する提案はありません")
            for r in rows:
                print(r["id"], STATUS[r["status"]], r["text"], "評価",
                      r["rating"] if r["rating"] is not None else "未評価", r["user_note"] or "")
                for key, value in json.loads(r["evidence_json"]).items():
                    print(" ", key, value)
    except ValueError as exc:
        print("エラー", exc, file=sys.stderr)
        return 1
    return 0


def register(subparsers):
    parser = subparsers.add_parser("suggest", help="生活習慣の提案")
    parser.set_defaults(handler=_run)
    commands = parser.add_subparsers(dest="action")
    commands.add_parser("generate")
    commands.add_parser("list")
    for name in ("accept", "dismiss", "done", "rate"):
        cmd = commands.add_parser(name)
        cmd.add_argument("id", type=int)
        cmd.add_argument("--note")
        if name == "rate":
            group = cmd.add_mutually_exclusive_group(required=True)
            group.add_argument("--good", dest="rating", action="store_const", const=1)
            group.add_argument("--bad", dest="rating", action="store_const", const=-1)
