"""Analysis tables and figures independent of Streamlit."""

from datetime import timedelta

import numpy as np
import pandas as pd
import plotly.graph_objects as go

from pha import anomaly, correlate, features, fmt

STATUS = {
    "candidate": "🔎 傾向の候補（要検証）",
    "no_signal": "○ はっきりした傾向なし",
    "insufficient": "△ データ不足（有効な日が14日未満）",
    "no_events": "📝 該当するイベントの記録なし",
    "constant": "＝ 値が一定のため計算不可",
}


def deviations(df, start, end):
    history = df.loc[str(start - timedelta(days=28)) : str(end)]
    rows = []
    for r in anomaly.detect(history).itertuples():
        if r.end_date.date() < start:
            continue
        first = r.start_date.date()
        last = r.end_date.date()
        rows.append(
            {
                "期間": str(first) if first == last else f"{first}〜{last}",
                "種類": anomaly.KINDS[r.kind],
                "説明": r.message,
            }
        )
    return rows


def interval(low, high):
    return "—" if pd.isna(low) else f"{low:.2f} 〜 {high:.2f}"


def summary(results):
    return [
        {
            "仮説": r.description,
            "遅れ（日）": r.lag,
            "日数": r.n,
            "ρ": "—" if pd.isna(r.rho) else f"{r.rho:.3f}",
            "95%区間": interval(r.ci_low, r.ci_high),
            "q 値": "—" if pd.isna(r.q) else f"{r.q:.3g}",
            "判定": STATUS[r.status],
        }
        for r in results.itertuples()
    ]


def pairs(df, x, y, lag):
    # Keep the dates and excluded pairs that correlate._aligned discards.
    bad = (
        df.filter(items=["low_wear", "short_night", "event_excluded"])
        .eq(True)
        .any(axis=1)
    )
    target = df.index + pd.Timedelta(days=lag)
    points = pd.DataFrame(
        {
            "x": df[x],
            "y": df[y].reindex(target).to_numpy(),
            "excluded": bad | bad.reindex(target, fill_value=False).to_numpy(),
        }
    )
    return points[np.isfinite(points[["x", "y"]].astype(float)).all(axis=1)]


def difference_interval(result, unit):
    if pd.isna(result["ci_low"]):
        return "—"
    return " 〜 ".join(fmt.amount(result[k], unit, True) for k in ("ci_low", "ci_high"))


HOUR_AXIS = {"tst_min", "exercise_min", "azm", "hr_zone_moderate_min", "hr_zone_vigorous_min"}


def scale(key):
    return 60 if key in HOUR_AXIS else 1


def axis(key):
    label = correlate.LABELS[key]
    return label.replace("（分）", "（時間）") if scale(key) == 60 else label


def measurement(key, value):
    if pd.isna(value):
        return "—"
    if key.endswith("_clock_min"):
        return str(value)
    return fmt.amount(value, features.FEATURE_UNITS.get(key, ""))


def scatter(df, x, y, lag):
    points = pairs(df, x, y, lag)
    if points.empty:
        return None
    fig = go.Figure()
    for excluded, group in points.groupby("excluded"):
        fig.add_scatter(
            x=group.x / scale(x),
            y=group.y / scale(y),
            customdata=[
                f"{measurement(x, a)} → {measurement(y, b)}"
                for a, b in zip(group.x, group.y)
            ],
            mode="markers",
            name="除外" if excluded else "対象",
            marker={
                "symbol": "x" if excluded else "circle",
                "opacity": 0.35 if excluded else 0.85,
                "size": 9,
            },
            text=group.index.strftime("%Y-%m-%d"),
            hovertemplate="%{text}<br>%{customdata}",
        )
    label = axis(x)
    if x == "caffeine_last_clock_min":
        label += "（午前0時からの分）"
    return fig.update_layout(
        xaxis_title=f"{label}（D）", yaxis_title=f"{axis(y)}（D+{lag}日）"
    )


def lag_chart(df, x, y):
    scan = correlate.lag_scan(df, x, y)
    fig = go.Figure(
        go.Bar(
            x=scan.lag,
            y=scan.rho,
            customdata=scan.n,
            hovertemplate="%{x}日　ρ=%{y:.3f}<br>n=%{customdata}日<extra></extra>",
        )
    )
    reasons = {"insufficient": "不足", "constant": "値が一定", "no_events": "記録なし"}
    for row in scan[scan.rho.isna()].itertuples():
        fig.add_annotation(
            x=row.lag,
            y=0,
            text=f"{reasons[row.status]}<br>（{row.n}日）",
            showarrow=False,
            yanchor="bottom",
        )
    return fig.update_layout(
        height=260,
        xaxis_title="遅れ（日）",
        xaxis_tickvals=scan.lag,
        xaxis_range=[-2.5, 3.5],
        yaxis_title="順位相関 ρ",
        yaxis_range=[-1, 1],
        margin={"t": 20},
    )


def distribution(df, kind, outcome):
    points = pairs(df, kind + "_count", outcome, 1)
    valid = points[~points.excluded]
    if valid.empty:
        return None
    fig = go.Figure()
    for recorded, group in valid.groupby(valid.x.gt(0)):
        label = "あり" if recorded else "なし"
        fig.add_box(
            y=group.y / scale(outcome),
            customdata=[measurement(outcome, v) for v in group.y],
            hovertemplate="%{customdata}",
            name=f"{label}（{len(group)}日）",
            boxpoints="all",
        )
    return fig.update_layout(yaxis_title="翌日の" + axis(outcome))
