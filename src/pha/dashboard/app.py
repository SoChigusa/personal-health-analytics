"""Local health data viewer."""

import hashlib
import json
import os
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta
from importlib import import_module

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from pha import baseline, events, fmt, plot, recovery, sleep_score
from pha.config import get_paths
from pha.dashboard import settings, record
from pha.dashboard import recovery_view as rv
from pha.dashboard import sleep_view as sv
from pha.labels import HR, LABELS, NAMES, WEAR_NOTE
from pha.resources import local_zone
from pha.schema import DB_FILENAME
from pha.sleep import sleep_regularity_index

try:
    quality = import_module("pha.quality")
except ImportError:
    quality = None

if quality is not None:
    from pha import correlate, experiment, features, report, suggest
    from pha.dashboard import analysis_view as av
    from pha.dashboard import report_view as pv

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
    "main_sleep_minutes": "主睡眠",
    "start_local": "開始（現地）",
    "end_local": "終了（現地）",
    "minutes": "長さ",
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
                db.execute(
                    f"""SELECT max(date({instant}, trim({offset}, 's') || ' seconds'))
                                        FROM {table}"""
                ).fetchone()[0]
            )
    latest = max(
        filter(None, dates), default=datetime.now().astimezone().date().isoformat()
    )
    return sync, date.fromisoformat(latest)


