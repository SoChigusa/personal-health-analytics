"""Local calendar days use each measurement's offset, falling back to UTC if absent."""
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pandas as pd
import plotly.graph_objects as go
from plotly.offline import get_plotlyjs

from pha import fmt

from . import ingest
from . import wear as wearing
from .config import get_paths
from .labels import HR, NAMES, TEMP, WEAR_NOTE
from .sync import ROLLUPS

METRICS = ["daily-heart-rate-variability", "daily-oxygen-saturation",
           "daily-respiratory-rate", TEMP]
WEAR = "推定装着時間（心拍数の記録がある分を1分として集計）"


def _local(prefix):
    stamp, offset = ("time_utc", "utc_offset") if prefix == "time" else (
        prefix + "_utc", prefix + "_offset")
    return f"datetime(substr({stamp},1,19), coalesce(cast({offset} as integer),0)||' seconds')"


def _bound(since):
    """UTC text bound one day before a local date, wide enough for any UTC offset."""
    if since is None:
        return "0000"
    return (datetime.fromisoformat(since) - timedelta(days=1)).strftime("%Y-%m-%d")


def wear_by_day(conn, *, by_day=None, details=True, since=None):
    """心拍数のサンプルがある分を重複なく数え、装着時間とみなす。"""
    if by_day is None:
        if since is None:
            by_day = wearing.minutes(conn)
        else:
            lower = datetime.fromisoformat(_bound(since))
            by_day = wearing.minutes(conn, lower, datetime(9999, 1, 1))
        by_day = {day: v for day, v in by_day.items() if since is None or day >= since}
    result = pd.DataFrame(
        [(day, len(values), len(values) / 60) for day, values in sorted(by_day.items())],
        columns=["date", "wear_minutes", "wear_hours"],
    )
    if not details or result.empty:
        if details:
            return result.reindex(columns=[*result.columns, "first_local", "last_local", "n_samples"])
        return result
    extra = pd.read_sql_query(f"""
        WITH points AS (
            SELECT {_local('time')} AS local, point_key, time_utc FROM samples
            WHERE likely(data_type='heart-rate') AND time_utc >= ?
        )
        SELECT date(local) date, min(local) first_local, max(local) last_local, count(distinct point_key) n_samples
        FROM points GROUP BY date(local) ORDER BY date
    """, conn, params=(_bound(since),))
    return result.merge(extra, on="date")


def gaps(conn, data_type="heart-rate", min_gap_minutes=15, since=None):
    """Measure elapsed time in UTC, retaining both local endpoints."""
    # Pair each point with the previous one in SQL so only the gaps reach Python;
    # loading every heart-rate point would take more memory than a small home server has.
    pairs = pd.read_sql_query("""
        WITH points AS (
            SELECT time_utc, utc_offset FROM samples WHERE data_type=? AND time_utc >= ? GROUP BY point_key
        ), ordered AS (
            SELECT time_utc, utc_offset,
                   lag(time_utc) OVER w AS start_utc, lag(utc_offset) OVER w AS start_offset,
                   (julianday(time_utc) - lag(julianday(time_utc)) OVER w) * 1440 AS minutes
            FROM points WINDOW w AS (ORDER BY julianday(time_utc), time_utc)
        )
        SELECT start_utc, time_utc AS end_utc, start_offset, utc_offset AS end_offset
        FROM ordered WHERE minutes > ? ORDER BY julianday(time_utc)
    """, conn, params=(data_type, _bound(since), min_gap_minutes - 1 / 60))
    for column in ("start_utc", "end_utc"):
        pairs[column] = pd.to_datetime(pairs[column], format="ISO8601", utc=True)
    # Decide with exact timestamps; the SQL filter above only narrows the candidates.
    pairs["minutes"] = (pairs.end_utc - pairs.start_utc).dt.total_seconds() / 60
    pairs = pairs[pairs.minutes > min_gap_minutes]
    ends = pairs.minutes
    rows = []

    def local(stamp, offset):
        seconds = float((offset or "0s").rstrip("s"))
        return stamp.tz_localize(None) + timedelta(seconds=seconds)

    for row in pairs.itertuples():
        rows.append((local(row.start_utc, row.start_offset), local(row.end_utc, row.end_offset),
                     row.start_utc, row.end_utc, ends.at[row.Index]))
    result = pd.DataFrame(rows, columns=["start_local", "end_local", "start_utc", "end_utc", "minutes"])
    if since is not None:
        result = result[result.start_local >= pd.Timestamp(since)].reset_index(drop=True)
    return result


