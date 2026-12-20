"""Personal deviations on local wake dates."""

import json
import re
from contextlib import closing
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from pha import fmt

from . import baseline, ingest
from .config import get_paths
from .correlate import excluded_dates, join_events, parse_kinds
from .features import FEATURE_LABELS, FEATURE_UNITS, build_features

SLEEP = {"tst_min": 30, "efficiency_pct": 3}
FLOORS = {k: m.floor for k, m in baseline.METRICS.items()} | SLEEP
LOW = {"hrv", *SLEEP}
NAMES = {k: FEATURE_LABELS[k].split("（")[0] for k in FLOORS}
COLUMNS = ["start_date", "end_date", "kind", "metrics", "values", "magnitude", "message"]
KINDS = {"single": "単発", "sustained": "継続", "multi": "同時変化", "level_shift": "水準変化"}


def _spread(window, floor):
    return (window.apply(baseline._mad, raw=True) * 1.4826).clip(lower=floor)


def _event(first, last, kind, details, message):
    magnitude = max(abs(item["z"]) for item in details.values())
    return first, last, kind, list(details), details, magnitude, message


def _shifts(key, raw, covered, export=False):
    log = key == "hrv"
    x = np.log(raw.where(raw > 0)) if log else raw
    recent = x.rolling(7, min_periods=5).median()
    previous = x.shift(7).rolling(21, min_periods=5)
    center = previous.median()
    change = (recent - center) / _spread(previous, FLOORS[key])
    unit = "ポイント" if key == "efficiency_pct" else FEATURE_UNITS[key]
    hits = change[change.abs().round(12) >= 1.5]
    hits = hits.drop([day for day in hits.index if (day, key) in covered])
    for rising, signed in hits.groupby(hits > 0):
        direction = "上昇" if rising else "低下"
        # Seven-day windows touch when their end dates are seven days apart.
        groups = signed.index.to_series().diff().gt(pd.Timedelta(days=7)).cumsum()
        for _, run in signed.groupby(groups):
            first = run.index[0] - pd.Timedelta(days=6)
            last = run.index[-1]
            peak = run.abs().idxmax()
            now, before = recent.loc[run.index], center.loc[run.index]
            if log:
                now, before = np.exp(now), np.exp(before)
            details = {key: dict(value=float(now.at[peak]), previous=float(before.at[peak]),
                                 z=float(run.at[peak]), direction=direction)}
            # The largest difference in original units can have a smaller z score.
            differences = (now - before).abs()
            day = differences.idxmax()
            pos = x.index.get_loc(day) + 1
            n = x.iloc[pos-7:pos].count()
            prior = x.iloc[max(0, pos-28):pos-7].count()
            value = differences.at[day]
            size = f"{value:.3g} {unit}" if export else _size(value, unit)
            message = (f"{NAMES[key]}の直近7日（測定{n}日、〜{day.date()}）の中央値が、"
                       f"その前の{prior}日分より最大 {size} {direction}")
            yield _event(first, last, "level_shift", details, message)