@st.cache_data(max_entries=4)
def quality_data(key):
    with connect(key) as db:
        presence, wear, gaps = quality.cached_tables(db)
        checks = quality.rollup_check(db)
        summary = quality.summary(db, tables=(presence, wear, gaps, checks))
        return summary, wear, presence, checks, quality.daily_metric_notes(db), gaps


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
    points = 0

    def load(first, last):
        nonlocal points
        df = plot.load_samples(db, HR, first, last)
        df = df[df.field == "beatsPerMinute"]
        points += len(df)
        return df

    with connect(key) as db:
        fig = plot.heart_rate_by_week(load, start, end)
    if points:
        return fig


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
    for key in ("main_sleep_minutes", "minutes"):
        if key in df:
            df = df.assign(**{key: df[key].map(fmt.duration)})
    return df.replace(
        {
            "data_type": NAMES,
            "status": {"DB なし": "保存値なし", "API 集計なし": "日別集計なし"},
        }
    ).rename(columns=COLUMNS)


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
        "median_wear_hours": "装着時間の中央値",
        "gaps": "欠落区間数",
        "mismatches": "差あり（件）",
        "db_missing": "保存値なし（件）",
        "api_missing": "日別集計なし（件）",
    }
    table(
        [
            {
                titles.get(k, k): (
                    fmt.amount(v, "時間") if k == "median_wear_hours" else v
                )
                for k, v in summary.items()
            }
        ]
    )
    wear = selected(wear)
    chart(
        go.Figure(
            go.Bar(
                x=wear.date,
                y=wear.wear_hours,
                customdata=wear.wear_hours.map(lambda v: fmt.amount(v, "時間")),
                hovertemplate="%{x} %{customdata}<extra></extra>",
                name="装着時間",
            )
        ).update_layout(title="日別の装着時間", yaxis_title="時間")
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
                hovertemplate="%{x|%Y-%m-%d}<br>%{y}：%{z}件<extra></extra>",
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


def period_gaps(key, start, end):
    if quality is None:
        return None
    gaps = quality_data(key)[-1].copy()
    for endpoint in ("start", "end"):
        gaps[endpoint + "_local"] = local_minutes(gaps[endpoint + "_utc"])
    return gaps[
        (gaps.start_local.str[:10] <= str(end))
        & (gaps.end_local.str[:10] >= str(start))
    ]


@st.cache_data(max_entries=6)
def sleep_data(key, start, end):
    with connect(key) as db:
        return sv.load(db, start, end), sleep_regularity_index(db, end)


def show_chart(fig, message):
    if fig is None:
        st.info(message)
    else:
        chart(fig)


def sleep_summary(history, start, sri):
    nights = history.loc[str(start) :]
    day = nights.index[-1]
    df = history.asfreq("D")
    fields = {"score": "総合スコア", **{k + "_score": v for k, v in sv.PARTS.items()}}
    st.subheader(f"睡眠スコア　{day:%Y-%m-%d}")
    st.caption("各100点満点。矢印は前夜との差です。")
    for col, (key, label) in zip(st.columns(5), fields.items()):
        value = df.at[day, key]
        previous = df[key].get(day - timedelta(days=1), float("nan"))
        col.metric(label, sv.score(value), sv.score(value - previous, True) or None)
    df = df.loc[str(start) :]
    show_chart(sv.score_chart(df), "総合スコアを計算できる夜がありません。")
    st.subheader("睡眠指標の推移")
    st.caption(
        "個人基準は前日までの14日間の中央値です。5夜以上の記録がある指標は、点にカーソルを合わせると差を確認できます。"
    )
    for keys, unit, title in [
        (["tst_min"], "分", "睡眠時間"),
        (["efficiency_pct"], "%", "睡眠効率"),
        (["waso_min"], "分", sv.METRICS["waso_min"]),
        (["deep_pct", "rem_pct"], "%", "深い睡眠・レム睡眠の割合"),
    ]:
        labels = {k: sv.METRICS[k] for k in keys}
        show_chart(
            sv.trends(df, labels, unit, title, deltas=True),
            f"{title}の記録がありません。",
        )
    show_chart(sv.clock_chart(nights), "就寝・起床時刻の記録がありません。")
    st.subheader("睡眠の規則性")
    show_chart(
        sv.trends(df, sv.SD, "分", "時刻の標準偏差（直近7日・協定世界時）"),
        "標準偏差の計算には7日間に4夜以上の記録が必要です。",
    )
    if pd.isna(sri):
        st.info("直近7日の睡眠規則性指数（SRI）を計算するには記録が不足しています。")
    else:
        st.metric("睡眠規則性指数（SRI・表示終了日までの7日間）", sv.number(sri))
    st.subheader("夜ごとの記録")
    table(sv.nightly_table(nights))


def scoring_method():
    with st.expander("スコアの計算方法"):
        st.write(
            f"独自のスコアです。医療的な評価ではありません。（{sleep_score.SCORE_VERSION}）"
        )
        st.write(
            "各要素の得点に重みを掛け、合計を採点できた要素の重みの合計で割ります。睡眠時間が欠けた夜は総合スコアを表示しません。"
        )
        table(
            [
                {"要素": sv.PARTS[k], "重み（%）": w}
                for k, w in sleep_score.WEIGHTS.items()
            ]
        )
        st.write(
            "連続性は睡眠効率・入眠後の覚醒時間・長い覚醒の回数、睡眠構成は深い睡眠とレム睡眠の割合の得点を平均します。規則性には睡眠中点の標準偏差を使います。"
        )
        st.caption("区切りの間は直線で補間し、範囲外では最寄りの端の得点を使います。")
        names = {
            **sv.METRICS,
            "midpoint_sd_min": "睡眠中点の標準偏差",
            "long_awakenings": "長い覚醒",
        }
        rows = []
        for k, curve in sleep_score.CURVES.items():
            unit = "%" if k.endswith("_pct") else "分" if k.endswith("_min") else "回"
            rows.append(
                {
                    "指標": names[k],
                    "測定値 → 得点": "　".join(
                        f"{fmt.amount(x, unit)} → {y}点" for x, y in zip(*curve)
                    ),
                }
            )
        table(rows)


def sleep(sessions, stages, history, sri, start):
    if not history.empty and not history.loc[str(start) :].empty:
        sleep_summary(history, start, sri)
    elif sessions.empty:
        st.info("睡眠データなし")
    if len(stages):
        chart(plot.plot_sleep_totals(stages))
        night = st.selectbox(
            "起床日", sorted(stages.night.dt.date.unique(), reverse=True)
        )
        fig = plot.plot_hypnogram(stages[stages.night.dt.date == night])
        fig.layout.updatemenus = []
        chart(fig)
    scoring_method()


@st.cache_data(max_entries=6)
def recovery_data(key, start, end):
    with connect(key) as db:
        return rv.load(db, start, end)


def recovery_summary(history, start):
    df = history.loc[str(start) :]
    if df.empty:
        st.info("回復に関する記録がありません。")
        return
    day = df.index[-1]
    row = df.iloc[-1]
    st.subheader(f"回復スコア　{day:%Y-%m-%d}")
    st.caption("各100点満点。矢印は前日との差です。")
    for col, (key, label) in zip(st.columns(6), rv.FIELDS.items()):
        previous = history[key].get(day - timedelta(days=1), float("nan"))
        col.metric(
            label, sv.score(row[key]), sv.score(row[key] - previous, True) or None
        )
    if row.days_needed:
        st.info(rv.learning(row.days_needed))
    if row.notes:
        st.warning("\n".join("- " + note for note in row.notes))
    chart(rv.score_chart(df))
    st.subheader("指標と個人基準")
    st.caption("破線は基準の中央値、帯は中央値から上下に基準幅を取った範囲です。")
    for key in baseline.METRICS:
        show_chart(rv.metric_chart(df, key), f"{rv.PARTS[key]}の記録がありません。")
    st.subheader("参考指標")
    st.caption("これらの指標は回復スコアには使っていません。")
    for col, key in zip(st.columns(3), baseline.DISPLAY):
        with col:
            show_chart(
                rv.reference_chart(df, key), f"{rv.REFERENCE[key]}の記録がありません。"
            )
    st.subheader("日ごとの記録")
    table(rv.daily_table(df))


def recovery_method():
    with st.expander("回復スコアの計算方法"):
        st.write(
            f"独自のスコアです。医療的な評価ではありません。（{recovery.SCORE_VERSION}）"
        )
        st.write(
            "採点できた要素の重みの合計が100%になるよう調整して加重平均します。"
            "心拍変動と安静時心拍数の両方が採点できない日は総合点を出しません。"
        )
        st.write(
            "直前28日間から3時間未満の夜を除き、指標ごとに中央値を求めます。"
            "7日分未満は学習中です。基準幅は中央絶対偏差の1.4826倍と下限の大きい方です。"
            "心拍変動は自然対数で計算し、図では元の単位に戻しています。"
        )
        st.write(
            "中央値との差を基準幅で割った値が「普段からの離れ具合」です。"
            "安静時心拍数は符号を反転して採点します。区切りの間は直線で補間し、"
            "範囲外では最寄りの端の得点を使います。"
        )
        rows = []
        for key, weight in recovery.WEIGHTS.items():
            floor, curve = "—", "睡眠スコアを使用"
            if key in recovery.CURVES:
                metric = baseline.METRICS[key]
                unit = "（自然対数）" if metric.transform == "log" else metric.unit
                floor = f"{metric.floor}{unit}"
                curve = "　".join(f"{x} → {y}点" for x, y in zip(*recovery.CURVES[key]))
            rows.append(
                {
                    "要素": rv.PARTS[key],
                    "重み（%）": weight,
                    "基準幅の下限": floor,
                    "採点に使う値 → 得点": curve,
                }
            )
        table(rows)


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
                go.Figure(go.Bar(x=totals.index, y=totals, name=name)).update_layout(
                    title=f"{name}・日別", yaxis_title=unit
                )
            )