def _counts(conn, since=None):
    lower = _bound(since)
    parts, params = [], []
    sample_types = [r[0] for r in conn.execute("SELECT DISTINCT data_type FROM samples")]
    for kind in sample_types:  # One type at a time, so the (data_type, time_utc) index applies.
        parts.append(f"""SELECT date({_local("time")}) day, data_type, count(distinct point_key) n
            FROM samples WHERE data_type=? AND time_utc >= ? GROUP BY 1,2""")
        params += [kind, lower]
    for table in ("intervals", "sessions"):
        parts.append(f"""SELECT date({_local("start")}) day, data_type, count(distinct point_key) n
            FROM {table} WHERE start_utc >= ? GROUP BY 1,2""")
        params.append(lower)
    parts.append("SELECT date day, data_type, 1 n FROM daily WHERE date >= ? GROUP BY 1,2")
    params.append(lower)
    counts = pd.read_sql_query(" UNION ALL ".join(parts), conn, params=params)
    return counts if since is None else counts[counts.day >= since]


def presence_by_day(conn, counts=None):
    """One row per calendar day. Missing observations remain NaN."""
    if counts is None:
        counts = _counts(conn)
    dates = list(counts.day)
    dates.extend(r[0] for r in conn.execute("SELECT DISTINCT date FROM api_daily_rollups"))
    dates.extend(r[0] for r in conn.execute(
        f"SELECT DISTINCT date({_local('end')}) FROM sessions WHERE data_type='sleep'"))
    days = pd.date_range(min(dates), max(dates)).strftime("%Y-%m-%d") if dates else []
    return (counts.pivot(index="day", columns="data_type", values="n")
            .reindex(index=days, columns=list(ingest.TYPES)).rename_axis("date"))


def rollup_check(conn):
    """DB minus API, in steps, millimeters or kcal. Percent is relative to API."""
    rows = []
    for kind, field in ROLLUPS.items():
        db = dict(conn.execute(f"""
            SELECT date({_local('start')}), sum(value) FROM intervals
            WHERE data_type=? AND field=? GROUP BY 1
        """, (kind, field.removesuffix("Sum"))))
        api = dict(conn.execute("SELECT date,value FROM api_daily_rollups WHERE data_type=? AND field=?",
                                (kind, field)))
        for day in db.keys() | api.keys():
            a, b = db.get(day), api.get(day)
            diff = pct = None
            if a is None:
                status = "DB なし"
            elif b is None:
                status = "API 集計なし"
            else:
                diff = a - b
                pct = diff / b * 100 if b else (0 if not a else None)
                status = "一致" if abs(diff) <= abs(b)*0.001 + 1e-12 else "差あり"
            rows.append((day, kind, a, b, diff, pct, status))
    return pd.DataFrame(rows, columns=["date", "data_type", "db_value", "api_value", "diff",
                                       "diff_pct", "status"]).sort_values(["date", "data_type"],
                                                                          ignore_index=True)


def daily_metric_notes(conn):
    return _notes(conn, presence_by_day(conn))


def _notes(conn, presence):
    # Daily sleep metrics refer to the night ending on the given date.
    sleep = dict(conn.execute(f"""
        SELECT date({_local('end')}), sum(json_extract(summary_json,'$.minutesAsleep'))
        FROM sessions WHERE data_type='sleep' AND label='main' GROUP BY 1
    """))
    rows = []
    for day, flags in presence[METRICS].isna().iterrows():
        if flags.any():
            rows.append((day, flags.index[flags].tolist(), sleep.get(day)))
    return pd.DataFrame(rows, columns=["date", "missing_types", "main_sleep_minutes"])


def _tables(conn):
    return presence_by_day(conn), wear_by_day(conn), gaps(conn), rollup_check(conn)


def summary(conn, *, tables=None):
    return _summary(*(tables if tables is not None else _tables(conn)))


