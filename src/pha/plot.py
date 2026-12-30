"""Raw observations. Date ranges include both local dates."""

import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from html import escape
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from pha import fmt

from .config import get_paths
from .labels import AVG, DAILY, HR, HRV, LABELS, RESP, RMSSD, TEMP, stage_label
from .schema import DB_FILENAME

STAGE_COLORS = {
    "AWAKE": "#ED821F",
    "REM": "#55CBE8",
    "LIGHT": "#3578D4",
    "DEEP": "#153878",
}
TYPES = [HR, HRV, RESP, "sleep", "steps", *DAILY]


def _local(utc, offset):
    seconds = pd.to_numeric(
        offset.astype("string").str.removesuffix("s"), errors="coerce"
    )
    return utc.dt.tz_localize(None) + pd.to_timedelta(seconds, unit="s")


CHUNK_ROWS = 20000


def _load(db, table, data_type, start, end):
    # The data source and fetch bookkeeping stay in the database; charts never need them,
    # and loading them for every point multiplies memory use.
    skip = {"source_json", "source_id", "fetch_no"}
    columns = [row[1] for row in db.execute(f"PRAGMA table_info({table})") if row[1] not in skip]
    query = f"SELECT {', '.join(columns)} FROM {table}"
    params = []
    if table == "sleep_stages":
        query = """SELECT g.*, s.end_utc AS wake_utc, s.end_offset AS wake_offset
                   FROM sleep_stages g JOIN sessions s USING(point_key)
                   WHERE s.data_type = ?"""
        params.append(data_type)
    elif data_type:
        query += " WHERE data_type = ?"
        params.append(data_type)
    # Bound the SQL scan conservatively for offsets up to one day.
    # Exact local-date filtering still happens after restoring offsets.
    if table == "samples" and data_type and start and end:
        query += " AND time_utc >= ? AND time_utc < ?"
        params.extend(
            [
                (pd.Timestamp(start) - pd.Timedelta(days=1)).date().isoformat(),
                (pd.Timestamp(end) + pd.Timedelta(days=2)).date().isoformat(),
            ]
        )
    # Read in chunks and convert timestamps as we go, so a week of heart-rate points
    # never sits in memory as text all at once (this matters on small home servers).
    chunks = []
    for chunk in pd.read_sql(query, db, params=params, chunksize=CHUNK_ROWS):
        for col in chunk.columns:
            if col.endswith("_utc"):
                chunk[col] = pd.to_datetime(chunk[col], utc=True, format="ISO8601")
        chunks.append(chunk)
    df = pd.concat(chunks, ignore_index=True) if len(chunks) > 1 else chunks[0] if chunks else None
    if df is None:
        df = pd.read_sql(query + " LIMIT 0", db, params=params)
        for col in df.columns:
            if col.endswith("_utc"):
                df[col] = pd.to_datetime(df[col], utc=True, format="ISO8601")
    if table == "daily":
        order = "local_time"
        df[order] = pd.to_datetime(df.date)
    elif table == "samples":
        order = "time_utc"
        df["local_time"] = _local(df.time_utc, df.utc_offset)
    else:
        order = "start_utc"
        df["local_time"] = _local(df.start_utc, df.start_offset)
        df["local_end"] = _local(df.end_utc, df.end_offset)
    day = df.local_time
    if table == "sleep_stages":
        day = _local(df.wake_utc, df.wake_offset)
        df["night"] = day.dt.normalize()
    elif table == "sessions":
        day = day.where(df.data_type != "sleep", df.local_end)
    keep = pd.Series(True, index=df.index)
    if start:
        keep &= day >= pd.Timestamp(start)
    if end:
        keep &= day < pd.Timestamp(end) + pd.Timedelta(days=1)
    return df.loc[keep].sort_values(order).reset_index(drop=True)


def load_samples(db, data_type=None, start=None, end=None):
    return _load(db, "samples", data_type, start, end)


def load_intervals(db, data_type=None, start=None, end=None):
    return _load(db, "intervals", data_type, start, end)


def load_daily(db, data_type=None, start=None, end=None):
    return _load(db, "daily", data_type, start, end)


def load_sessions(db, data_type=None, start=None, end=None):
    return _load(db, "sessions", data_type, start, end)


