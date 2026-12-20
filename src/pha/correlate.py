"""Local calendar-day associations. Sleep and recovery use the wake date."""

from contextlib import closing
from datetime import date, datetime, timedelta
import sys

import numpy as np
import pandas as pd

from .config import get_paths
from .events import KINDS, daily_event_table
from .features import FEATURE_LABELS, changes, offsets, build_features
from .ingest import connect
from .resources import local_zone

HYPOTHESES = [
    ("tst_min", "hrv", 0),
    ("tst_min", "rhr", 0),
    ("deep_pct", "rhr", 0),
    ("onset_local_clock_min", "efficiency_pct", 0),
    ("azm", "recovery_score", 1),
    ("exercise_min", "tst_min", 1),
    ("hr_zone_vigorous_min", "hrv", 1),
    ("steps", "sleep_score", 1),
    ("last_exercise_end_clock_min", "efficiency_pct", 1),
    ("midpoint_sd_min", "hrv", 0),
    ("caffeine_amount", "efficiency_pct", 1),
    ("caffeine_last_clock_min", "tst_min", 1),
    ("alcohol_amount", "hrv", 1),
    ("alcohol_amount", "rhr", 1),
    ("late_meal_count", "efficiency_pct", 1),
]
LABELS = {
    **FEATURE_LABELS,
    "caffeine_amount": "カフェイン摂取量（mg）",
    "caffeine_last_clock_min": "最後のカフェイン摂取時刻",
    "alcohol_amount": "飲酒量（杯）",
    "late_meal_count": "遅い食事の回数",
}
DESCRIPTIONS = {
    (x, y, lag): f"{LABELS[x]}と{'翌朝' if lag else '同じ朝'}の{LABELS[y]}"
    for x, y, lag in HYPOTHESES
}
NOTICE = ("観察データの相関です。因果関係を示すものではありません。"
          "交絡（移動・体調・曜日など）や記録漏れ、逆向きの関係の可能性があります。")


EVENT_COLUMNS = {
    kind + suffix: kind for kind in KINDS
    for suffix in ("_count", "_amount", "_last_clock_min")
}


def parse_kinds(value):
    kinds = tuple(k.strip() for k in value.split(",")) if isinstance(value, str) else value
    if set(kinds) - KINDS.keys():
        raise ValueError("未知のイベント種類です")
    return kinds


def excluded_dates(table, exclude_kinds):
    columns = [k + "_count" for k in parse_kinds(exclude_kinds)]
    hits = table[columns].gt(0).any(axis=1)
    if "travel_count" in columns and "tz_change" in table:
        hits |= table.tz_change.eq(True)
    dates = pd.to_datetime(table.index[hits])
    return dates.union(dates + pd.Timedelta(days=1))


def join_events(conn, features, start=None, end=None, exclude_kinds=None):
    # An event immediately before the requested range affects its first day.
    if exclude_kinds and start:
        start = pd.Timestamp(start).date() - timedelta(days=1)
    events = daily_event_table(conn, start, end).set_index("date")
    events.index = pd.to_datetime(events.index)
    table = features.join(events)
    if exclude_kinds:
        if "travel" in parse_kinds(exclude_kinds):
            tz = changes(offsets(conn)) if start is not None else features.get("tz_change")
            if tz is not None:
                events = events.join(tz.rename("tz_change"), how="outer")
        table["event_excluded"] = table.index.isin(excluded_dates(events, exclude_kinds))
    return table


def analysis_table(conn, start=None, end=None, exclude_kinds=None, *, history=None):
    features = build_features(conn, start, end) if history is None else history
    table = join_events(conn, features, start, end, exclude_kinds)
    for kind, spec in KINDS.items():
        count = kind + "_count"
        absent = table[count].isna() | table[count].eq(0)
        cols = [count] + ([kind + "_amount"] if spec.has_amount else [])
        table.loc[absent, cols] = np.nan
        table.loc[absent & table.wear_hours.notna(), cols] = 0
    return table