def _summary(presence, wear, missing, checks):
    dates = presence.index
    return dict(start=dates.min() if len(dates) else None, end=dates.max() if len(dates) else None,
                days=len(dates), median_wear_hours=wear.wear_hours.median() if len(wear) else None,
                gaps=len(missing), mismatches=int((checks.status == "差あり").sum()),
                db_missing=int((checks.status == "DB なし").sum()),
                api_missing=int((checks.status == "API 集計なし").sum()))


def quality_figures(conn):
    return _figures(*_tables(conn))


def _figures(presence, wear, missing, checks):
    counts = presence.T
    heat = go.Figure(go.Heatmap(x=counts.columns.tolist(), y=[NAMES.get(k,k) for k in counts.index],
                                z=counts.values.tolist(), colorscale="Blues", hoverongaps=False,
                                colorbar_title="件"))
    heat.update_layout(title="データ点数（灰色は記録なし）", plot_bgcolor="#bcbcbc")
    bars = go.Figure(go.Bar(x=wear.date, y=wear.wear_hours, customdata=wear.wear_minutes.map(fmt.duration), hovertemplate="%{x} %{customdata}<extra></extra>"))
    bars.update_layout(title=f"{WEAR}<br><sup>{WEAR_NOTE}</sup>", yaxis_title="時間")
    timeline = go.Figure()
    starts, widths, days = [], [], []
    for gap in missing.itertuples():
        cursor = gap.start_local
        # Draw elapsed time at the starting offset, even when the clock moved back.
        end = cursor + (gap.end_utc - gap.start_utc)
        while cursor < end:
            midnight = cursor.normalize()
            stop = min(midnight + timedelta(days=1), end)
            starts.append((cursor-midnight).total_seconds()/3600)
            widths.append((stop-cursor).total_seconds()/3600)
            days.append(str(cursor.date()))
            cursor = stop
    timeline.add_bar(base=starts, x=widths, y=days, orientation="h", marker_color="#b54128",
                     customdata=[fmt.duration(w * 60) for w in widths],
                     hovertemplate="%{y} 開始 %{base:.2f} 時、長さ %{customdata}<extra></extra>")
    timeline.update_layout(title="心拍数の記録間隔が15分を超えた区間（開始地点の現地時刻）",
                           xaxis=dict(range=[0,24], dtick=2, title="時"),
                           yaxis=dict(type="category", categoryorder="array",
                                      categoryarray=presence.index.tolist()))
    delta = go.Figure()
    for kind, group in checks.groupby("data_type"):
        delta.add_scatter(x=group.date, y=group.diff_pct, name=NAMES[kind], mode="markers+lines")
    delta.update_layout(title="日別合計の差（DB − API）÷ API", yaxis_title="%")
    return dict(presence=heat, wear=bars, gaps=timeline, rollup=delta)


def register(subparsers):
    subparsers.add_parser("quality").set_defaults(handler=_run)


