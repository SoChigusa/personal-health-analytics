"""Single-day mobile entry."""
from contextlib import closing
from datetime import date, datetime, time, timedelta
import hmac
import os
import sqlite3

import pandas as pd
import streamlit as st

from pha import auth, events, features, fmt, sleep, wear
from pha.resources import local_zone
from .access import access_key


def authorize(paths):
    if os.getenv("PHA_DASHBOARD_LAN") != "1":
        return
    try:
        key = access_key(paths)
    except (auth.AuthError, OSError):
        st.error("アクセス鍵が必要です")
        st.stop()
    supplied = st.query_params.get("key", st.session_state.get("dashboard_key", ""))
    if not hmac.compare_digest(key.encode(), supplied.encode()):
        st.error("アクセス鍵が必要です")
        st.stop()
    st.session_state.dashboard_key = key
    # Keep the key in the address so the page can be bookmarked on each device.
    st.query_params["key"] = key


def navigate(record):
    st.query_params.clear()
    if record:
        st.query_params["view"] = "record"
    st.rerun()


def render(path):
    try:
        initial = date.fromisoformat(st.query_params.get("date", ""))
    except ValueError:
        initial = datetime.now(local_zone()).date() - timedelta(days=1)
    st.header("生活習慣の記録")
    day = st.date_input("日付", initial)
    if not path.is_file():
        st.warning("先にダッシュボードで同期してください。")
    else:
        try:
            with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db:
                form(db, day)
        except (sqlite3.Error, pd.errors.DatabaseError, ValueError):
            st.error("記録を読み書きできませんでした。")
    if st.button("ダッシュボードを開く", type="tertiary"):
        navigate(False)


def automatic(db, day):
    st.subheader("機器のデータから分かったこと（入力不要）")
    modes = features.offsets(db)
    steps = features._activity(db).steps.get(pd.Timestamp(day))
    worn = wear.minutes(db).get(str(day))
    items = features.exercises(db, day, day)
    naps = list(sleep.daily_naps(db, day))
    if pd.Timestamp(day) not in modes and not (items or naps or worn) and pd.isna(steps):
        sync = db.execute("SELECT max(last_run_utc) FROM sync_state WHERE last_status='success'").fetchone()[0]
        st.caption(f"まだ同期されていません（最終同期 {sync or '不明'}）")
        return
    for item in items:
        st.text("運動　" + features.exercise_text(item))
    for stamp, minutes in naps:
        st.text(f"昼寝　{stamp}から {fmt.duration(minutes)}")
    st.text(f"合計歩数 {fmt.amount(steps, '歩')}　推定装着時間 {fmt.duration(len(worn) if worn else None)}")
    if change := features.transition(modes, day):
        st.info(f"時差の変化を検出（{change.replace('→', ' → ')}）。移動にチェックしなくても分析で扱います。")


def form(db, day):
    automatic(db, day)
    rows = events.list_events(db, day, day)
    old = {}
    for kind, group in rows.groupby("kind"):
        amounts = group.amount.dropna()
        old[kind] = dict(
            amount=None if amounts.empty else float(amounts.iloc[-1] if kind == "stress" else amounts.sum()),
            time=group.time.dropna().max() if group.time.notna().any() else None,
            note="\n".join(group.note.dropna()) or None,
        )

    def previous(kind, field="amount"):
        return old.get(kind, {}).get(field)

    def clock(kind, label):
        value = previous(kind, "time")
        t = st.time_input(label + "（任意）", time.fromisoformat(value) if value else None, step=60)
        return t.strftime("%H:%M") if t else None

    def choose(label, options, value):
        if value is not None and value not in options:
            options[value] = f"{value:g}"
        return st.selectbox(label, list(options), index=None if value is None else list(options).index(value),
                            format_func=options.get, placeholder="未入力")

    st.caption("保存すると、この日の種類ごとの記録を1件にまとめて置き換えます。「その他」と過去の運動・昼寝のメモは残ります。")
    st.caption("最後に飲んだ時刻や食事の時刻を入れると、睡眠との関係の分析に役立ちます。")
    with st.form(f"day-{day}"):
        mg = previous("caffeine")
        cups = choose("カフェイン", {0:"なし", 95:"1杯（約95mg）", 190:"2杯", 285:"3杯以上"},
                      mg if mg in (0, 95, 190, 285) else None)
        exact = st.number_input("カフェイン（mg、任意・杯数より優先）", 0.0,
                                value=mg if mg not in (0, 95, 190, 285) else None)
        amounts = {"caffeine": exact if exact is not None else cups}
        times = {"caffeine": clock("caffeine", "カフェインを最後に飲んだ時刻")}
        amounts["alcohol"] = choose("飲酒", {i: f"{i}杯" + ("以上" if i == 5 else "") for i in range(6)},
                                    previous("alcohol"))
        times["alcohol"] = clock("alcohol", "お酒を最後に飲んだ時刻")
        flags = {"late_meal": st.checkbox("遅い食事", "late_meal" in old)}
        times["late_meal"] = clock("late_meal", "食事の時刻")
        amounts["stress"] = choose("ストレス", {i:str(i) for i in range(1, 6)}, previous("stress"))
        for kind in ("illness", "travel"):
            flags[kind] = st.checkbox(events.KINDS[kind].name, kind in old)
        note = st.text_area("メモ（任意）", previous("note", "note") or "")
        st.caption("メモは大規模言語モデル（LLM）には送信されません。")
        if not st.form_submit_button("保存", type="primary"):
            return

    changes = {"note": {"note": note} if note.strip() else None}
    for kind, enabled in flags.items():
        changes[kind] = old.get(kind, {}).copy() if enabled else None
        if enabled and kind in times:
            changes[kind]["time"] = times[kind]
    for kind, amount in amounts.items():
        stamp = times.get(kind, previous(kind, "time"))
        keep = amount is not None or stamp or (kind in old and previous(kind) is None)
        changes[kind] = dict(amount=amount, time=stamp, note=previous(kind, "note")) if keep else None
    events.replace_events(db, day, changes)
    st.success("保存しました")
    st.subheader(f"{day} の記録")
    saved = events.list_events(db, day, day)
    if saved.empty:
        st.caption("記録なし")
    for row in saved.itertuples():
        amount = "" if pd.isna(row.amount) else f"{row.amount:g}{row.unit}"
        parts = [events.KINDS[row.kind].name, amount, row.time, row.note]
        st.text(" ".join(part for part in parts if pd.notna(part) and part))
