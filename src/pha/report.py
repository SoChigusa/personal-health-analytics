"""Local reports built from structured measurements and scores."""

import json
import math
import sys
from contextlib import closing
from datetime import date
from html import escape
from pathlib import Path

import pandas as pd

from pha import fmt

from . import (
    anomaly,
    baseline,
    correlate,
    events,
    features,
    recovery,
    resources,
    sleep,
    sleep_score,
    wear,
)
from .config import get_paths
from .ingest import connect

DAY = pd.Timedelta(days=1)
BED = "onset_local_clock_min"
WAKE = "wake_local_clock_min"
LAST = "last_exercise_end_clock_min"
SLEEP = (
    "tst_min",
    "efficiency_pct",
    "waso_min",
    "deep_pct",
    "rem_pct",
    BED,
    WAKE,
    "sleep_score",
)
ACTIVITY = ("steps", "active_kcal", "exercise_min", "azm", LAST)
WEEK = (
    "tst_min",
    "efficiency_pct",
    "sleep_score",
    "recovery_score",
    *baseline.METRICS,
    "steps",
    "azm",
    BED,
    "bedtime_sd_min",
)
LABEL = {k: v.split("（")[0] for k, v in features.FEATURE_LABELS.items()}
LABEL.update(wake_local_clock_min="起床時刻・現地", bedtime_sd_min="就寝時刻の標準偏差")
UNIT = dict(features.FEATURE_UNITS, bedtime_sd_min="分")
FLAGS = {
    "low_wear": "夜間の装着不足",
    "fragmented": "複数の睡眠記録",
    "short_night": "短い睡眠",
    "no_stages": "睡眠段階の記録不足",
    "tz_change": "時差の変化",
}
COMPONENT_NAMES = {
    "sleep": {"duration": "時間", "continuity": "連続性", "architecture": "段階構成", "regularity": "規則性"},
    "recovery": {"hrv": "心拍変動", "rhr": "安静時心拍数", "sleep": "睡眠", "rr": "呼吸数", "temp": "皮膚温"},
}
NOTICE = "医療的な評価ではありません"


def _clean(x):
    if isinstance(x, dict):
        return {k: _clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_clean(v) for v in x]
    if pd.isna(x):
        return None
    if isinstance(x, pd.Timestamp):
        return str(x.date())
    if hasattr(x, "item"):
        x = x.item()
    return None if isinstance(x, float) and not math.isfinite(x) else x


def _base(conn, nights, requested):
    day = (
        requested
        if requested is not None
        else (nights.sleep_date.iloc[-1] if not nights.empty else None)
    )
    end = pd.Timestamp(day).normalize() if day is not None else None
    return end, dict(
        date=end,
        units={k: UNIT.get(k, "分") for k in sorted(set(SLEEP + ACTIVITY + WEEK))},
        clock_origin={BED: "前日正午", WAKE: "前日正午", LAST: "現地の午前0時"},
        score_versions=dict(
            sleep=sleep_score.SCORE_VERSION, recovery=recovery.SCORE_VERSION
        ),
        data_quality=dict(
            last_sync_utc=conn.execute(
                "SELECT max(last_run_utc) FROM sync_state WHERE last_status='success'"
            ).fetchone()[0]
        ),
    )


def _anomalies(frame, start, end):
    rows = anomaly.detect(frame, export=True)
    return [
        r
        for r in rows.to_dict("records")
        if r["start_date"] <= end and r["end_date"] >= start
    ]


def _clock(k, v):
    if pd.isna(v):
        return None
    h, m = divmod(round(v + (720 if k in (BED, WAKE) else 0)) % 1440, 60)
    return f"{h:02}:{m:02}"


def _comparison(value, center, z=None):
    return dict(
        value=value,
        baseline=center,
        z=z,
        delta=value - center if pd.notna(value) and pd.notna(center) else None,
    )


def _compare(frame, day, keys, days):
    history = frame.loc[day - days * DAY : day - DAY]
    row = frame.reindex([day]).iloc[0]
    result = {}
    for k in keys:
        series = history[k].dropna()
        result[k] = dict(
            _comparison(row[k], series.median() if len(series) else None), n=len(series)
        )
    return result