def save_change(path, action, *args):
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db:
            action(db, *args)
    except ValueError as exc:
        st.error(str(exc))
    except sqlite3.Error:
        st.error(
            "記録を変更できませんでした。データベースの書き込み権限や使用状況を確認してください。"
        )
    else:
        st.rerun()


def kind_name(kind):
    return events.KINDS[kind].name


def records(key):
    st.caption(
        "記録は手元のデータベースにだけ保存され、再構築でも消えません。バックアップは pha log export で。"
    )
    today = datetime.now(local_zone()).date()
    day = st.date_input("日付", today)
    with connect(key) as db:
        record.automatic(db, day)
    kind = st.selectbox("種類", [k for k in events.KINDS if k not in events.AUTOMATIC], format_func=kind_name)
    spec = events.KINDS[kind]
    with st.form("record_" + kind, clear_on_submit=True):
        time = st.time_input("時刻（任意）", value=None, step=60)
        amount = None
        if spec.has_amount:
            amount = st.number_input(f"量（{spec.unit}）", min_value=0.0, value=None)
        note = st.text_input("メモ（必須）" if kind == "custom" else "メモ")
        if st.form_submit_button("追加"):
            save_change(
                key[0],
                events.add_event,
                kind,
                day,
                time.strftime("%H:%M") if time else None,
                amount,
                note,
            )
    if st.button("前日の記録をまとめて入力", type="tertiary"):
        record.navigate(True)
    st.subheader("直近30日の記録")
    with connect(key) as db:
        rows = events.list_events(db, today - timedelta(days=29), today)
    if rows.empty:
        st.info("記録がありません。")
        return
    widths = [2, 1, 2, 1, 3, 2]
    for col, label in zip(
        st.columns(widths), ["日付", "時刻", "種類", "量", "メモ", "操作"]
    ):
        col.write(label)
    for r in rows.iloc[::-1].itertuples():
        cols = st.columns(widths)
        amount = fmt.amount(r.amount, r.unit)
        for col, value in zip(
            cols, [r.date, r.time or "—", kind_name(r.kind), amount, r.note or "—"]
        ):
            col.text(value)
        with cols[-1]:
            confirm = st.checkbox("削除を確認", key=f"confirm_{r.id}")
            if (
                st.button("削除", key=f"delete_{r.id}", disabled=not confirm)
                and confirm
            ):
                save_change(key[0], events.remove_event, r.id)


