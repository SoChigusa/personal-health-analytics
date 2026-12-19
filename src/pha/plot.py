"""Raw observations. Date ranges include both local dates."""

import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from html import escape
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from .config import get_paths
from .labels import AVG, HR, HRV, LABELS, RESP, RMSSD, TEMP
from .schema import DB_FILENAME

DAILY = {
    "daily-resting-heart-rate": "安静時心拍数",
    "daily-heart-rate-variability": "日次 HRV",
    "daily-oxygen-saturation": "SpO₂",
    "daily-respiratory-rate": "呼吸数",
    "daily-sleep-temperature-derivations": "睡眠時皮膚温",
}
TYPES = [HR, HRV, RESP, "sleep", "steps", *DAILY]


def _local(utc, offset):
    seconds = pd.to_numeric(
        offset.astype("string").str.removesuffix("s"), errors="coerce"
    )
    return utc.dt.tz_localize(None) + pd.to_timedelta(seconds, unit="s")


def _load(db, table, data_type, start, end):
    query = f"SELECT * FROM {table}"
    params = []
    if table == "sleep_stages":
        query = """SELECT g.*, s.end_utc AS wake_utc, s.end_offset AS wake_offset
                   FROM sleep_stages g JOIN sessions s USING(point_key)
                   WHERE s.data_type = ?"""
        params.append(data_type)
    elif data_type:
        query += " WHERE data_type = ?"
        params.append(data_type)
    df = pd.read_sql(query, db, params=params)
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


def plot_heart_rate(df, gap_minutes=15):
    name, unit = LABELS[HR, "beatsPerMinute"]
    return _figure(name, f"{name}（{unit}）").add_trace(
        _points(df, name, unit, gap_minutes)
    )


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


def plot_hypnogram(df):
    fig = _figure("睡眠段階（現地の起床日で選択）", "睡眠段階")
    nights = list(df.groupby("night"))
    buttons = []
    for i, (night, rows) in enumerate(nights):
        label = str(night.date())
        fig.add_trace(_night_trace(rows).update(name=label, visible=i == 0))
        buttons.append(
            dict(
                label=label,
                method="update",
                args=[
                    {"visible": [j == i for j in range(len(nights))]},
                    {"xaxis.autorange": True},
                ],
            )
        )
    fig.update_layout(
        showlegend=False,
        margin=dict(t=110),
        updatemenus=[
            dict(buttons=buttons, x=1, xanchor="right", y=1.02, yanchor="bottom")
        ],
    )
    fig.update_yaxes(
        categoryorder="array", categoryarray=["DEEP", "LIGHT", "REM", "AWAKE"]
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
        y.extend([r.stage] * 2)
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
    fig = _figure("夜ごとの睡眠段階別合計", "時間 (分)", "起床日（現地）")
    for stage, values in totals.groupby(level=0):
        fig.add_bar(
            x=values.index.get_level_values(1),
            y=values,
            name=stage,
            hovertemplate="%{x|%Y-%m-%d}<br>%{y} 分",
        )
    return fig.update_layout(barmode="stack")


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


def figures(db, start=None, end=None, types=None, gap_minutes=15):
    selected = set(types or TYPES)
    daily = load_daily(db, None, start, end)
    daily = daily[daily.data_type.isin(selected)]
    if HR in selected:
        hr = load_samples(db, HR, start, end).dropna(subset=["local_time"])
        hr = hr[hr.field == "beatsPerMinute"]
        yield HR, "心拍数", plot_heart_rate(hr, gap_minutes) if len(hr) else None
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
            )
        )
        return 0

    parser.set_defaults(handler=run)
