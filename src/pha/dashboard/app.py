"""Local health data viewer."""

import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta
from importlib import import_module

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from pha import plot
from pha.config import get_paths
from pha.labels import HR, LABELS, NAMES, WEAR_NOTE
from pha.resources import local_zone
from pha.schema import DB_FILENAME

try:
    quality = import_module("pha.quality")
except ImportError:
    quality = None

COLUMNS = {
    "data_type": "項目",
    "last_run_utc": "最終同期（現地）",
    "last_status": "状態",
    "last_error": "エラー",
    "date": "日付",
    "db_value": "保存値",
    "api_value": "日別集計",
    "diff": "差",
    "diff_pct": "差（%）",
    "status": "照合結果",
    "missing_types": "欠測項目",
    "main_sleep_minutes": "主睡眠（分）",
    "start_local": "開始（現地）",
    "end_local": "終了（現地）",
    "minutes": "長さ（分）",
}


def connect(key):
    return closing(sqlite3.connect(key[0].as_uri() + "?mode=ro", uri=True))


@st.cache_data(max_entries=4)
def metadata(key):
    with connect(key) as db:
        sync = pd.read_sql(
            "SELECT data_type,last_run_utc,last_status,last_error FROM sync_state ORDER BY last_run_utc DESC",
            db,
        )
        dates = [db.execute("SELECT max(date) FROM daily").fetchone()[0]]
        for table, instant, offset in [
            ("samples", "time_utc", "utc_offset"),
            ("intervals", "start_utc", "start_offset"),
            ("sessions", "end_utc", "end_offset"),
        ]:
            dates.append(
                db.execute(f"""SELECT max(date({instant}, trim({offset}, 's') || ' seconds'))
                                        FROM {table}""").fetchone()[0]
            )
    latest = max(
        filter(None, dates), default=datetime.now().astimezone().date().isoformat()
    )
    return sync, date.fromisoformat(latest)


@st.cache_data(max_entries=4)
def quality_data(key):
    with connect(key) as db:
        return (
            quality.summary(db),
            quality.wear_by_day(db),
            quality.presence_by_day(db),
            quality.rollup_check(db),
            quality.daily_metric_notes(db),
            quality.gaps(db),
        )


@st.cache_data(max_entries=6)
def observations(key, start, end):
    with connect(key) as db:
        sessions = plot.load_sessions(db, "sleep", start, end)
        sessions = sessions[sessions.label != "nap"].dropna(
            subset=["local_time", "local_end"]
        )
        stages = plot.load_sleep_stages(db, "sleep", start, end)
        return (
            sessions,
            stages[stages.point_key.isin(sessions.point_key)],
            plot.load_intervals(db, None, start, end),
            plot.load_daily(db, None, start, end),
        )


@st.cache_data(max_entries=5)
def heart(key, start, end):
    with connect(key) as db:
        df = plot.load_samples(db, HR, start, end)
    df = df[df.field == "beatsPerMinute"]
    if len(df):
        return plot.heart_rate_figure(df, start=start, end=end)


def chart(fig):
    st.plotly_chart(fig, theme=None)


def table(rows):
    st.dataframe(rows, hide_index=True)


def local_minutes(series):
    times = pd.to_datetime(series, utc=True, format="ISO8601")
    return times.dt.tz_convert(local_zone()).dt.strftime("%Y-%m-%d %H:%M")


def display(df):
    if "last_run_utc" in df:
        df = df.assign(
            last_run_utc=local_minutes(df.last_run_utc),
            last_status=df.last_status.replace({"success": "成功", "failed": "失敗"}),
            last_error=df.last_error.fillna(""),
        )
    return df.replace({"data_type": NAMES}).rename(columns=COLUMNS)


def overview(key, start, end):
    if quality is None:
        st.info("データ品質は未対応")
        return
    summary, wear, counts, check, notes, gaps = quality_data(key)

    def selected(df):
        return df[pd.to_datetime(df.date).dt.date.between(start, end)]

    st.subheader("データ品質（全期間）")
    titles = {
        "start": "開始日",
        "end": "終了日",
        "days": "日数",
        "median_wear_hours": "装着時間の中央値（時間）",
        "gaps": "欠落区間数",
        "mismatches": "差あり（件）",
        "db_missing": "保存値なし（件）",
        "api_missing": "日別集計なし（件）",
    }
    table([{titles.get(k, k): v for k, v in summary.items()}])
    wear = selected(wear)
    chart(
        go.Figure(go.Bar(x=wear.date, y=wear.wear_hours)).update_layout(
            title="日別の装着時間", yaxis_title="時間"
        )
    )
    st.caption(WEAR_NOTE)
    if "date" in counts:
        counts = counts.set_index("date")
    counts = counts[
        pd.Series(pd.to_datetime(counts.index)).dt.date.between(start, end).to_numpy()
    ]
    chart(
        go.Figure(
            go.Heatmap(
                x=counts.index,
                y=[NAMES.get(k, k) for k in counts],
                z=counts.T.to_numpy(dtype=float, na_value=float("nan")),
                colorscale="Blues",
                hoverongaps=False,
                colorbar={"title": "件"},
            )
        ).update_layout(title="日別の記録件数")
    )
    st.subheader("日別集計との照合")
    check = selected(check).copy()
    different = check.status.eq("差あり")
    if different.any():
        st.warning(f"差あり {different.sum()} 件")
        check.loc[different, "status"] = "⚠ 差あり"
    table(display(check))
    st.subheader("日次指標の欠測と主睡眠時間")
    notes = selected(notes).copy()
    notes["missing_types"] = notes.missing_types.map(
        lambda kinds: "、".join(NAMES.get(k, k) for k in kinds)
    )
    table(display(notes))
    gaps = gaps.copy()
    for endpoint in ("start", "end"):
        gaps[endpoint + "_local"] = local_minutes(gaps[endpoint + "_utc"])
    return gaps[
        (gaps.start_local.str[:10] <= str(end))
        & (gaps.end_local.str[:10] >= str(start))
    ]