@st.cache_data(max_entries=4)
def measurement_history(key):
    with connect(key) as db:
        return features.build_features(db)


@st.cache_data(max_entries=4)
def analysis_data(key, excluded):
    with connect(key) as db:
        return correlate.analysis_table(
            db, exclude_kinds=excluded, history=measurement_history(key[:-1])
        )


@st.cache_data(max_entries=6)
def associations(key, excluded, period):
    df = analysis_data(key, excluded)
    if period:
        df = df.loc[str(period[0]) : str(period[1])]
    return df, correlate.correlations(df)


def analysis(key, start, end):
    st.info(
        "観察データの相関で、因果関係を示すものではありません。移動・体調・曜日などの影響が混ざることがあります。"
    )
    excluded = st.multiselect(
        "除外するイベントの種類",
        list(events.KINDS),
        format_func=kind_name,
        placeholder="除外なし",
    )
    st.caption("選んだイベントの当日と翌日、装着が20時間未満の日、短い夜を除きます。移動を選ぶと時差の変化を検出した当日と翌日も除きます。")
    history = analysis_data(key, excluded)
    st.subheader("普段からの逸脱（表示期間）")
    changes = history.tz_change.loc[pd.Timestamp(start):pd.Timestamp(end)]
    if changes.eq(True).any():
        st.caption("時差の変化を検出した日　" + "、".join(changes.index[changes.eq(True)].strftime("%Y-%m-%d")))
    rows = av.deviations(history, start, end)
    if rows:
        table(rows)
    else:
        st.write("大きな逸脱はありません")
    st.caption("診断ではありません")
    scope = st.radio("相関・比較の対象", ["全期間", "表示期間"], horizontal=True)
    df, results = associations(
        key, excluded, (start, end) if scope == "表示期間" else None
    )
    st.subheader("仮説ごとの相関")
    table(av.summary(results))
    x, y, lag = st.selectbox(
        "仮説", correlate.HYPOTHESES, format_func=correlate.DESCRIPTIONS.get
    )
    show_chart(av.scatter(df, x, y, lag), "両方の値がそろう日がありません。")
    chart(av.lag_chart(df, x, y))
    st.subheader("イベントの比較")
    kinds = [k for k in events.KINDS if df[k + "_count"].gt(0).any()]
    if not kinds:
        st.info("対象期間にイベントの記録がありません。「記録」タブから追加できます。")
        return
    kind = st.selectbox("比較する種類", kinds, format_func=kind_name)
    outcomes = [k for k in features.COLUMNS if k not in ("low_wear", "short_night")]
    outcome = st.selectbox(
        "翌日の目的変数", outcomes, format_func=features.FEATURE_LABELS.get
    )
    result = correlate.compare_event(df, kind, outcome)
    show_chart(av.distribution(df, kind, outcome), "比較できる日がありません。")
    if result["status"] == "ok":
        unit = features.FEATURE_UNITS[outcome]
        ci = av.difference_interval(result, unit)
        st.write(
            f"中央値の差（記録あり − なし） {fmt.amount(result['difference'], unit, True)}（95%区間 {ci}）"
        )
    else:
        st.info(
            f"中央値の差には各5日以上必要です。記録あり {result['with']['n']}日、なし {result['without']['n']}日。"
        )