def _aligned(table, x, y, lag):
    dates = pd.to_datetime(table.index)
    target = dates + pd.Timedelta(days=lag)
    bad = table.filter(items=["low_wear", "short_night", "event_excluded"]).eq(True).any(axis=1)
    bad.index = dates
    excluded = bad.to_numpy() | bad.reindex(target, fill_value=False).to_numpy()
    a = table[x].to_numpy(dtype=float, na_value=np.nan)
    b = pd.Series(table[y].to_numpy(dtype=float, na_value=np.nan), index=dates)
    b = b.reindex(target).to_numpy()
    complete = np.isfinite(a) & np.isfinite(b)
    keep = complete & ~excluded
    return a[keep], b[keep], int((complete & excluded).sum())


def bh_adjust(p):
    """Benjamini-Hochberg adjusted probabilities in original order."""
    p = np.asarray(p, dtype=float)
    order = p.argsort()
    scaled = p[order] * len(p) / np.arange(1, len(p) + 1)
    q = np.empty_like(p)
    q[order] = np.minimum.accumulate(scaled[::-1])[::-1].clip(max=1)
    return q


def _permutation_p(values, statistic):
    """Two-sided Monte Carlo test, shuffling independently within each row."""
    rng = np.random.default_rng(25)
    observed = abs(statistic(values[None, :])[0])
    batch = np.broadcast_to(values, (100, len(values)))
    hits = 0
    for _ in range(50):
        scores = abs(statistic(rng.permuted(batch, axis=1)))
        hits += np.count_nonzero(scores >= observed - 1e-12 * observed)
    return (hits + 1) / 5001


def _ranks(values):
    ranks = pd.Series(values).rank().to_numpy()
    ranks = ranks - ranks.mean()
    return ranks / np.linalg.norm(ranks)


def _association(table, x, y, lag, min_n, test):
    a, b, excluded = _aligned(table, x, y, lag)
    n = len(a)
    row = dict(x=x, y=y, lag=lag, n=n, excluded=excluded, rho=np.nan,
               status="insufficient")
    if test:
        row.update(description=DESCRIPTIONS.get((x, y, lag), f"{x}と{y}"),
                   ci_low=np.nan, ci_high=np.nan, p=np.nan, q=np.nan)
    kind = EVENT_COLUMNS.get(x)
    if kind:
        counts = table.get(kind + "_count")
        recorded = (counts.gt(0) if counts is not None else
                    table[x].notna() if x.endswith("_clock_min") else table[x].gt(0))
        if not recorded.any():
            row["status"] = "no_events"
            return row
    if n < min_n:
        return row
    if not n or np.ptp(a) == 0 or np.ptp(b) == 0:
        row["status"] = "constant"
        return row
    u, v = _ranks(a), _ranks(b)
    rho = np.clip(u @ v, -1, 1)
    row.update(rho=rho, status="ok")
    if test:
        row["p"] = _permutation_p(v, lambda samples: (samples * u).sum(axis=1))
        if n > 3:
            if abs(rho) == 1:
                row["ci_low"] = row["ci_high"] = rho
            else:
                delta = 1.96 * np.sqrt(1.06 / (n - 3))
                row["ci_low"], row["ci_high"] = np.tanh(
                    np.arctanh(rho) + np.array([-delta, delta]))
    return row


def _mark_exclusions(table, exclude_kinds):
    if not exclude_kinds:
        return table
    mask = pd.to_datetime(table.index).isin(excluded_dates(table, exclude_kinds))
    return table.assign(event_excluded=mask | table.get("event_excluded", False))


def correlations(table, pairs=HYPOTHESES, min_n=14, exclude_kinds=None):
    """Spearman rho with approximate Fisher intervals and BH across tested pairs."""
    table = _mark_exclusions(table, exclude_kinds)
    result = pd.DataFrame([_association(table, *pair, min_n, True) for pair in pairs])
    if not result.empty:
        tested = result.p.notna()
        q = bh_adjust(result.loc[tested, "p"])
        result.loc[tested, "q"] = q
        result.loc[tested, "status"] = np.where(q < .1, "candidate", "no_signal")
    return result


def lag_scan(table, x, y, lags=range(-2, 4), min_n=14, exclude_kinds=None):
    table = _mark_exclusions(table, exclude_kinds)
    return pd.DataFrame([_association(table, x, y, lag, min_n, False) for lag in lags])