def _run(args):
    paths = get_paths()
    with closing(ingest.connect(paths)) as conn:
        tables = _tables(conn)
        notes = _notes(conn, tables[0])
    stats = _summary(*tables)
    median = stats["median_wear_hours"]
    hours = "不明" if median is None else fmt.duration(median * 60)
    message = (f"{stats['start'] or '記録なし'} 〜 {stats['end'] or ''}（{stats['days']}日） "
               f"{WEAR}の中央値 {hours}、15分超の間隔 {stats['gaps']}件、"
               f"差あり {stats['mismatches']}件、DB なし {stats['db_missing']}件、"
               f"API 集計なし {stats['api_missing']}件")
    print(message)
    dest = paths.output_dir / datetime.now(UTC).strftime("quality-%Y%m%dT%H%M%S%fZ")
    dest.mkdir(parents=True)
    (dest / "plotly.min.js").write_text(get_plotlyjs(), encoding="utf-8")
    html = ['<!doctype html><meta charset="utf-8"><title>データ品質</title>',
            '<script src="plotly.min.js"></script>', '<h1>データ品質</h1>', message,
            '<p>時差の記録がない場合は UTC を使用。初日と最終日は一部の時間だけの記録を含みます。</p>']
    for fig in _figures(*tables).values():
        html.append(fig.to_html(full_html=False, include_plotlyjs=False))
    notes["missing_types"] = notes.missing_types.map(lambda kinds: "、".join(NAMES[k] for k in kinds))
    headings = ["日別件数", WEAR, "心拍数の記録間隔", "日別合計（歩、mm、kcal）",
                "日次指標の欠測と主睡眠（終了日で集計）。欠測だけでは取得失敗と判断できません。"]
    labels = dict(date="日付", data_type="種別", db_value="DB", api_value="API", diff="差",
                  diff_pct="差（%）", status="判定", missing_types="欠測項目",
                  main_sleep_minutes="主睡眠", wear_hours="時間", wear_minutes="装着時間",
                  first_local="最初（現地）", last_local="最後（現地）", n_samples="件数",
                  start_local="開始（現地）", end_local="終了（現地）", minutes="間隔",
                  start_utc="開始（UTC）", end_utc="終了（UTC）")
    for heading, frame in zip(headings, (tables[0].reset_index(), *tables[1:], notes)):
        if "data_type" in frame:
            frame = frame.assign(data_type=frame.data_type.map(NAMES))
        frame = frame.drop(columns=["wear_hours"], errors="ignore")
        for key in ("wear_minutes", "minutes", "main_sleep_minutes"):
            if key in frame:
                frame[key] = frame[key].map(fmt.duration)
        html.append(f"<h2>{heading}</h2>")
        html.append(frame.rename(columns={**NAMES, **labels}).to_html(index=False, na_rep="—"))
    index = dest / "index.html"
    index.write_text("\n".join(html), encoding="utf-8")
    print(index)
    return 0


CACHE_VERSION = 1
FULL_EVERY = timedelta(days=7)
RECENT_DAYS = 2


def cached_tables(conn, paths=None):
    """Day counts, wear and gaps for the whole period, recomputing only recent days.

    Heart rate adds tens of thousands of rows a day, so recomputing every day on each
    dashboard visit gets slower without bound on a small home server. Results for older
    days are kept in a file, and only the last few days are recomputed. Everything is
    recomputed once a week, or when data older than the kept results appears.
    """
    import pickle

    path = (paths or get_paths()).data_dir / "state" / "quality.pkl"
    now = datetime.now(UTC)
    first = conn.execute("SELECT min(date) FROM daily").fetchone()[0]
    revision = list(conn.execute("SELECT count(*), max(fetch_id), max(ingested_at_utc) FROM ingested_fetches").fetchone())
    try:
        with path.open("rb") as stream:
            saved = pickle.load(stream)
        if (saved.get("version") != CACHE_VERSION or now - saved["full_utc"] > FULL_EVERY
                or (first and saved["first"] and first < saved["first"])):
            saved = None
        elif saved.get("revision") == revision:  # Nothing new since the last computation.
            return presence_by_day(conn, saved["counts"]), saved["wear"], saved["gaps"]
    except (OSError, ValueError, EOFError, KeyError, AttributeError, pickle.UnpicklingError):
        saved = None
    if saved is None or saved["through"] is None:
        since, saved = None, dict(full_utc=now)
    else:
        since = (datetime.fromisoformat(saved["through"]) - timedelta(days=RECENT_DAYS)).strftime("%Y-%m-%d")
    counts, wear, missing = _counts(conn, since), wear_by_day(conn, since=since), gaps(conn, since=since)
    if since is not None:
        counts = pd.concat([saved["counts"][saved["counts"].day < since], counts], ignore_index=True)
        wear = pd.concat([saved["wear"][saved["wear"].date < since], wear], ignore_index=True)
        missing = pd.concat([saved["gaps"][saved["gaps"].start_local < pd.Timestamp(since)], missing],
                            ignore_index=True)
    days = list(counts.day) + list(wear.date)
    result = dict(version=CACHE_VERSION, revision=revision, full_utc=saved["full_utc"], counts=counts, wear=wear, gaps=missing,
                  through=max(days) if days else None, first=first if since is None else saved.get("first", first))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".{now.timestamp():.0f}.tmp")
        with tmp.open("wb") as stream:
            pickle.dump(result, stream)
        tmp.replace(path)
    except OSError:
        pass  # A read-only data folder only costs the speed-up.
    return presence_by_day(conn, counts), wear, missing