def sleep(sessions, stages):
    if sessions.empty:
        st.info("睡眠データなし")
        return
    if len(stages):
        chart(plot.plot_sleep_totals(stages))
        night = st.selectbox(
            "起床日", sorted(stages.night.dt.date.unique(), reverse=True)
        )
        fig = plot.plot_hypnogram(stages[stages.night.dt.date == night])
        fig.layout.updatemenus = []
        chart(fig)
    wake = sessions.local_end.dt.normalize()
    fig = go.Figure()
    for label, times in [("開始", sessions.local_time), ("終了", sessions.local_end)]:
        fig.add_scatter(
            x=wake,
            y=(times - wake).dt.total_seconds() / 3600,
            name=label,
            text=times.astype(str),
            hovertemplate="%{text}",
        )
    chart(
        fig.update_layout(
            title="睡眠の開始・終了時刻",
            xaxis_title="起床日",
            yaxis_title="起床日の午前0時からの時間（現地）",
        )
    )


def activity(rows):
    for kind, field in [
        ("steps", "count"),
        ("distance", "millimeters"),
        ("active-energy-burned", "kcal"),
    ]:
        df = rows[(rows.data_type == kind) & (rows.field == field)]
        name, unit = LABELS[kind, field]
        if df.empty:
            st.info(f"{name}のデータなし")
        elif kind == "steps":
            for freq in ("D", "h"):
                chart(plot.plot_steps(df, freq))
        else:
            totals = df.value.groupby(df.local_time.dt.normalize()).sum()
            chart(
                go.Figure(go.Bar(x=totals.index, y=totals)).update_layout(
                    title=f"{name}・日別", yaxis_title=unit
                )
            )


def main():
    st.set_page_config(page_title="健康データ", layout="wide")
    path = (get_paths().db_dir / DB_FILENAME).resolve()
    st.sidebar.caption(f"保存先　{path}")
    if not path.is_file():
        st.warning("データベースがありません。先に `pha sync` を実行してください。")
        return
    key = (path, path.stat().st_mtime_ns)
    sync, latest = metadata(key)
    dates = st.sidebar.date_input(
        "表示期間（現地日付）", (latest - timedelta(days=6), latest)
    )
    if sync.empty:
        st.sidebar.info("同期履歴なし")
    else:
        failures = sync.last_status.eq("failed").sum()
        status = f"{failures} 種別で失敗" if failures else "全種別成功"
        latest_sync = local_minutes(sync.last_run_utc).iloc[0]
        st.sidebar.caption(f"最終同期：{latest_sync}（{status}）")
    if len(dates) != 2:
        st.info("終了日を選択してください。")
        return
    start, end = dates
    sessions, stages, rows, daily = observations(key, start, end)
    a, b, c, d, e = st.tabs(["概要", "心拍数", "睡眠", "活動", "日次指標"])
    with a:
        st.subheader("同期状態")
        table(display(sync))
        gaps = overview(key, start, end)
    with b:
        if st.checkbox("1 日を選んで全点表示"):
            day = st.date_input("表示日", end, min_value=start, max_value=end)
            fig = heart(key, day, day)
        else:
            fig = heart(key, start, end)
        if fig:
            chart(fig)
        else:
            st.info("心拍数データなし")
        if gaps is not None:
            st.subheader("表示期間の欠落区間（15分以上）")
            st.dataframe(
                display(gaps[["start_local", "end_local", "minutes"]]),
                hide_index=True,
                column_config={COLUMNS["minutes"]: st.column_config.NumberColumn(format="%.1f")},
            )
    with c:
        sleep(sessions, stages)
    with d:
        activity(rows)
    with e:
        if len(daily):
            chart(plot.plot_daily(daily))
        else:
            st.info("日次指標なし")


main()
