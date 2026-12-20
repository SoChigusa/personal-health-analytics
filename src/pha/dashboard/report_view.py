"""Report formatting and figures independent of Streamlit."""

import json
import re
from urllib.parse import urlsplit

import pandas as pd
import plotly.graph_objects as go

from pha import events, features, fmt
from pha.dashboard.analysis_view import (
    axis,
    difference_interval,
    measurement,
    pairs,
    scale,
)

PERIODS = {"baseline": "直前", "experiment": "実験"}


def destination(url):
    parsed = urlsplit(url)
    if parsed.hostname in {"localhost", "127.0.0.1", "::1"}:
        return "手元で処理"
    return parsed.netloc.split("@")[-1]


def evidence(raw):
    data = json.loads(raw)
    reason = re.sub(r"（--outcome \w+ --lag \d+）", "", data["根拠"])
    return f"{data['期間']}　根拠：{reason}"


def number(value):
    return "—" if pd.isna(value) else f"{value:.4g}"


def statistics(result):
    rows = []
    outcome = result["outcome"]
    unit = features.FEATURE_UNITS[outcome]
    for key, label in PERIODS.items():
        group = result[key]
        rows.append(
            f"{label}の中央値 {measurement(outcome, group['median'])}（{group['n']}日）"
        )
    ci = difference_interval(result, unit)
    rows.append(
        f"差（実験 − 直前） {fmt.amount(result['difference'], unit, True)}　95%区間 {ci}　p 値 {number(result['p'])}"
    )
    return "　".join(rows)


def event_rows(result):
    return [
        {
            "日付": e["date"],
            "時刻": e["time"] or "—",
            "種類": events.KINDS[e["kind"]].name,
            "量": fmt.amount(e["amount"], e["unit"]),
            "メモ": e["note"] or "",
        }
        for e in result["events"]
    ]


def trial_chart(history, result):
    lag = result["lag"]
    outcome = result["outcome"]
    end = pd.Timestamp(result["end_date"]) + pd.Timedelta(days=lag)
    frame = history.reindex(pd.date_range(result["baseline_start"], end))
    frame["period"] = (frame.index >= pd.Timestamp(result["start_date"])).astype(float)
    points = pairs(frame, "period", outcome, lag)
    points = points[~points.excluded]
    if points.empty:
        return None
    fig = go.Figure()
    for i, (key, label) in enumerate(PERIODS.items()):
        group = points[points.x == i]
        if group.empty:
            continue
        color = ("#2874A6", "#CC5500")[i]
        fig.add_scatter(
            x=group.index,
            y=group.y / scale(outcome),
            customdata=[measurement(outcome, v) for v in group.y],
            hovertemplate="%{x} %{customdata}",
            mode="markers",
            name=label,
            marker={"color": color, "size": 8},
        )
        median = result[key]["median"]
        if pd.notna(median):
            half = pd.Timedelta(hours=12)
            fig.add_scatter(
                x=[group.index.min() - half, group.index.max() + half],
                y=[median / scale(outcome)] * 2,
                hovertemplate=measurement(outcome, median),
                mode="lines",
                line={"color": color},
                name=label + "の中央値",
            )
    return fig.update_layout(
        height=285,
        margin={"t": 10, "b": 40},
        xaxis_title=f"実施日（{lag}日後の値）",
        yaxis_title=axis(outcome),
    )