def load_sleep_stages(db, data_type="sleep", start=None, end=None):
    return _load(db, "sleep_stages", data_type, start, end)


def _figure(title, unit, axis="現地時刻"):
    return go.Figure().update_layout(title=title, xaxis_title=axis, yaxis_title=unit)


def _points(df, name, unit, gap_minutes=None):
    daily = "date" in df.columns
    x, y, labels = [], [], []
    previous = offset = None
    for row in df.itertuples():
        instant = getattr(row, "time_utc", row.local_time)
        if (
            daily and previous is not None and instant - previous > timedelta(days=1)
        ) or (
            gap_minutes is not None
            and previous is not None
            and (
                instant - previous > timedelta(minutes=gap_minutes)
                or row.utc_offset != offset
            )
        ):
            x.append(None)
            y.append(None)
            labels.append(None)
        previous = instant
        offset = getattr(row, "utc_offset", "")
        x.append(row.local_time.isoformat())
        y.append(row.value)
        labels.append(f"{row.local_time} ({offset})" if offset else str(row.date))
    cls = go.Scattergl if gap_minutes is not None else go.Scatter
    return cls(
        x=x,
        y=y,
        name=name,
        text=labels,
        connectgaps=False,
        mode="lines+markers" if daily or gap_minutes is not None else "markers",
        hovertemplate="%{text}<br>%{y} " + unit + "<extra>%{fullData.name}</extra>",
    )


def aggregate_heart_rate(df, resolution, gap_minutes=15):
    """Keep separate UTC runs even when the clock repeats a local bin."""
    breaks = (df.time_utc.diff() > pd.Timedelta(minutes=gap_minutes)) | (
        df.utc_offset != df.utc_offset.shift()
    ).fillna(True)
    runs = breaks.cumsum().rename("run")
    offset = pd.tseries.frequencies.to_offset(resolution)
    if not isinstance(offset, pd.offsets.Tick):
        # Calendar offsets (weeks, months) have variable duration.
        return (
            df.groupby([runs, pd.Grouper(key="local_time", freq=offset)])
            .value.agg(["min", "max", "median"])
            .reset_index()
        )
    bins = df.local_time.dt.floor(offset)
    return (
        df.value.groupby([runs, bins], sort=False)
        .agg(["min", "max", "median"])
        .reset_index()
    )


def heart_rate_by_week(load, start, end, gap_minutes=15):
    """Heart-rate figure for long ranges, loading one week of points at a time.

    load(first_day, last_day) returns heart-rate points (beatsPerMinute only).
    Keeps memory bounded by a week of points however long the range is.
    """
    start, end = pd.Timestamp(start).date(), pd.Timestamp(end).date()
    if (end - start).days + 1 <= 7:
        return heart_rate_figure(load(start, end), gap_minutes, start=start, end=end)
    parts, next_run, last = [], 0, None
    first = start
    while first <= end:
        last_day = min(first + pd.Timedelta(days=6).to_pytimedelta(), end)
        df = load(first, last_day)
        first = last_day + pd.Timedelta(days=1).to_pytimedelta()
        if df.empty:
            last = None
            continue
        stats = aggregate_heart_rate(df, "15min", gap_minutes)
        head = df.iloc[0]
        # Continue the previous week's run when the points are contiguous across the boundary.
        joined = (last is not None and head.time_utc - last.time_utc <= pd.Timedelta(minutes=gap_minutes)
                  and head.utc_offset == last.utc_offset)
        stats["run"] = stats.run - stats.run.min() + (next_run - 1 if joined else next_run)
        next_run = int(stats.run.max()) + 1
        last = df.iloc[-1]
        parts.append(stats)
    stats = pd.concat(parts, ignore_index=True) if parts else None
    empty = pd.DataFrame(columns=["local_time", "time_utc", "utc_offset", "value"])
    return heart_rate_figure(empty, gap_minutes, "15min", start, end, stats=stats)


