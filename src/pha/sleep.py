"""Sleep dates are inclusive ISO dates. Missing offsets default to UTC."""

import json
from collections import defaultdict
from contextlib import closing
from datetime import UTC, date, datetime, timedelta, timezone
from math import nan
from pathlib import Path

import numpy as np
import pandas as pd

from pha import fmt

from . import ingest
from . import wear as wearing
from .config import get_paths
from .sleep_score import score_nights

DAY = timedelta(days=1)
SHORT_NIGHT_MIN = 180
COLUMNS = [
    "sleep_date",
    "n_sessions",
    "api_nap_flagged",
    "n_naps",
    "nap_minutes",
    "bedtime_local",
    "waketime_local",
    "bedtime_utc",
    "waketime_utc",
    "time_in_bed_min",
    "tst_min",
    "awake_min",
    "efficiency_pct",
    "waso_min",
    "gap_between_sessions_min",
    "long_awakenings",
    "short_awakenings",
    "deep_min",
    "light_min",
    "rem_min",
    "deep_pct",
    "rem_pct",
    "light_pct",
    "midpoint_local",
    "midpoint_utc",
    "onset_local_clock_min",
    "wake_local_clock_min",
    "midpoint_local_clock_min",
    "stages_ok",
    "staged_fraction",
    "wear_coverage_pct",
    "utc_offset_changed",
    "flags",
]


def _local(t, offset):
    return t.astimezone(
        timezone(timedelta(seconds=float((offset or "0s").rstrip("s"))))
    )


def _minutes(delta):
    return delta.total_seconds() / 60