def detect(features_df, exclude_kinds=None, *, export=False) -> pd.DataFrame:
    """Use supplied daily z scores. Sustained events report the peak observation.

    Level shifts report the recent window, its median and signed standardized
    difference. Resolve overlaps by observation date (window end for shifts).
    """
    if features_df.empty:
        return pd.DataFrame(columns=COLUMNS)
    df = features_df.sort_index().asfreq("D")
    excluded = df.reindex(columns=["low_wear", "short_night"]).eq(True).any(axis=1)
    if exclude_kinds:
        excluded |= df.index.isin(excluded_dates(df, exclude_kinds))
    excluded |= df.get("event_excluded", False)
    raw = df.reindex(columns=list(FLOORS)).astype(float)
    raw.loc[excluded] = np.nan
    z = pd.DataFrame(index=df.index)
    for key in FLOORS:
        if key in SLEEP:
            history = raw[key].shift().rolling(28, min_periods=baseline.MIN_DAYS)
            z[key] = (raw[key] - history.median()) / _spread(history, SLEEP[key])
        else:
            z[key] = df.get(key + "_z", np.nan)
    z = z.astype(float).where(raw.notna())
    adverse = z.round(12)
    adverse[list(LOW)] *= -1

    def observation(day, key):
        return dict(value=float(raw.at[day, key]), z=float(z.at[day, key]))

    events = []
    covered = set()
    for key in FLOORS:
        valid = adverse[key].dropna()
        hits = valid >= 1.5
        for _, run in valid[hits].groupby((~hits).cumsum()):
            if len(run) < 3:
                continue
            peak = run.idxmax()
            item = observation(peak, key)
            item["peak_date"] = peak.date().isoformat()
            direction = "低い" if key in LOW else "高い"
            message = (f"{NAMES[key]}が測定のある{len(run)}日続けて普段より"
                       f"{direction}（最大偏差の z {item['z']:+.1f}）")
            events.append(_event(run.index[0], run.index[-1], "sustained", {key: item}, message))
            covered.update((day, key) for day in run.index)

    hits = adverse >= 1.5
    for day, row in hits[hits.any(axis=1)].iterrows():
        keys = [k for k in FLOORS if row[k] and (day, k) not in covered]
        if len(keys) >= 3:
            details = {k: observation(day, k) for k in keys}
            labels = "、".join(f"{NAMES[k]}（z {v['z']:+.1f}）" for k, v in details.items())
            events.append(_event(day, day, "multi", details, labels + "が同時に変化"))
            covered.update((day, k) for k in keys)
        else:
            for key in keys:
                if adverse.at[day, key] >= 2.5:
                    item = observation(day, key)
                    direction = "低い" if key in LOW else "高い"
                    message = f"{NAMES[key]}が普段より{direction}（z {item['z']:+.1f}）"
                    events.append(_event(day, day, "single", {key: item}, message))
                    covered.add((day, key))
    for key in FLOORS:
        events.extend(_shifts(key, raw[key], covered, export))
    return pd.DataFrame(events, columns=COLUMNS).sort_values(
        ["start_date", "end_date"], ignore_index=True
    )


def _size(value, unit):
    return fmt.duration(value) if unit == "分" else f"{value:.1f}{unit}"


def display_message(message):
    # Keep the original message in machine-readable exports.
    def replace(match):
        value, unit = match.groups()
        size = _size(float(value), unit)
        return "最大 " + size + " "

    return re.sub(r"最大 ([0-9.e+-]+) (\S+)(?: |$)", replace, message)


def register(subparsers):
    parser = subparsers.add_parser("anomalies")
    parser.add_argument("--exclude-kinds", type=parse_kinds, help="当日と翌日を除くイベント種類（カンマ区切り）")
    parser.add_argument("--days", type=int)
    parser.add_argument("--start", type=date.fromisoformat)
    parser.add_argument("--end", type=date.fromisoformat)
    parser.add_argument("--csv", type=Path)

    def run(args):
        if (bool(args.start) != bool(args.end) or (args.start and args.start > args.end)
                or (args.days is not None and (args.start or args.days < 1))):
            parser.error("--days 正整数 または --start 開始日 --end 終了日 を指定してください")
        with closing(ingest.connect(get_paths())) as conn:
            df = build_features(conn, end=args.end)
            if args.exclude_kinds:
                df = join_events(conn, df, end=args.end, exclude_kinds=args.exclude_kinds)
        result = detect(df, export=True)
        first = args.start
        if args.days and not df.empty:
            first = df.index.max() - pd.Timedelta(days=args.days - 1)
        changes = df.get("tz_change", pd.Series(dtype=bool))
        if first is not None and not changes.empty:
            changes = changes.loc[pd.Timestamp(first):]
        for day in changes.index[changes.eq(True)]:
            print(f"{day.date()}　注意　時差の変化")
        if args.exclude_kinds:
            count = df.event_excluded.loc[pd.Timestamp(first):].sum() if first else df.event_excluded.sum()
            print(f"イベントによる除外日数　{count} 日")
        if first is not None and not result.empty:
            result = result[result.end_date >= pd.Timestamp(first)]
        if result.empty:
            print("通常の範囲からの大きな逸脱はありませんでした")
        else:
            print("期間\t種類\t指標\t説明")
            for row in result.itertuples():
                period = row.start_date.date().isoformat()
                if row.end_date != row.start_date:
                    period += f"～{row.end_date.date()}"
                names = "、".join(NAMES[k] for k in row.metrics)
                print(period, KINDS[row.kind], names, display_message(row.message), sep="\t")
        if args.csv:
            result = result.copy()
            for column in ("metrics", "values"):
                result[column] = result[column].map(lambda v: json.dumps(v, ensure_ascii=False))
            result.to_csv(args.csv, index=False)
        print("これは本人の普段の値からの統計的な逸脱で、診断ではありません。")
        return 0

    parser.set_defaults(handler=run)