def heart_rate_figure(df, gap_minutes=15, resolution="auto", start=None, end=None, stats=None):
    name, unit = LABELS[HR, "beatsPerMinute"]
    fig = _figure(name, f"{name}（{unit}）")
    if stats is not None:
        return _band(fig, stats, resolution, name)
    if resolution == "auto" and len(df):
        first = pd.Timestamp(start or df.local_time.min()).normalize()
        last = pd.Timestamp(end or df.local_time.max()).normalize()
        days = (last - first).days + 1
        resolution = "raw" if days <= 2 else "5min" if days <= 7 else "15min"
    if resolution == "raw" or df.empty:
        return fig.add_trace(_points(df, name, unit, gap_minutes))

    return _band(fig, aggregate_heart_rate(df, resolution, gap_minutes), resolution, name)


def _band(fig, stats, resolution, name):
    x, median, band_x, band_y = [], [], [], []
    # Close each polygon independently so the fill cannot span a gap.
    for _, rows in stats.groupby("run"):
        times = rows.local_time.map(lambda t: t.isoformat()).tolist()
        if x:
            for values in (x, median, band_x, band_y):
                values.append(None)
        x.extend(times)
        median.extend(rows["median"])
        band_x.extend(times + times[::-1])
        band_y.extend(rows["min"].tolist() + rows["max"].tolist()[::-1])
    label = {"5min": "5分", "15min": "15分"}.get(resolution, resolution)
    fig.update_layout(title=f"{name}（{label}ごと）")
    fig.add_scatter(
        x=band_x,
        y=band_y,
        name="最小〜最大",
        fill="toself",
        mode="lines",
        line={"width": 0},
        fillcolor="rgba(35,130,200,.22)",
        connectgaps=False,
        hoveron="points",
    )
    return fig.add_scatter(
        x=x,
        y=median,
        name="中央値",
        mode="lines+markers",
        marker={"size": 3},
        connectgaps=False,
    )


plot_heart_rate = heart_rate_figure


def plot_hrv(samples, daily):
    fig = _figure("心拍変動（HRV）", "HRV (ms)", "現地時刻 / 日付")
    for df, kind, field in [(samples, HRV, RMSSD), (daily, "daily-" + HRV, AVG)]:
        subset = df[df.field == field]
        if not subset.empty:
            fig.add_trace(_points(subset, *LABELS[kind, field]))
    return fig


def _series(df):
    for (kind, field, unit), rows in df.groupby(
        ["data_type", "field", "unit"], dropna=False
    ):
        fallback = (field, unit if pd.notna(unit) else "単位不明")
        name, display_unit = LABELS.get((kind, field), fallback)
        yield kind, field, display_unit, _points(rows, name, display_unit)


def plot_daily(df):
    panels = {}
    for kind, field, unit, trace in _series(df):
        overlay = kind == TEMP and field in {
            "nightlyTemperatureCelsius",
            "baselineTemperatureCelsius",
        }
        key = (TEMP, None) if overlay else (kind, field)
        panels.setdefault((key, unit), []).append(trace)
    titles = ["睡眠時皮膚温" if len(ts) > 1 else ts[0].name for ts in panels.values()]
    fig = make_subplots(
        rows=len(panels),
        shared_xaxes=True,
        subplot_titles=titles,
        vertical_spacing=0.45 / len(panels),
    )
    for i, ((_, unit), traces) in enumerate(panels.items(), 1):
        for trace in traces:
            trace.showlegend = len(traces) > 1
            fig.add_trace(trace, i, 1)
        fig.update_yaxes(title_text=unit, row=i, col=1)
    fig.update_xaxes(title_text="現地日付", row=len(panels), col=1)
    return fig.update_layout(title="日次指標", height=300 * len(panels))


def _stage_order(df):
    stages = set(df.stage.dropna())
    known = [stage for stage in STAGE_COLORS if stage in stages]
    return known + sorted(stages.difference(STAGE_COLORS))