def _minute(t):
    return int(t.timestamp() // 60)


def _wear(conn, start, end, by_day=None):
    if by_day is None:
        by_day = wearing.minutes(conn, start, end)
    first, stop = _minute(start), _minute(end)
    return {m for values in by_day.values() for m in values if first <= m < stop}


def _number(obj, key, default=nan):
    value = obj.get(key)
    return float(value) if value is not None else default


def is_nap(main_sleep, bed):
    return main_sleep != 1 and 10 <= bed.hour < 18


def daily_naps(conn, day):
    for stamp, offset, main, summary in conn.execute("""
        SELECT start_utc,start_offset,main_sleep,summary_json FROM sessions
        LEFT JOIN sleep_metadata USING(point_key) WHERE data_type='sleep' ORDER BY start_utc
    """):
        bed = _local(datetime.fromisoformat(stamp), offset)
        if bed.date() == day and is_nap(main, bed):
            yield bed.strftime("%H:%M"), _number(json.loads(summary or "{}"), "minutesAsleep")


def nights(conn, start=None, end=None, *, by_day=None):
    """Return nightly sleep metrics.

    midpoint_utc is the circular mean on a 1440-minute UTC clock of all
    non-AWAKE minutes, using the entire interval for sessions without stages.
    midpoint_local applies the offset observed at that instant.
    staged_fraction is the share of minutesAsleep with successful STAGES
    records containing stage intervals. Stage percentages use only that sleep.
    """
    groups = defaultdict(list)
    naps = defaultdict(list)
    sessions = pd.read_sql_query(
        """SELECT s.*,m.sleep_type,m.main_sleep,m.nap,m.stages_status,
        (SELECT count(*) FROM sleep_short_awakenings a WHERE a.point_key=s.point_key) AS shorts
        FROM sessions s LEFT JOIN sleep_metadata m USING(point_key)
        WHERE data_type='sleep' ORDER BY rtrim(start_utc,'Z')""",
        conn,
    )
    for r in sessions.itertuples():
        a = datetime.fromisoformat(r.start_utc)
        b = datetime.fromisoformat(r.end_utc)
        bed = _local(a, r.start_offset)
        wake = _local(b, r.end_offset)
        day = (wake.date() + DAY * (wake.hour >= 18)).isoformat()
        if (start and day < str(start)) or (end and day > str(end)):
            continue
        summary = json.loads(r.summary_json or "{}")
        if is_nap(r.main_sleep, bed):
            naps[day].append(_number(summary, "minutesAsleep"))
        else:
            groups[day].append((r, bed, wake, summary))
    if not groups:
        return pd.DataFrame(columns=COLUMNS)
    records = [s for group in groups.values() for s in group]
    wear = _wear(
        conn,
        min(s[1] for s in records).astimezone(UTC),
        max(s[2] for s in records).astimezone(UTC) + timedelta(minutes=1),
        by_day,
    )
    return pd.DataFrame(
        [_night(conn, d, groups[d], naps[d], wear) for d in sorted(groups)],
        columns=COLUMNS,
    )


def _sleep_midpoint(intervals, anchor):
    # Integrate unit vectors over each interval, including partial minutes.
    # For whole minutes this gives the same angle as sampling minute centers.
    vector = 0j
    for u, v in intervals:
        duration = (v - u) / DAY
        center = (u - anchor) / DAY + duration / 2
        vector += duration * np.sinc(duration) * np.exp(2j * np.pi * center)
    if abs(vector) < 1e-12:
        return pd.NaT
    # Choose the occurrence nearest the center of the night's UTC span.
    return anchor + DAY * (np.angle(vector) / (2 * np.pi))


def _night(conn, day, group, naps, wear):
    bed = group[0][1]
    wake = max(s[2] for s in group)
    start, end = bed.astimezone(UTC), wake.astimezone(UTC)
    intervals = []
    staged = 0
    origin = datetime.fromisoformat(day) - timedelta(hours=12)

    def clock(t):
        return _minutes(t.replace(tzinfo=None) - origin)

    tst = sum(_number(s, "minutesAsleep") for _, _, _, s in group)
    awake = sum(_number(s, "minutesAwake") for _, _, _, s in group)
    tib = gap = 0
    last = start
    covered = set()
    segments = []
    offsets = {start: bed.tzinfo, end: wake.tzinfo}
    complete = True
    totals = {"deep": 0, "light": 0, "rem": 0}
    for r, x, y, summary in group:
        a, b = x.astimezone(UTC), y.astimezone(UTC)
        offsets.update({a: x.tzinfo, b: y.tzinfo})
        tib += _number(summary, "minutesInSleepPeriod", _minutes(b - a))
        gap += max(0, _minutes(a - last))
        last = max(last, b)
        covered.update(range(_minute(a), _minute(b)))
        parts = []
        for kind, u, v, left, right in conn.execute(
            """SELECT stage,start_utc,end_utc,start_offset,end_offset
            FROM sleep_stages WHERE point_key=? ORDER BY seq""",
            (r.point_key,),
        ):
            u, v = datetime.fromisoformat(u), datetime.fromisoformat(v)
            for t, off in [(u, left), (v, right)]:
                if off:
                    offsets.setdefault(t, _local(t, off).tzinfo)
            parts.append((kind, u, v))
        complete &= bool(parts)
        segments.extend(parts)
        if parts:
            intervals.extend((u, v) for kind, u, v in parts if kind != "AWAKE")
        else:
            intervals.append((a, b))
        if not parts or r.sleep_type != "STAGES" or r.stages_status != "SUCCEEDED":
            continue
        staged += _number(summary, "minutesAsleep")
        minutes = {
            item["type"]: _number(item, "minutes")
            for item in summary.get("stagesSummary", [])
        }
        for name in totals:
            values = [_minutes(v - u) for kind, u, v in parts if kind == name.upper()]
            totals[name] += minutes.get(name.upper(), sum(values))
    asleep = [(u, v) for kind, u, v in segments if kind != "AWAKE"]
    wakes = [(u, v) for kind, u, v in segments if kind == "AWAKE"]
    waso = nan
    if complete and asleep:
        first = min(u for u, v in asleep)
        final = max(v for u, v in asleep)
        waso = sum(_minutes(v - u) for u, v in wakes if first <= u and v <= final)
    staged_fraction = staged / tst if tst > 0 else nan
    ok = staged_fraction >= 0.8
    if not staged:
        totals = dict.fromkeys(totals, nan)
    coverage = 100 * len(covered & wear) / len(covered) if covered else nan
    changed = len(set(offsets.values())) > 1
    middle = _sleep_midpoint(intervals, start + (end - start) / 2)
    mid = pd.NaT
    if pd.notna(middle):
        offset = max((t for t in offsets if t <= middle), default=start)
        mid = middle.astimezone(offsets[offset])
    flags = [
        flag
        for flag, test in [
            ("low_wear", coverage < 80),
            ("fragmented", len(group) > 1),
            ("short_night", tst < SHORT_NIGHT_MIN),
            ("no_stages", not ok),
            ("tz_change", changed),
        ]
        if test
    ]
    return dict(
        sleep_date=day,
        n_sessions=len(group),
        api_nap_flagged=sum(r.nap == 1 for r, *_ in group),
        n_naps=len(naps),
        nap_minutes=sum(naps),
        bedtime_local=bed,
        waketime_local=wake,
        bedtime_utc=start,
        waketime_utc=end,
        time_in_bed_min=tib,
        tst_min=tst,
        awake_min=awake,
        efficiency_pct=100 * tst / tib if tib > 0 else nan,
        waso_min=waso,
        gap_between_sessions_min=gap,
        long_awakenings=sum(_minutes(v - u) > 5 for u, v in wakes) if complete else nan,
        short_awakenings=sum(r.shorts for r, *_ in group),
        **{k + "_min": v for k, v in totals.items()},
        **{k + "_pct": 100 * v / staged if staged > 0 else nan for k, v in totals.items()},
        midpoint_local=mid,
        midpoint_utc=middle,
        staged_fraction=staged_fraction,
        onset_local_clock_min=clock(bed),
        wake_local_clock_min=clock(wake),
        midpoint_local_clock_min=clock(mid),
        stages_ok=ok,
        wear_coverage_pct=coverage,
        utc_offset_changed=changed,
        flags=flags,
    )


def regularity(nights_df, window=7, min_nights=4):
    """Compute circular SDs of UTC times of day in rolling calendar windows.

    Nights below SHORT_NIGHT_MIN are excluded from all three SDs.
    *_local_clock_min columns are for display only and never enter regularity.
    tz_change_in_window reports offset changes within or between nights.
    """
    df = nights_df.sort_values("sleep_date").reset_index(drop=True)
    out = df[["sleep_date"]].copy()
    df.index = pd.to_datetime(df.sleep_date)
    span = f"{window}D"
    short = df.tst_min < SHORT_NIGHT_MIN
    onset = pd.to_datetime(df.bedtime_utc, utc=True)
    wake = pd.to_datetime(df.waketime_utc, utc=True)
    midpoint = pd.to_datetime(df.midpoint_utc, utc=True)
    for key, times in (("midpoint", midpoint), ("onset", onset), ("wake", wake)):
        fraction = (times - times.dt.normalize()) / DAY
        angles = fraction.mask(short) * (2 * np.pi)
        x = np.cos(angles).rolling(span, min_periods=min_nights).mean()
        y = np.sin(angles).rolling(span, min_periods=min_nights).mean()
        radius = np.hypot(x, y).clip(upper=1)
        # Avoid tiny nonzero deviations for identical times after rounding.
        radius = radius.mask(radius >= 1 - np.finfo(float).eps, 1)
        with np.errstate(divide="ignore"):
            sd = np.sqrt(-2 * np.log(radius)) * 1440 / (2 * np.pi)
        out[key + "_sd_min"] = sd.to_numpy()

    offsets = df.bedtime_local.map(lambda t: t.utcoffset().total_seconds()).astype(float)
    rolling = offsets.rolling(span)
    changed = df.utc_offset_changed.astype(bool).rolling(span).max().eq(1)
    out["tz_change_in_window"] = (changed | (rolling.min() != rolling.max())).to_numpy()
    out["n_nights"] = midpoint.mask(short).rolling(span).count().to_numpy(dtype=int)
    out["n_excluded_short"] = short.rolling(span).sum().to_numpy(dtype=int)
    return out


def personal_deltas(nights_df, metrics, lookback=14, min_nights=5):
    df = nights_df.sort_values("sleep_date").reset_index(drop=True)
    out = df[["sleep_date"]].copy()
    df.index = pd.to_datetime(df.sleep_date)
    for key in metrics:
        series = df[key].astype(float)
        baseline = series.rolling(
            f"{lookback}D", closed="left", min_periods=min_nights
        ).median()
        out[key + "_delta"] = (series - baseline).to_numpy()
    return out


def sleep_regularity_index(conn, end_date, days=7):
    """Compare consecutive UTC days through end_date, including naps."""
    if days < 2:
        return nan
    stop = (
        datetime.combine(date.fromisoformat(str(end_date)), datetime.min.time(), UTC)
        + DAY
    )
    start = stop - days * DAY
    valid = _wear(conn, start, stop)
    asleep = set()
    for table, target, condition in [
        ("sessions", valid, "data_type='sleep'"),
        ("sleep_stages", asleep, "stage!='AWAKE'"),
    ]:
        for a, b in conn.execute(
            f"SELECT start_utc,end_utc FROM {table} WHERE {condition} AND end_utc>? AND start_utc<?",
            (start.strftime("%Y-%m-%dT%H:%M"), stop.strftime("%Y-%m-%dT%H:%M")),
        ):
            target.update(
                range(
                    max(_minute(start), _minute(datetime.fromisoformat(a))),
                    min(_minute(stop), _minute(datetime.fromisoformat(b))),
                )
            )
    pairs = valid & {m - 1440 for m in valid}
    if len(pairs) < (days - 1) * 720:
        return nan
    matches = sum((m in asleep) == (m + 1440 in asleep) for m in pairs)
    return -100 + 200 * matches / len(pairs)


def register(subparsers):
    parser = subparsers.add_parser("sleep")
    parser.add_argument("--days", type=int)
    parser.add_argument("--start", type=date.fromisoformat)
    parser.add_argument("--end", type=date.fromisoformat)
    parser.add_argument("--csv", type=Path)

    def run(args):
        if (
            bool(args.start) != bool(args.end)
            or (args.days is not None and (args.start or args.days < 1))
            or (args.start and args.start > args.end)
        ):
            parser.error(
                "--days 正整数 または --start 開始日 --end 終了日 を指定してください"
            )
        with closing(ingest.connect(get_paths())) as conn:
            df = nights(conn, end=args.end)
            stop = args.end or (
                date.fromisoformat(df.sleep_date.iloc[-1])
                if len(df)
                else datetime.now(UTC).date()
            )
            first = stop - (args.days - 1) * DAY if args.days else args.start
            reg = regularity(df)
            scores = score_nights(df, reg)
            result = df.merge(reg, on="sleep_date").merge(
                scores.drop(columns="flags"), on="sleep_date"
            )
            if first:
                result = result[result.sleep_date >= str(first)]
            sri = sleep_regularity_index(conn, stop)
        cols = [
            "sleep_date",
            "bedtime_local",
            "waketime_local",
            "tst_min",
            "efficiency_pct",
            "waso_min",
            "deep_pct",
            "rem_pct",
            "midpoint_sd_min",
            "score",
            "duration_score",
            "continuity_score",
            "architecture_score",
            "regularity_score",
            "flags",
        ]
        table = result[cols].copy()
        for key in cols:
            if key.endswith("_min"):
                table[key] = table[key].map(lambda v: fmt.duration(v, missing="NaN"))
            elif key.endswith("score"):
                table[key] = table[key].map(lambda v: fmt.integer(v, missing="NaN"))
        print(table.to_string(index=False, float_format=lambda x: f"{x:.1f}"))
        print(f"SRI (7日間): {sri:.1f}")
        if args.csv:
            result.to_csv(args.csv, index=False)
        return 0

    parser.set_defaults(handler=run)
