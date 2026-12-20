"""Sleep dashboard data and figures, independent of Streamlit."""

from datetime import timedelta

import pandas as pd
import plotly.graph_objects as go

from pha import fmt, sleep, sleep_score
from pha.plot import STAGE_COLORS

PARTS = dict(
    duration="睡眠時間",
    continuity="連続性",
    architecture="睡眠構成",
    regularity="規則性",
)
METRICS = dict(
    tst_min="睡眠時間",
    efficiency_pct="睡眠効率",
    waso_min="入眠後の覚醒時間（WASO）",
    deep_pct="深い睡眠の割合",
    rem_pct="レム睡眠の割合",
)
SD = dict(midpoint_sd_min="睡眠中点", onset_sd_min="就寝", wake_sd_min="起床")
FLAGS = dict(
    low_wear="装着不足",
    fragmented="複数の記録",
    no_stages="段階データ不足",
    tz_change="時差あり",
    short_night="3時間未満",
)
COLORS = [STAGE_COLORS[k] for k in ("LIGHT", "REM", "DEEP", "AWAKE")]


def load(db, start, end):
    # Include history for the previous night and rolling statistics.
    nights = sleep.nights(db, start - timedelta(days=15), end)
    if nights.empty:
        return nights
    reg = sleep.regularity(nights)
    scores = sleep_score.score_nights(nights, reg).drop(columns="flags")
    deltas = sleep.personal_deltas(nights, METRICS)
    for frame in (reg, scores, deltas):
        nights = nights.merge(frame, on="sleep_date", how="left")
    nights["sleep_date"] = pd.to_datetime(nights.sleep_date)
    return nights.set_index("sleep_date").sort_index()


def score(value, signed=False):
    return fmt.integer(value, signed, missing="")


def number(value, signed=False):
    if pd.isna(value):
        return ""
    return f"{value:+.1f}" if signed else f"{value:.1f}"


def exclusions(row):
    notes = []
    for part, label in PARTS.items():
        if pd.isna(row[part + "_score"]):
            reason = "段階データ不足" if part == "architecture" else "記録不足"
            notes.append(f"{label}：{reason}のため除外")
    return "<br>".join(notes)


def score_chart(df):
    if not df.score.notna().any():
        return None
    fig = go.Figure()
    for (part, label), color in zip(PARTS.items(), COLORS):
        points = df[part + "_score"]
        # Use the effective percentage returned by the scoring module.
        contribution = points * df[part + "_weight"] / 100
        if contribution.where(df.score.notna()).notna().any():
            fig.add_bar(
                x=df.index,
                y=contribution.where(df.score.notna()),
                name=label,
                marker_color=color,
                hovertemplate="%{y:.0f}点",
            )
    fig.add_scatter(
        x=df.index,
        y=df.score,
        name="総合スコア",
        mode="lines+markers",
        line_color="#333333",
        text=df.apply(exclusions, axis=1),
        hovertemplate="%{y:.0f}点<br>%{text}",
    )
    return fig.update_layout(
        barmode="stack",
        hovermode="x unified",
        yaxis_title="点",
        yaxis_range=[0, 105],
        title="睡眠スコアと各要素の寄与",
    )


def trends(df, labels, unit, title, *, deltas=False):
    fig = go.Figure()
    for (key, label), color in zip(labels.items(), COLORS):
        if not df[key].notna().any():
            continue
        text = None
        hover = "%{customdata}" if unit == "分" else "%{y:.1f}" + unit
        if deltas:
            suffix = "ポイント" if unit == "%" else unit
            text = [
                (
                    ""
                    if pd.isna(v)
                    else "<br>個人基準との差 "
                    + (fmt.duration(v, True) if unit == "分" else f"{v:+.1f}{suffix}")
                )
                for v in df[key + "_delta"]
            ]
            hover += "%{text}"
        fig.add_scatter(
            x=df.index,
            y=df[key] / 60 if key == "tst_min" else df[key],
            customdata=df[key].map(fmt.duration) if unit == "分" else None,
            name=label,
            mode="lines+markers",
            line_color=STAGE_COLORS.get(key.split("_")[0].upper(), color),
            text=text,
            hovertemplate=hover,
        )
    if fig.data:
        return fig.update_layout(
            title=title,
            yaxis_title="時間" if "tst_min" in labels else unit,
            hovermode="x unified",
        )


def clock(minutes):
    if pd.isna(minutes):
        return ""
    # Local clock minutes are measured from noon on the preceding day.
    hour, minute = divmod((int(minutes) + 720) % 1440, 60)
    return f"{hour:02}:{minute:02}"


def clock_chart(df):
    fig = go.Figure()
    symbols = df.utc_offset_changed.map({True: "diamond", False: "circle"})
    for key, name, color in [("onset", "就寝", COLORS[2]), ("wake", "起床", COLORS[3])]:
        times = df[key + "_local_clock_min"]
        if times.notna().any():
            fig.add_scatter(
                x=df.index,
                y=times,
                mode="markers",
                name=name,
                marker=dict(symbol=symbols, color=color, size=10),
                text=times.map(clock),
                hovertemplate="%{x|%Y-%m-%d} %{text}",
            )
    if fig.data:
        ticks = list(range(-1440, 2881, 120))
        return fig.update_layout(
            title="就寝・起床（現地時刻）　◆ 時差あり",
            yaxis=dict(tickvals=ticks, ticktext=list(map(clock, ticks))),
        )


def nightly_table(df):
    return pd.DataFrame(
        {
            "日付": df.index.strftime("%Y-%m-%d"),
            "就寝": df.onset_local_clock_min.map(clock),
            "起床": df.wake_local_clock_min.map(clock),
            "睡眠時間": df.tst_min.map(lambda v: fmt.duration(v, missing="")),
            "睡眠効率（%）": df.efficiency_pct.map(number),
            "スコア": df.score.map(score),
            "フラグ": df["flags"].map(
                lambda items: "、".join(FLAGS.get(x, x) for x in items)
            ),
        }
    ).iloc[::-1]