@st.cache_data(max_entries=6)
def report_data(key, kind, day):
    with connect(key) as db:
        build = report.daily_summary if kind == "daily" else report.weekly_summary
        return build(db, day)


def reports(key, latest):
    paths = get_paths()
    period = st.radio("レポートの種類", ["日次", "週次"], horizontal=True)
    kind = "daily" if period == "日次" else "weekly"
    day = st.date_input("対象日（週次は最終日）", latest)
    if day:
        summary = report_data(key, kind, day)
        markdown = report.render_markdown(summary, kind)
        st.markdown(markdown)
        if kind == "daily" and summary.get("date"):
            from pha import advice
            if (text := advice.load(paths, summary["date"])) is not None:
                advice_box(summary["date"], text)
        if st.button("HTML で保存"):
            path = paths.output_dir / "reports" / f"{kind}-{day}.html"
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(report.render_html(markdown) + "\n", encoding="utf-8")
            except OSError:
                st.error("保存先の空き容量と書き込み権限を確認してください。")
            else:
                st.success(f"保存しました　{path}")
        explanation(paths, summary, kind)
    suggestions(key, day)
    experiments(key)


@st.cache_data(max_entries=6)
def suggestion_context(key, day):
    with connect(key) as db:
        return suggest._Context(db, day)


def suggestions(key, day):
    st.subheader("提案")
    if st.button("提案を更新"):
        save_change(
            key[0], suggest.generate, day, suggestion_context(key, day) if day else None
        )
    with connect(key) as db:
        rows = suggest.list_suggestions(db)
    for status in ("new", "accepted", "done", "dismissed"):
        group = [r for r in rows if r["status"] == status]
        st.write(f"**{suggest.STATUS[status]}（{len(group)}件）**")
        for row in group:
            ident = row["id"]
            rating = {1: "👍", -1: "👎"}.get(row["rating"], "未評価")
            with st.container(border=True):
                st.write(row["text"], rating)
                st.caption(pv.evidence(row["evidence_json"]))
                note = st.text_input(
                    "メモ", row["user_note"] or "", key=f"note_{ident}"
                )
                buttons = st.columns(6)
                for col, label, value in zip(
                    buttons, ["👍", "👎", "メモを保存"], [1, -1, row["rating"]]
                ):
                    if col.button(label, key=f"s_{ident}_{label}"):
                        save_change(key[0], suggest.rate, ident, value, note)
                for col, target in zip(buttons[3:], ["accepted", "dismissed", "done"]):
                    if col.button(
                        suggest.STATUS[target],
                        key=f"s_{ident}_{target}",
                        disabled=status == target,
                    ):
                        save_change(key[0], suggest.set_status, ident, target, note)


def review(db, ident, key):
    history = measurement_history(key[:-1])
    result = experiment.evaluate(db, ident, history=history)
    figure = pv.trial_chart(history, result)
    st.session_state.trial_review = (ident, result, figure, key)


