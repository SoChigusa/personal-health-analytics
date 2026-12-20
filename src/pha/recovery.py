"""Recovery scores by local wake date. Effective weights are percentages."""

from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from pha import fmt

from . import ingest, sleep, sleep_score
from .baseline import DISPLAY, METRICS, MIN_DAYS, baselines, load_daily
from .config import get_paths

SCORE_VERSION = "recovery-score-v1"
# 心拍関連の2項目を重視し、呼吸数と皮膚温は補助的に使う。
WEIGHTS = {"hrv": 35, "rhr": 25, "sleep": 25, "rr": 7.5, "temp": 7.5}
# 心拍関連は普段の値を75点とし、呼吸数と皮膚温は上昇が大きいほど減点する。
CURVES = {
    "hrv": ([-2, 0, 1], [0, 75, 100]),
    "rhr": ([-2, 0, 1], [0, 75, 100]),
    "rr": ([1, 3], [100, 0]),
    "temp": ([1, 3], [100, 0]),
}


def _notes(row):
    notes = []
    # 十進の測定値や対数変換による境界付近の丸め誤差を吸収する。
    if round(row.hrv_z, 12) <= -1.5:
        notes.append("心拍変動が普段より大きく低い")
    if round(row.rhr_z, 12) >= 1.5:
        notes.append("安静時心拍数が普段より高い")
    if round(row.rr_z, 12) >= 1.5 and round(row.temp_z, 12) >= 1.5:
        notes.append("呼吸数と皮膚温がともに普段より高い")
    return notes


def score_days(daily, nights_df, window=28, min_days=MIN_DAYS):
    """Combine daily measurements with sleep on the same wake date."""
    values = daily.reindex(columns=list(METRICS | DISPLAY))
    values.index = pd.to_datetime(values.index)
    scores = pd.Series(dtype=float, index=pd.DatetimeIndex([]))
    if not nights_df.empty:
        scored = sleep_score.score_nights(nights_df, sleep.regularity(nights_df))
        scores = scored.set_index("sleep_date").score
        scores.index = pd.to_datetime(scores.index)
    out = values.reindex(values.index.union(scores.index)).sort_index()
    short = [r.sleep_date for r in nights_df.itertuples() if "short_night" in r.flags]
    stats = baselines(out, window, min_days, short)
    parts = pd.DataFrame(index=out.index)
    parts["sleep"] = scores
    for key, metric in METRICS.items():
        b = stats[key]
        center = np.exp(b.center) if metric.transform == "log" else b.center
        out[key + "_center"] = center
        for field in ("n", "z", "deviation"):
            out[key + "_" + field] = b[field]
        z = -b.z if metric.direction == "down" else b.z
        parts[key] = np.interp(z, *CURVES[key])

    parts = parts[list(WEIGHTS)].clip(0, 100)
    weights = parts.notna().mul(pd.Series(WEIGHTS))
    weights = weights.div(weights.sum(axis=1).replace(0, np.nan), axis=0) * 100
    eligible = parts.hrv.notna() | parts.rhr.notna()
    out["score"] = (parts * weights).sum(axis=1).where(eligible) / 100
    out["days_needed"] = (min_days - np.maximum(out.hrv_n, out.rhr_n)).clip(lower=0)
    out["status"] = np.select(
        [out.days_needed > 0, parts.notna().all(axis=1)],
        ["learning", "ok"], default="partial",
    )
    out["notes"] = [_notes(r) for r in out.itertuples()]
    out["score_version"] = SCORE_VERSION
    result = pd.concat(
        [out, parts.add_suffix("_score"), weights.add_suffix("_weight")], axis=1
    )
    return result.rename_axis("date").reset_index()


def _show(df):
    if df.empty:
        print("対象期間のデータがありません")
        return
    cols = ["date", "score", *(key + "_score" for key in WEIGHTS), *DISPLAY]
    table = df[cols].copy()
    for key in cols:
        if key.endswith("score"):
            table[key] = table[key].map(fmt.integer)
    table.columns = [
        "日付", "回復", "心拍変動", "安静時心拍数", "睡眠", "呼吸数", "皮膚温",
        "ノンレム心拍数(拍/分)", "酸素飽和度(%)", "Google基準温(℃)",
    ]
    table["主な注意"] = [
        "、".join(
            ([f"基準を学習中（あと{r.days_needed}日分）"] if r.days_needed else
             ["一部欠測"] if r.status == "partial" else []) + r.notes
        )
        for r in df.itertuples()
    ]
    with pd.option_context("display.unicode.east_asian_width", True):
        print(table.to_string(index=False, na_rep="—", float_format=lambda x: f"{x:.1f}"))


def register(subparsers):
    parser = subparsers.add_parser("recovery")
    parser.add_argument("--days", type=int)
    parser.add_argument("--start", type=date.fromisoformat)
    parser.add_argument("--end", type=date.fromisoformat)
    parser.add_argument("--csv", type=Path)
    parser.add_argument("--window", type=int, default=28)

    def run(args):
        if args.window < MIN_DAYS:
            parser.error(f"--window は{MIN_DAYS}以上を指定してください")
        if (
            bool(args.start) != bool(args.end)
            or (args.start and args.start > args.end)
            or (args.days is not None and (args.start or args.days < 1))
        ):
            parser.error("--days 正整数 または --start 開始日 --end 終了日 を指定してください")
        first = args.start
        history = first - timedelta(days=args.window) if first else None
        with closing(ingest.connect(get_paths())) as conn:
            daily = load_daily(conn, history, args.end)
            nights = sleep.nights(conn, history, args.end)
        result = score_days(daily, nights, args.window)
        if args.days and not result.empty:
            first = result.date.max().date() - timedelta(days=args.days - 1)
        if first:
            result = result[result.date >= pd.Timestamp(first)]
        _show(result)
        if args.csv:
            result.to_csv(args.csv, index=False)
        return 0

    parser.set_defaults(handler=run)