def _parts(row, weights):
    return {k: row[k + "_score"] for k in weights}


def daily_summary(conn, day=None) -> dict:
    by_day = wear.minutes(conn)
    nights = sleep.nights(conn, by_day=by_day)
    end, report = _base(conn, nights, day)
    if end is None or str(end.date()) not in set(nights.sleep_date):
        return _clean(dict(report, error="対象の起床日に睡眠記録がありません。"))
    i = nights.index[nights.sleep_date == str(end.date())][0]
    night = nights.loc[i]
    scored = sleep_score.score_nights(nights, sleep.regularity(nights)).loc[i]
    row = (
        recovery.score_days(baseline.load_daily(conn), nights)
        .set_index("date")
        .loc[end]
    )
    frame = features.build_features(conn, nights=nights, by_day=by_day)
    frame[WAKE] = nights.set_index(pd.to_datetime(nights.sleep_date))[WAKE]
    prev = end - DAY
    sm = _compare(frame, end, SLEEP, 14)
    am = _compare(frame, prev, ACTIVITY, 28)
    rm = {
        k: dict(_comparison(row[k], row[k + "_center"], row[k + "_z"]), n=row[k + "_n"])
        for k in baseline.METRICS
    }
    report["sleep"] = dict(
        score=scored.score,
        components=_parts(scored, sleep_score.WEIGHTS),
        metrics=sm,
        flags=night["flags"],
        bedtime_local=night.bedtime_local.isoformat(),
        waketime_local=night.waketime_local.isoformat(),
        bedtime=night.bedtime_local.strftime("%H:%M"),
        waketime=night.waketime_local.strftime("%H:%M"),
        **{k: sm[k]["value"] for k in SLEEP[:5]},
    )
    report["recovery"] = dict(
        score=row.score,
        components=_parts(row, recovery.WEIGHTS),
        metrics=rm,
        status=row.status,
        notes=row.notes,
        days_needed=row.days_needed,
    )
    report["activity"] = dict(
        date=prev,
        exercises=features.exercises(conn, prev.date(), prev.date()),
        metrics=am,
        last_exercise_end=_clock(LAST, am[LAST]["value"]),
        **{k: am[k]["value"] for k in ACTIVITY[:-1]},
    )
    report["events"] = (
        events.list_events(conn, prev.date(), end.date())
        .drop(columns=["note", "created_utc", "id"])
        .to_dict("records")
    )
    report["anomalies"] = _anomalies(frame, end, end)
    missing = [
        k
        for k, m in (sm | rm | am).items()
        if pd.isna(m["value"]) and not (k == LAST and am["exercise_min"]["value"] == 0)
    ]
    if pd.isna(row.score):
        missing.append("recovery_score")
    report["data_quality"].update(
        transitions=_transitions(conn, prev, end),
        previous_wear_hours=frame.wear_hours.get(prev),
        sleep_record_hours=night.time_in_bed_min / 60,
        night_wear_hours=night.time_in_bed_min * night.wear_coverage_pct / 6000,
        night_coverage_pct=night.wear_coverage_pct,
        missing=missing,
    )
    report = _clean(report)
    changes = []
    for k, m in report["recovery"]["metrics"].items():
        if m["z"]:
            up = m["z"] > 0
            changes.append(
                dict(
                    m,
                    metric=k,
                    direction="up" if up else "down",
                    text=f"{LABEL[k]}は普段より{'高め' if up else '低め'}です（z {m['z']:+.1f}）。",
                )
            )
    report["highlights"] = sorted(changes, key=lambda m: -abs(m["z"]))[:3]
    return report


def _stat(frame, k):
    values = frame[BED if k == "bedtime_sd_min" else k].dropna()
    if values.empty:
        return math.nan
    return values.std() if k == "bedtime_sd_min" else values.median()


def _transitions(conn, start, end):
    modes = features.offsets(conn)
    return [f"{day.date()} 時差の変化：{change}" for day in pd.date_range(start, end)
            if (change := features.transition(modes, day))]


