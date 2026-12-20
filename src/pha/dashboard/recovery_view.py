"""Recovery data and figures, independent of Streamlit."""

from datetime import timedelta

import numpy as np
import pandas as pd
import plotly.graph_objects as go

from pha import baseline, recovery, sleep
from pha.dashboard.sleep_view import COLORS, score

PARTS = dict(
    hrv="心拍変動", rhr="安静時心拍数", sleep="睡眠", rr="呼吸数", temp="皮膚温"
)
FIELDS = {"score": "回復", **{k + "_score": v for k, v in PARTS.items()}}
REFERENCE = dict(
    non_rem_hr="ノンレム睡眠中の心拍数",
    spo2="SpO₂（日次）",
    google_temp="Google の皮膚温基準",
)


def load(db, start, end):
    # The previous day's score also needs a full baseline window.
    first = start - timedelta(days=29)
    daily = baseline.load_daily(db, first, end)
    nights = sleep.nights(db, first, end)
    df = recovery.score_days(daily, nights).set_index("date")
    if df.empty:
        return df
    short = [r.sleep_date for r in nights.itertuples() if "short_night" in r.flags]
    stats = baseline.baselines(df, exclude_dates=short)
    for key, b in stats.items():
        for suffix, sign in [("_low", -1), ("_high", 1)]:
            bound = b.center + sign * b.spread
            df[key + suffix] = (
                np.exp(bound) if baseline.METRICS[key].transform == "log" else bound
            )
    return df.asfreq("D")


def learning(n):
    return f"基準を学習中（あと {int(n)} 日分）"


def status(row):
    if pd.isna(row.status):
        return "記録なし"
    messages = [learning(row.days_needed)] if row.days_needed else []
    for key, label in PARTS.items():
        if pd.isna(row[key + "_score"]):
            reason = "欠測"
            if key in baseline.METRICS and pd.notna(row[key]):
                reason = (
                    "基準を学習中"
                    if row[key + "_n"] < baseline.MIN_DAYS
                    else "採点不可"
                )
            messages.append(f"{label}：{reason}")
    return "、".join(messages + row.notes)


def score_chart(df):
    fig = go.Figure()
    scored = df.score.notna()
    for (key, label), color in zip(PARTS.items(), [*COLORS, "#279784"]):
        points = (df[key + "_score"] * df[key + "_weight"] / 100).where(scored)
        if points.notna().any():
            fig.add_bar(
                x=df.index,
                y=points,
                name=label,
                marker_color=color,
                hovertemplate="%{y:.0f}点",
            )
    details = df.apply(status, axis=1).str.replace("、", "<br>")
    if scored.any():
        fig.add_scatter(
            x=df.index,
            y=df.score,
            name="回復",
            mode="lines+markers",
            line_color="#333333",
            text=details,
            hovertemplate="%{y:.0f}点<br>%{text}",
        )
    if (~scored).any():
        # Place status symbols above the score scale, including on learning-only days.
        fig.add_scatter(
            x=df.index[~scored],
            y=[104] * int((~scored).sum()),
            name="未採点",
            mode="markers",
            marker=dict(symbol="x", color="#777777"),
            text=details[~scored],
            hovertemplate="%{text}",
        )
    return fig.update_layout(
        title="回復スコアと各要素の寄与",
        barmode="stack",
        hovermode="x unified",
        yaxis_title="点",
        yaxis_range=[0, 108],
    )


def metric_chart(df, key):
    if not df[key].notna().any():
        return None
    metric = baseline.METRICS[key]
    unit = "%" if metric.transform == "log" else metric.unit
    fig = go.Figure()
    for suffix, fill in [("_low", None), ("_high", "tonexty")]:
        fig.add_scatter(
            x=df.index,
            y=df[key + suffix],
            mode="lines",
            line_width=0,
            fill=fill,
            fillcolor="rgba(60,130,200,.16)",
            showlegend=False,
            hoverinfo="skip",
        )
    fig.add_scatter(
        x=df.index,
        y=df[key + "_center"],
        name="基準の中央値",
        mode="lines",
        line=dict(dash="dash", color="#555555"),
        hovertemplate="%{y:.2f}" + metric.unit,
    )
    text = [
        (
            "基準を学習中"
            if n < baseline.MIN_DAYS
            else (
                "算出不可"
                if pd.isna(z)
                else f"基準との差 {delta:+.2f}{unit}<br>普段からの離れ具合 {z:+.2f}"
            )
        )
        for n, delta, z in zip(df[key + "_n"], df[key + "_deviation"], df[key + "_z"])
    ]
    fig.add_scatter(
        x=df.index,
        y=df[key],
        name=PARTS[key],
        mode="lines+markers",
        line_color=COLORS[2],
        text=text,
        hovertemplate="%{y:.2f}" + metric.unit + "<br>%{text}",
    )
    return fig.update_layout(
        title=PARTS[key], yaxis_title=metric.unit, hovermode="x unified"
    )


def reference_chart(df, key):
    if df[key].notna().any():
        unit = baseline.DISPLAY[key].unit
        return go.Figure(
            go.Scatter(
                x=df.index,
                y=df[key],
                mode="lines+markers",
                name=REFERENCE[key],
                hovertemplate="%{x|%Y-%m-%d} %{y:.2f}" + unit + "<extra></extra>",
            )
        ).update_layout(
            title=REFERENCE[key],
            yaxis_title=unit,
            height=260,
            margin=dict(l=45, r=15, t=60, b=40),
            xaxis=dict(nticks=4, tickformat="%m/%d", tickangle=0),
        )


def daily_table(df):
    return pd.DataFrame(
        {
            "日付": df.index.strftime("%Y-%m-%d"),
            **{label: df[key].map(score) for key, label in FIELDS.items()},
            "注意": df.apply(status, axis=1),
        }
    ).iloc[::-1]