def plot_hypnogram(df):
    fig = _figure("睡眠段階（現地の起床日で選択）", "睡眠段階")
    nights = list(df.groupby("night"))
    buttons = []
    owners = []
    order = _stage_order(df)
    for i, (night, rows) in enumerate(nights):
        fig.add_trace(_night_trace(rows).update(
            mode="lines", line=dict(color="#8995A5", width=1),
            showlegend=False, hoverinfo="skip", hovertemplate=None, visible=i == 0,
        ))
        owners.append(i)
        for stage in order:
            subset = rows[rows.stage == stage]
            if subset.empty:
                continue
            fig.add_trace(_night_trace(subset).update(
                name=stage_label(stage), visible=i == 0,
                line=dict(color=STAGE_COLORS.get(stage, "#777777"), width=4),
            ))
            owners.append(i)
    for i, (night, _) in enumerate(nights):
        label = str(night.date())
        buttons.append(
            dict(
                label=label,
                method="update",
                args=[
                    {"visible": [j == i for j in owners]},
                    {"xaxis.autorange": True},
                ],
            )
        )
    fig.update_layout(
        showlegend=True,
        margin=dict(t=110),
        updatemenus=[
            dict(buttons=buttons, x=1, xanchor="right", y=1.02, yanchor="bottom")
        ],
    )
    fig.update_yaxes(
        categoryorder="array", categoryarray=[stage_label(s) for s in reversed(order)]
    )
    return fig


def _night_trace(df):
    x, y, text = [], [], []
    last = None
    for r in df.itertuples():
        if last and last != (r.point_key, r.start_utc, r.local_time):
            x.append(None)
            y.append(None)
            text.append(None)
        x.extend([r.local_time.isoformat(), r.local_end.isoformat()])
        y.extend([stage_label(r.stage)] * 2)
        text.extend([f"{r.local_time} ～ {r.local_end}"] * 2)
        last = (r.point_key, r.end_utc, r.local_end)
    return go.Scatter(
        x=x,
        y=y,
        text=text,
        mode="lines+markers",
        hovertemplate="%{text}<br>%{y}<extra></extra>",
    )


def plot_sleep_totals(df):
    minutes = (df.end_utc - df.start_utc).dt.total_seconds() / 60
    totals = minutes.groupby([df.stage, df.night]).sum()
    fig = _figure("夜ごとの睡眠段階別合計", "時間", "起床日（現地）")
    for stage in _stage_order(df):
        values = totals.loc[[stage]]
        fig.add_bar(
            x=values.index.get_level_values(1),
            y=values / 60,
            customdata=values.map(fmt.duration),
            name=stage_label(stage),
            marker_color=STAGE_COLORS.get(stage, "#777777"),
            hovertemplate="%{x|%Y-%m-%d}<br>%{customdata}",
        )
    return fig.update_layout(barmode="stack", legend_traceorder="normal")


def plot_steps(df, freq=None):
    name, unit = LABELS["steps", "count"]
    if freq:
        label = {"h": "時間別", "D": "日別"}[freq]
        totals = df.groupby(df.local_time.dt.floor(freq)).value.sum()
        x, y = totals.index, totals
        text = x.astype(str)
        title = f"{name}・{label}（表示時に区間開始の現地時刻で集計）"
        width = {"h": 3600000, "D": 86400000}[freq]
    else:
        duration = df.end_utc - df.start_utc
        x, y = df.local_time + duration / 2, df.value
        text = df.local_time.astype(str) + " ～ " + df.local_end.astype(str)
        title = f"区間ごとの{name}"
        width = duration.dt.total_seconds() * 1000
    return _figure(title, f"{name}（{unit}）").add_bar(
        x=x,
        y=y,
        width=width,
        textposition="none",
        customdata=text,
        hovertemplate="%{customdata}<br>%{y} " + unit + "<extra></extra>",
    )