def compare_event(table, kind, outcome, lag=1, min_days=5, exclude_kinds=None):
    """Median difference (recorded minus unrecorded), in outcome units."""
    table = _mark_exclusions(table, exclude_kinds)
    counts, values, excluded = _aligned(table, kind + "_count", outcome, lag)
    yes, no = values[counts > 0], values[counts == 0]
    result = dict(kind=kind, outcome=outcome, lag=lag, excluded=excluded,
                  status="insufficient", difference=np.nan, p=np.nan,
                  ci_low=np.nan, ci_high=np.nan)
    for name, group in (("with", yes), ("without", no)):
        result[name] = dict(n=len(group), mean=group.mean() if len(group) else np.nan,
                            median=np.median(group) if len(group) else np.nan)
    if min(len(yes), len(no)) < min_days:
        return result

    def difference(samples):
        return (np.median(samples[:, :len(yes)], axis=1)
                - np.median(samples[:, len(yes):], axis=1))

    rng = np.random.default_rng(25)
    def bootstrap(group):
        return np.median(rng.choice(group, (100, len(group))), axis=1)

    draws = np.concatenate([bootstrap(yes) - bootstrap(no) for _ in range(20)])
    low, high = np.quantile(draws, [.025, .975])
    result.update(status="ok", difference=np.median(yes) - np.median(no),
                  p=_permutation_p(np.concatenate([yes, no]), difference),
                  ci_low=low, ci_high=high)
    return result


def _display(row):
    if row.status == "no_events":
        return f"記録なし（pha log add {EVENT_COLUMNS[row.x]} で記録すると分析できます）"
    if row.status == "insufficient":
        return f"データ不足（{row.n} 日／必要 14 日）"
    if row.status == "constant":
        return "値が一定"
    if row.status == "ok":
        return f"{row.rho:.3f}"
    label = "傾向の候補（要検証）" if row.status == "candidate" else "はっきりした傾向なし"
    return (f"{row.rho:.3f}\t[{row.ci_low:.3f}, {row.ci_high:.3f}]\t"
            f"{row.p:.4g}\t{row.q:.4g}\t{label}")


def _run(args):
    try:
        start, end = args.start, args.end
        if args.days is not None:
            if args.days < 1 or start or end:
                raise ValueError("--days は正の整数で、日付指定と併用できません")
            end = datetime.now(local_zone()).date()
            start = end - timedelta(days=args.days - 1)
        if start and end and start > end:
            raise ValueError("開始日が終了日より後です")
        with closing(connect(get_paths())) as conn:
            table = analysis_table(conn, start, end, args.exclude_kinds)
        if args.exclude_kinds:
            print(f"イベントによる除外日数　{table.event_excluded.sum()} 日")
        results = correlations(table)
        if args.csv:
            results.to_csv(args.csv, index=False)
        print("スピアマンの順位相関。95%信頼区間はフィッシャー変換による近似です。")
        print("仮説\t遅れ(日)\t日数\t除外日数\tρ\t95%信頼区間\tp値\t補正後q値\t判定")
        for row in results.itertuples():
            print(row.description, row.lag, row.n, row.excluded, _display(row), sep="\t")
        if args.lags:
            print("説明変数\t目的変数\t遅れ(日、負は逆向き)\t日数\t除外日数\tρ")
            for x, y, _ in HYPOTHESES:
                for row in lag_scan(table, x, y).itertuples():
                    print(LABELS[x], LABELS[y], row.lag, row.n, row.excluded,
                          _display(row), sep="\t")
        return 0
    except (ValueError, OSError, OverflowError) as exc:
        print(f"エラー　{exc}", file=sys.stderr)
        return 1
    finally:
        print(NOTICE)


def register(subparsers):
    parser = subparsers.add_parser("correlate", help="時間遅れを考慮した相関分析")
    parser.set_defaults(handler=_run)
    parser.add_argument("--exclude-kinds", type=parse_kinds, help="当日と翌日を除くイベント種類（カンマ区切り）")
    parser.add_argument("--days", type=int)
    parser.add_argument("--start", type=date.fromisoformat)
    parser.add_argument("--end", type=date.fromisoformat)
    parser.add_argument("--lags", action="store_true")
    parser.add_argument("--csv", metavar="PATH")