def experiments(key):
    st.subheader("実験")
    with st.form("plan"):
        title = st.text_input("タイトル")
        task = st.text_input("やること")
        outcome = st.selectbox(
            "目的の指標", features.COLUMNS, format_func=features.FEATURE_LABELS.get
        )
        days = st.number_input("日数", min_value=1, value=14)
        lag = st.selectbox("遅れ（日）", [0, 1], index=1)
        first = st.date_input("開始日", datetime.now(local_zone()).date())
        if st.form_submit_button("計画を保存"):
            save_change(key[0], experiment.plan, title, task, outcome, days, lag, first)
    with connect(key) as db:
        rows = db.execute(
            """SELECT id,title,status,start_date,end_date,intervention,outcome,lag
                             FROM experiments ORDER BY id DESC"""
        ).fetchall()
    for ident, title, status, first, last, task, outcome, lag in rows:
        with st.container(border=True):
            st.text(f"{title}　{experiment.STATUS[status]}　{first}〜{last}")
            st.text(f"{task}　{features.FEATURE_LABELS[outcome]}　遅れ {lag}日")
            actions = []
            if status == "planned":
                actions.append(("開始", experiment.start))
            if status == "running":
                actions.append(("終了", experiment.stop))
            if status in ("planned", "running"):
                actions.append(("中止", experiment.cancel))
            actions.append(("振り返る", review))
            for col, (label, action) in zip(st.columns(len(actions)), actions):
                if col.button(label, key=f"trial_{ident}_{label}"):
                    save_change(
                        key[0], action, ident, *([key] if action is review else [])
                    )
            current = st.session_state.get("trial_review")
            if current and current[0] == ident and current[3] == key:
                _, result, figure, _ = current
                st.write(pv.statistics(result))
                show_chart(figure, "比較できる記録がありません。")
                st.write(result["interpretation"])
                if result["events"]:
                    st.write("期間中のイベント")
                    table(pv.event_rows(result))
                else:
                    st.caption("期間中のイベント記録はありません。")


def advice_box(day, text):
    from pha.mail import ADVICE_NOTE

    with st.container(border=True):
        st.markdown(f"**今日の助言（AI）**　{day}")
        st.markdown(text)
        st.caption(ADVICE_NOTE)


def advice_today(key, latest):
    """Show the newest morning advice, or offer to write this morning's."""
    from pha import advice

    paths = get_paths()
    saved = advice.latest(paths)
    today = datetime.now(local_zone()).date().isoformat()
    if saved and saved[0] == today:
        advice_box(*saved)
        return
    if not advice.enabled(paths):
        if saved:
            advice_box(*saved)
        st.caption("「設定」の「毎朝の助言」を有効にすると、ここに今日の助言が表示されます。")
        return
    if saved:
        advice_box(*saved)
        st.caption("今朝の助言はまだありません。毎朝のメールを作るときに自動で作ります。")
    if st.button("今日の助言を作る"):
        with st.spinner("助言を作成中…"):
            try:
                summary = report_data(key, "daily", latest)
                if summary.get("date") != today:
                    st.warning(f"今朝の睡眠データがまだ届いていません（最新は {summary.get('date')}）。"
                               "スマホで同期してから、もう一度押してください。")
                    return
                advice.create(paths, summary)
            except (ValueError, OSError) as exc:
                st.error(str(exc) if isinstance(exc, ValueError) else "助言を保存できませんでした。")
                return
        st.rerun()