def figures(db, start=None, end=None, types=None, gap_minutes=15, hr_resolution="auto"):
    selected = set(types or TYPES)
    daily = load_daily(db, None, start, end)
    daily = daily[daily.data_type.isin(selected)]
    if HR in selected:
        hr = load_samples(db, HR, start, end).dropna(subset=["local_time"])
        hr = hr[hr.field == "beatsPerMinute"]
        yield (
            HR,
            "心拍数",
            heart_rate_figure(hr, gap_minutes, hr_resolution, start, end)
            if len(hr)
            else None,
        )
    if HRV in selected or "daily-" + HRV in selected:
        samples = load_samples(db, HRV, start, end).dropna(subset=["local_time"])
        if HRV not in selected:
            samples = samples.iloc[:0]
        fig = plot_hrv(samples, daily)
        yield HRV, "心拍変動", fig if fig.data else None
    if "sleep" in selected:
        stages = load_sleep_stages(db, "sleep", start, end).dropna(
            subset=["local_time", "local_end", "night"]
        )
        stages = stages[
            stages.point_key.isin(
                load_sessions(db, "sleep", start, end).query("label != 'nap'").point_key
            )
        ]
        yield (
            "sleep",
            "睡眠段階別合計",
            plot_sleep_totals(stages) if len(stages) else None,
        )
        if len(stages):
            yield "hypnogram", "睡眠段階", plot_hypnogram(stages)
    if RESP in selected:
        rows = load_samples(db, RESP, start, end).dropna(subset=["local_time"])
        fig = _figure("睡眠中の呼吸数", "呼吸数（回/分）")
        for _, _, _, trace in _series(rows):
            fig.add_trace(trace)
        yield RESP, "睡眠中の呼吸数", fig if fig.data else None
    if "steps" in selected:
        steps = load_intervals(db, "steps", start, end).dropna(
            subset=["local_time", "local_end"]
        )
        if steps.empty:
            yield "steps", "歩数", None
        else:
            for suffix, freq in [("", None), ("-hourly", "h"), ("-daily", "D")]:
                fig = plot_steps(steps, freq)
                yield "steps" + suffix, fig.layout.title.text, fig
    for kind, title in DAILY.items():
        if kind in selected and kind not in daily.data_type.values:
            yield kind, title, None
    if len(daily):
        yield "daily", "日次指標", plot_daily(daily)


def render(db_path, output_dir, cdn=False, **options):
    dest = Path(output_dir) / datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    dest.mkdir(parents=True)
    index = dest / "index.html"
    js = "cdn" if cdn else "directory"
    header = '<!doctype html><meta charset="utf-8"><title>健康データ</title>'
    with (
        closing(
            sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)
        ) as db,
        index.open("w", encoding="utf8") as out,
    ):
        out.write(
            header
            + "<h1>健康データ</h1><p>現地時刻を復元できない測定は除外。睡眠は昼寝を除外。</p>"
        )
        for name, title, fig in figures(db, **options):
            if fig is None:
                out.write(f"<p>{escape(title)}：データなし</p>")
                continue
            file = dest / (name + ".html")
            fig.write_html(file, include_plotlyjs="cdn" if cdn else "directory")
            out.write(f'<a href="{file.name}">{escape(title)}</a>')
            out.write(
                fig.to_html(
                    full_html=False, include_plotlyjs=js, default_height="480px"
                )
            )
            js = False
    return index


def register(subparsers):
    parser = subparsers.add_parser("plot")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--days", type=int)
    group.add_argument("--start", type=date.fromisoformat)
    parser.add_argument("--end", type=date.fromisoformat)
    parser.add_argument("--types", nargs="+", choices=TYPES)
    parser.add_argument("--gap-minutes", type=float, default=15)
    parser.add_argument("--hr-resolution", default="auto")
    parser.add_argument("--cdn", action="store_true")

    def run(args):
        start, end = args.start, args.end
        if not args.gap_minutes > 0:
            parser.error("--gap-minutes は正の数を指定してください")
        if args.days is not None:
            if end or args.days < 1:
                parser.error("--days は正の整数で、--end と併用できません")
            end = datetime.now().astimezone().date()
            start = end - timedelta(days=args.days - 1)
        if bool(start) != bool(end) or (start and start > end):
            parser.error("--start と --end を日付順に指定してください")
        if args.hr_resolution not in ("auto", "raw"):
            try:
                if pd.tseries.frequencies.to_offset(args.hr_resolution).n <= 0:
                    raise ValueError
            except ValueError:
                parser.error(
                    "--hr-resolution は auto、raw または正の集約間隔（例 5min）を指定してください"
                )
        paths = get_paths()
        path = paths.db_dir / DB_FILENAME
        if not path.is_file():
            parser.error(f"DB がありません {path}")
        print(
            render(
                path,
                paths.output_dir,
                args.cdn,
                start=start,
                end=end,
                types=args.types,
                gap_minutes=args.gap_minutes,
                hr_resolution=args.hr_resolution,
            )
        )
        return 0

    parser.set_defaults(handler=run)