def weekly_summary(conn, end=None) -> dict:
    by_day = wear.minutes(conn)
    nights = sleep.nights(conn, by_day=by_day)
    end, report = _base(conn, nights, end)
    if end is None:
        return _clean(
            dict(report, error="睡眠記録がなく、集計の最終日を決められません。")
        )
    start = end - 6 * DAY
    frame = correlate.analysis_table(conn, history=features.build_features(conn, nights=nights, by_day=by_day))
    week = frame.reindex(pd.date_range(start, end))
    if not nights.sleep_date.between(str(start.date()), str(end.date())).any():
        return _clean(dict(report, error="対象の7日間に睡眠記録がありません。"))
    metrics = {}
    for k in WEEK:
        value = _stat(week, k)
        entry = dict(median=value, n=week[BED if k == "bedtime_sd_min" else k].count())
        for days in (7, 28):
            history = frame.loc[start - days * DAY : start - DAY]
            center = _stat(history, k)
            entry[f"previous_{days}"] = center
            entry[f"delta_{days}"] = value - center
            entry[f"n_{days}"] = history[BED if k == "bedtime_sd_min" else k].count()
        metrics[k] = entry
    scores = week.recovery_score.dropna()
    for name, func in (("best_day", scores.idxmax), ("worst_day", scores.idxmin)):
        report[name] = None if scores.empty else dict(date=func(), score=scores[func()])
    pairs = correlate.correlations(frame)
    totals = {}
    for item in features.exercises(conn, start.date(), end.date()):
        group = totals.setdefault(item["name"], dict(name=item["name"], count=0, minutes=0))
        group["count"] += 1
        group["minutes"] += item["minutes"]
    report.update(
        exercise_totals=list(totals.values()),
        start=start,
        end=end,
        metrics=metrics,
        anomalies=_anomalies(frame, start, end),
        events=events.list_events(conn, start.date(), end.date())
        .kind.value_counts()
        .to_dict(),
        correlations=pairs[pairs.status == "candidate"].to_dict("records"),
    )
    report["data_quality"].update(
        transitions=_transitions(conn, start, end),
        low_wear_days=(week.wear_hours < 20).sum(),
        missing_wear_days=week.wear_hours.isna().sum(),
        missing={
            k: 7 - m["n"]
            for k, m in metrics.items()
            if m["n"] < 7 and k != "bedtime_sd_min"
        },
    )
    return _clean(report)


def _fmt(k, value, delta=False):
    if pd.isna(value):
        return "—"
    if k in (BED, WAKE, LAST):
        if not delta:
            return _clock(k, value)
        unit = "分"
    else:
        unit = UNIT[k]
    if delta and unit == "%":
        unit = "ポイント"
    if unit in ("分", "時間", "点"):
        return fmt.amount(value, unit, delta)
    precision = 0 if unit in ("歩", "kcal") else 1
    sign = "+" if delta else ""
    return f"{value:{sign}.{precision}f}{unit}"


def _lead(k, m, weekly):
    value, center, diff = (
        (m["median"], m["previous_7"], m["delta_7"])
        if weekly
        else (m["value"], m["baseline"], m["delta"])
    )
    ref = "前7日" if weekly else "普段"
    comparison = (
        f"{ref}の基準データ不足"
        if center is None
        else f"{ref} {_fmt(k,center)}、差 {_fmt(k,diff,True)}"
    )
    return f"- {LABEL[k]} {_fmt(k,value)}（{comparison}）"