def explanation(paths, summary, kind):
    try:
        llm = import_module("pha.llm")
    except ImportError:
        llm = None
    if llm is None or not llm.is_enabled(paths):
        st.caption("「設定」で有効にできます（既定では無効。送るのは集計値のみ）")
        return
    if "error" in summary:
        return
    st.subheader("LLM による説明")
    try:
        config = json.loads(
            (paths.secrets_dir / "llm.json").read_text(encoding="utf-8")
        )
        url = config["base_url"]
        target = pv.destination(url)
        messages = llm.build_messages(summary, kind)
    except (OSError, ValueError, KeyError, TypeError):
        st.warning("送信先または送信内容を確認できません。")
        return
    with st.expander("送信内容を確認"):
        st.json(messages)
    token = hashlib.sha256(
        json.dumps([url, config.get("model"), messages]).encode()
    ).hexdigest()
    if target == "手元で処理":
        st.caption(target)
        target = url
    agreed = st.checkbox(
        f"上の内容を{target}に送ることに同意します", key="agree_" + token
    )
    if st.button("説明を作成", disabled=not agreed, key="send_" + token) and agreed:
        try:
            st.session_state.explanation = (token, llm.explain(summary, kind, paths))
        except (ValueError, OSError) as exc:
            st.error(str(exc))
    saved = st.session_state.get("explanation")
    if saved and saved[0] == token:
        result = saved[1]
        st.text(result["text"])
        st.caption(
            f"モデル　{result['model']}　送信先　{pv.destination(result['base_url'])}"
        )


def show(tab):
    # Tests set PHA_DASHBOARD_ALL_TABS to render every tab in one run.
    return tab.open or os.getenv("PHA_DASHBOARD_ALL_TABS") == "1"


def main():
    mobile = st.query_params.get("view") == "record"
    st.set_page_config(page_title="健康データ", layout="centered" if mobile else "wide")
    record.authorize(get_paths())
    path = (get_paths().db_dir / DB_FILENAME).resolve()
    if mobile:
        return record.render(path)
    st.sidebar.caption(f"保存先　{path}")
    paths = get_paths()
    if quality is not None:
        settings.sidebar(paths)
    if not path.is_file():
        st.warning("データベースがありません。「設定」でサインインし、「今すぐ同期」を押してください（端末では `pha sync`）。")
        with st.tabs(["設定"])[0]:
            settings.render(paths, quality is not None)
        return
    with connect((path,)) as db:
        revision = db.execute("""
            SELECT count(*), max(fetch_id), max(ingested_at_utc) FROM ingested_fetches
        """).fetchone()
        sync_revision = db.execute(
            "SELECT * FROM sync_state ORDER BY data_type"
        ).fetchall()
        records_now = db.execute("SELECT * FROM events ORDER BY id").fetchall()
    key = (path, revision, sync_revision)
    event_key = (*key, hashlib.sha256(repr(records_now).encode()).hexdigest())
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
    # Only the selected tab is computed; the others wait until they are opened.
    a, b, c, recovery_tab, record_tab, analysis_tab, report_tab, d, e, preferences = st.tabs(
        [
            "概要",
            "心拍数",
            "睡眠",
            "回復",
            "記録",
            "分析",
            "レポート",
            "活動",
            "日次指標",
            "設定",
        ],
        key="tab",
        on_change="rerun",
    )
    if show(a):
      with a:
        advice_today(key, latest)
        st.subheader("同期状態")
        table(display(sync))
        overview(key, start, end)
    if show(b):
      with b:
        gaps = period_gaps(key, start, end)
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
            )
    if show(c):
      with c:
        sessions, stages, _, _ = observations(key, start, end)
        sleep(sessions, stages, *sleep_data(key, start, end), start)
    if show(recovery_tab):
      with recovery_tab:
        recovery_summary(recovery_data(key, start, end), start)
        recovery_method()
    if show(record_tab):
      with record_tab:
        records(key)
    if show(analysis_tab):
      with analysis_tab:
        if quality is None:
            st.info("分析には装着時間の集計が必要です。")
        else:
            analysis(event_key, start, end)
    if show(report_tab):
      with report_tab:
        if quality is None:
            st.info("レポートには装着時間の集計が必要です。")
        else:
            reports(event_key, latest)
    if show(d):
      with d:
        activity(observations(key, start, end)[2])
    if show(e):
      with e:
        daily = observations(key, start, end)[3]
        if len(daily):
            chart(plot.plot_daily(daily))
        else:
            st.info("日次指標なし")
    if show(preferences):
      with preferences:
        settings.render(paths, quality is not None)


main()