def _table(lines, headers, rows):
    lines.extend(["", "| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)])
    lines.extend("| " + " | ".join(map(str, row)) + " |" for row in rows)
    lines.append("")


def _daily(lines, s):
    lines.append("## 前夜の睡眠と回復・前日の活動")
    lines.append(
        "普段の基準は睡眠が起床日前14日、回復が前28日、活動が活動日前28日の中央値です。"
    )
    rows = []
    for section in ("sleep", "recovery", "activity"):
        for k, m in s[section]["metrics"].items():
            rows.append(
                [
                    LABEL[k],
                    _fmt(k, m["value"]),
                    _fmt(k, m["baseline"]),
                    _fmt(k, m["delta"], True),
                    m["n"],
                    "—" if m["z"] is None else f"{m['z']:+.1f}",
                ]
            )
    _table(lines, ["指標", "値", "基準", "差", "基準の日数", "普段からの離れ具合（z）"], rows)
    if items := s["activity"].get("exercises"):
        lines.extend(["", "### 前日の運動", ""])
        lines.extend("- " + features.exercise_text(item) for item in items)
        lines.append("")
    r = s["recovery"]
    lines.append(f"回復スコア {_fmt('recovery_score',r['score'])}")
    for section, names in COMPONENT_NAMES.items():
        title = "睡眠" if section == "sleep" else "回復"
        lines.append(
            f"- {title}の内訳　"
            + "、".join(
                name + " " + _fmt("sleep_score", s[section]["components"][key])
                for key, name in names.items()
            )
        )
    if r["status"] == "learning":
        lines.append(
            f"- 回復の基準を計算するにはあと{int(r['days_needed'])}日分の記録が必要です。"
        )
    elif r["status"] == "partial":
        lines.append("- 回復の評価に使える指標は一部のみです。")
    remaining = {m["metric"]: m for m in s["highlights"]}
    for note in r["notes"]:
        scores = []
        for key in list(remaining):
            name = "皮膚温" if key == "temp" else LABEL[key]
            if name in note:
                label = name + " " if "ともに" in note else ""
                scores.append(f"{label}z {remaining.pop(key)['z']:+.1f}")
        lines.append("- " + note + ("（" + "、".join(scores) + "）" if scores else ""))
    lines.extend("- " + m["text"] for m in remaining.values())
    if s["events"]:
        lines.extend(["", "### 前日と当日の生活習慣の記録", ""])
    for e in s["events"]:
        parts = [e["date"][5:].replace("-", "/"), e["time"], events.KINDS[e["kind"]].name]
        if e["amount"] is not None:
            parts.append(fmt.amount(e["amount"], e["unit"]))
        lines.append("- " + " ".join(filter(None, parts)))


def _weekly(lines, s):
    lines.extend(
        [
            "## 期間別の比較",
            "各期間の中央値と記録日数です。就寝時刻のばらつきには標本標準偏差を使います。前28日は今週を含みません。",
        ]
    )
    rows = []
    for k, m in s["metrics"].items():
        row = [LABEL[k], _fmt(k, m["median"]), m["n"]]
        for d in (7, 28):
            row.extend(
                [
                    _fmt(k, m[f"previous_{d}"]),
                    m[f"n_{d}"],
                    _fmt(k, m[f"delta_{d}"], True),
                ]
            )
        rows.append(row)
    _table(
        lines,
        ["指標", "今週", "日数", "前7日", "日数", "差", "前28日", "日数", "差"],
        rows,
    )
    if totals := s.get("exercise_totals"):
        lines.extend(["", "### 運動の種類別の回数と合計時間", ""])
        lines.extend(f"- {t['name']} {t['count']}回 {fmt.duration(t['minutes'])}" for t in totals)
        lines.append("")
    for key, title in (("best_day", "最高"), ("worst_day", "最低")):
        if item := s[key]:
            lines.append(
                f"- 回復スコア{title}　{item['date']}（{fmt.integer(item['score'])}点）"
            )
    if s["events"]:
        lines.extend(["", "### 今週の生活習慣の記録", ""])
        lines.extend(f"- {events.KINDS[k].name} {n}件" for k, n in s["events"].items())
    lines.extend(["", "## 傾向の候補（全期間）"])
    for pair in s["correlations"]:
        lines.append(
            f"- {pair['description']}に関連の可能性（順位相関 {pair['rho']:.2f}、{pair['n']}日、補正後の確率 q {pair['q']:.3f}）"
        )
    if not s["correlations"]:
        lines.append("記録不足を含め、該当する組はありません。")


def render_markdown(summary, kind="daily") -> str:
    s = summary
    weekly = kind == "weekly"
    title = "週次" if weekly else "日次"
    period = s.get("date") or "日付未定"
    if "start" in s:
        period = s["start"] + "～" + period
    lines = [f"# {title}レポート　{period}", ""]
    if "error" in s:
        return "\n".join(lines + [s["error"], "", NOTICE])
    lines.append("## 要約")
    metrics = (
        s["metrics"]
        if weekly
        else (
            s["sleep"]["metrics"] | s["recovery"]["metrics"] | s["activity"]["metrics"]
        )
    )
    value, ref = ("median", "previous_7") if weekly else ("value", "baseline")
    priority = [
        "tst_min",
        "efficiency_pct",
        "sleep_score",
        "hrv",
        "rhr",
        "rr",
        "temp",
        "steps",
        BED,
        "azm",
    ]
    priority.sort(key=lambda k: (metrics[k][value] is None, metrics[k][ref] is None))
    for k in priority[:3]:
        lines.append(_lead(k, metrics[k], weekly))
    lines.append("")
    (_weekly if weekly else _daily)(lines, s)
    lines.extend(["", "## 逸脱と注意"])
    for a in s["anomalies"]:
        period = a["start_date"]
        if period != a["end_date"]:
            period += "～" + a["end_date"]
        lines.append(f"- {period}　{anomaly.display_message(a['message'])}")
    if not s["anomalies"]:
        lines.append("集計できた範囲で目立つ逸脱はありません。")
    q = s["data_quality"]
    sync = pd.to_datetime(q["last_sync_utc"], utc=True, errors="coerce")
    local = "不明"
    if pd.notna(sync):
        local = sync.tz_convert(resources.local_zone()).strftime("%Y-%m-%d %H:%M（現地）")
    lines.extend(["", "## データ品質", f"最終同期　{local}"])
    lines.extend("- " + t for t in q.get("transitions", []))
    if weekly:
        lines.append(
            f"- 装着20時間未満 {q['low_wear_days']}日、装着時間不明 {q['missing_wear_days']}日"
        )
    else:
        lines.append(
            f"- 推定装着時間　前日 {_fmt('wear_hours',q['previous_wear_hours'])}、"
            f"睡眠中 {_fmt('wear_hours', q['night_wear_hours'])}"
            f"（睡眠記録 {_fmt('wear_hours', q['sleep_record_hours'])}のうち）"
        )
        if (q["previous_wear_hours"] or 0) < 20:
            lines.append("- 前日の装着時間が20時間未満または不明です。")
        lines.extend("- " + FLAGS[f] for f in s["sleep"]["flags"])
    if q["missing"]:
        lines.append(
            "- 欠測・算出不可　"
            + "、".join(
                LABEL[k] + (f" {q['missing'][k]}日" if weekly else "")
                for k in q["missing"]
            )
        )
    lines.extend(["", "装着不足や欠測のある指標は解釈を控えてください。", "", NOTICE])
    return "\n".join(lines)


def render_html(markdown) -> str:
    lines = [
        '<!doctype html><html lang="ja"><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        "<title>健康レポート</title><style>body{max-width:64rem;margin:auto;padding:2rem;font:16px/1.7 sans-serif;color:#193743}h2{color:#17665d}table{display:block;overflow:auto;border-collapse:collapse}th,td{padding:.4rem;border:1px solid #bbc;white-space:nowrap}th{background:#e5f4ef}</style><body>",
    ]
    block = None
    for raw in markdown.splitlines() + [""]:
        line = escape(raw)
        tag = (
            "table" if line.startswith("|") else "ul" if line.startswith("- ") else None
        )
        first = tag != block
        if first:
            if block:
                lines.append(f"</{block}>")
            if tag:
                lines.append(f"<{tag}>")
            block = tag
        if tag == "table":
            if line.startswith("|---"):
                continue
            cell = "th" if first else "td"
            lines.append(
                "<tr>"
                + "".join(
                    f"<{cell}>{v.strip()}</{cell}>" for v in line.strip("|").split("|")
                )
                + "</tr>"
            )
        elif line:
            element = (
                "li"
                if tag
                else (
                    "h3" if line.startswith("### ") else "h2"
                    if line.startswith("## ")
                    else "h1" if line.startswith("# ") else "p"
                )
            )
            content = line.split(" ", 1)[1] if element != "p" else line
            lines.append(f"<{element}>{content}</{element}>")
    return "\n".join(lines + ["</body></html>"])


def _run(args):
    paths = get_paths()
    with closing(connect(paths)) as conn:
        s = (daily_summary if args.kind == "daily" else weekly_summary)(conn, args.day)
    explanation = None
    if args.show_payload or args.llm:
        from . import llm

        try:
            if args.show_payload:
                messages = llm.build_messages(s, args.kind)
                print(json.dumps(dict(summary=json.loads(messages[1]["content"]), messages=messages), ensure_ascii=False, indent=2))
                return 0
            explanation = llm.explain(s, args.kind, paths)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            if args.show_payload:
                return 1
        except OSError:
            print("LLM の送信記録を保存できませんでした", file=sys.stderr)
    out = args.out
    if args.format == "json":
        if explanation:
            s = dict(s, llm=explanation)
        content = json.dumps(s, ensure_ascii=False, indent=2, allow_nan=False)
    else:
        content = render_markdown(s, args.kind)
        if explanation:
            content += (
                f"\n\n## AI による説明（{explanation['model']}、{explanation['base_url']}）\n\n"
                "以下は LLM が上の数値から作成した文章です。誤りを含むことがあります。\n\n"
                + explanation["text"]
            )
        if args.format == "html":
            content = render_html(content)
            out = (
                out
                or paths.output_dir
                / "reports"
                / f"{args.kind}-{s['date'] or 'unknown'}.html"
            )
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(content + "\n", encoding="utf-8")
        print(out)
    else:
        print(content)
    return 0


def register(subparsers):
    commands = subparsers.add_parser("report").add_subparsers(
        dest="kind", required=True
    )
    for kind, option in (("daily", "--date"), ("weekly", "--end")):
        parser = commands.add_parser(kind)
        parser.add_argument(option, dest="day", type=date.fromisoformat)
        parser.add_argument("--format", choices=("md", "html", "json"), default="md")
        parser.add_argument("--out", type=Path)
        parser.add_argument("--llm", action="store_true", help="LLM による説明を付ける")
        parser.add_argument("--show-payload", action="store_true", help="送信せずに内容を表示")
        parser.set_defaults(handler=_run)


# --- Short summary at the top of the morning email -----------------------------------

GOOD_HIGH = {"hrv": True, "rhr": False, "rr": False}  # temp: either direction matters


def _md(day):
    d = pd.Timestamp(day)
    return f"{d.month}/{d.day}"


def headline(s, today=None) -> dict:
    """Plain-language summary of a daily report: a few numbers and a few sentences.

    Rule based (no LLM). Describes what was measured and what coincided with it,
    never causes or diagnoses.
    """
    out = dict(title=f"{_md(s['date'])} の朝のまとめ" if s.get("date") else "朝のまとめ",
               tiles=[], sentences=[], stale=None)
    if today is not None and s.get("date") and pd.Timestamp(s["date"]).date() < today:
        sync = pd.to_datetime(s.get("data_quality", {}).get("last_sync_utc"), utc=True,
                              errors="coerce")
        when = ("最終同期 " + sync.tz_convert(resources.local_zone()).strftime("%m/%d %H:%M")
                if pd.notna(sync) else "同期に成功した記録がありません")
        out["stale"] = (f"このレポートは {_md(s['date'])} の朝までのデータです。"
                        f"それ以降のデータが届いていません（{when}）。")
    if "error" in s:
        out["sentences"].append(s["error"])
        return out
    empty = dict(value=None, baseline=None, delta=None, z=None)

    def metrics(section):
        found = (s.get(section) or {}).get("metrics") or {}
        return lambda k: found.get(k) or empty

    sm, am = metrics("sleep"), metrics("activity")
    r = s.get("recovery") or {}
    r = dict(dict(score=None, status=None, days_needed=None), **r)

    def tile(label, k, m, value=None):
        v = m["value"] if value is None else value
        if v is None:
            return
        note = "" if m.get("baseline") is None else "普段 " + _fmt(k, m["baseline"])
        out["tiles"].append(dict(label=label, value=_fmt(k, v), note=note))

    tile("睡眠スコア", "sleep_score", sm("sleep_score"))
    if r["score"] is not None:
        out["tiles"].append(dict(label="回復スコア", value=_fmt("recovery_score", r["score"]),
                                 note=""))
    tile("睡眠時間", "tst_min", sm("tst_min"))

    say = out["sentences"]
    tst = sm("tst_min")
    if tst["value"] is not None:
        text = f"睡眠時間は{_fmt('tst_min', tst['value'])}"
        if tst["delta"] is None:
            text += "でした。"
        elif abs(tst["delta"]) < 20:
            text += "で、ほぼ普段どおりでした。"
        else:
            longer = "長め" if tst["delta"] > 0 else "短め"
            text += f"で、普段より{fmt.duration(abs(tst['delta']))}{longer}でした。"
        bed = sm(BED)
        if bed["value"] is not None and bed["delta"] is not None and abs(bed["delta"]) >= 60:
            later = "遅く" if bed["delta"] > 0 else "早く"
            text += (f"就寝は{_clock(BED, bed['value'])}で、"
                     f"普段より{fmt.duration(abs(bed['delta']))}{later}なりました。")
        eff = sm("efficiency_pct")
        if eff["delta"] is not None and eff["delta"] <= -5:
            text += f"途中で目が覚めていた時間が普段より長めでした（入眠後の覚醒 {_fmt('waso_min', sm('waso_min')['value'])}）。"
        say.append(text)

    low_recovery = False
    if r["status"] == "learning":
        say.append(f"回復スコアは、基準を作るための記録があと{int(r['days_needed'])}日分必要です。")
    elif r["score"] is not None:
        level = "良好" if r["score"] >= 70 else "やや低め" if r["score"] >= 50 else "低め"
        low_recovery = r["score"] < 50
        text = f"回復スコアは{_fmt('recovery_score', r['score'])}で{level}です。"
        notable = [m for m in s.get("highlights", []) if abs(m["z"]) >= 1]
        if notable:
            m = notable[0]
            k = m["metric"]
            strong = "かなり" if abs(m["z"]) >= 1.5 else ""
            word = "高め" if m["z"] > 0 else "低め"
            text += (f"普段との違いが目立ったのは{LABEL[k]}で、{strong}{word}でした"
                     f"（{_fmt(k, m['value'])}、普段 {_fmt(k, m['baseline'])}）。")
            if k == "hrv" and m["z"] <= -1.5:
                low_recovery = True
        say.append(text)

    context, notable_context = [], False
    ex = am("exercise_min")
    names = []
    for item in (s.get("activity") or {}).get("exercises") or []:
        if item.get("name") and item["name"] not in names:
            names.append(item["name"])
    if ex["value"] and ex["delta"] is not None and ex["delta"] >= 30:
        what = "・".join(names[:2]) + "など" if names else ""
        context.append(f"前日は{what}で運動時間が{_fmt('exercise_min', ex['value'])}と、普段より多めでした。")
        notable_context = True
    elif names:
        context.append(f"前日の運動は{'・'.join(names[:3])}でした。")
    kinds = []
    for e in s.get("events") or []:
        name = events.KINDS[e["kind"]].name
        if name not in kinds:
            kinds.append(name)
    if kinds:
        context.append(f"生活習慣の記録には{'、'.join(kinds)}があります。")
        notable_context = True
    if notable_context and low_recovery:
        context.append("回復の指標が低めなのと、時期が重なっています。")
    say.extend(context)

    changes = {}
    for a in s.get("anomalies") or []:
        for k in a.get("metrics") or []:
            direction = ((a.get("values") or {}).get(k) or {}).get("direction")
            if direction or k not in changes:
                changes[k] = f"{LABEL.get(k, k)}の{direction or '変化'}"
    if changes:
        items = list(changes.values())[:3]
        listed = "、".join(items[:-1]) + "と" + items[-1] if len(items) > 1 else items[0]
        say.append(f"ここ数日、{listed}が続いています（下の「逸脱と注意」を参照）。")
    if low_recovery:
        say.append("今日は強い運動を控えめにして、早めに休むとよさそうです。")
    return out
