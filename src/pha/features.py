"""Daily features by local wake date or activity start date, without lags."""

import json
from datetime import datetime
from math import nan

import pandas as pd

from .exercise_names import EXERCISES
from . import baseline, fmt, quality, recovery, sleep, wear as wearing

_FEATURES = {
    "tst_min": ("睡眠時間", "分"),
    "efficiency_pct": ("睡眠効率", "%"),
    "waso_min": ("入眠後の覚醒時間", "分"),
    "deep_pct": ("深い睡眠の割合", "%"),
    "rem_pct": ("レム睡眠の割合", "%"),
    "onset_local_clock_min": ("就寝時刻・現地", "分"),
    "midpoint_sd_min": ("睡眠中点の標準偏差", "分"),
    "sleep_score": ("睡眠スコア", "点"),
    "short_night": ("短い睡眠", ""),
    "recovery_score": ("回復スコア", "点"),
    "rhr": ("安静時心拍数", "拍/分"),
    "hrv": ("心拍変動", "ms"),
    "rr": ("呼吸数", "回/分"),
    "temp": ("夜間皮膚温", "℃"),
    "rhr_z": ("安静時心拍数の標準化値", ""),
    "hrv_z": ("心拍変動の標準化値", ""),
    "rr_z": ("呼吸数の標準化値", ""),
    "temp_z": ("夜間皮膚温の標準化値", ""),
    "steps": ("歩数", "歩"),
    "active_kcal": ("活動消費エネルギー", "kcal"),
    "distance_km": ("移動距離", "km"),
    "exercise_min": ("運動時間", "分"),
    "exercise_count": ("運動回数", "回"),
    "azm": ("アクティブゾーン時間", "分"),
    "hr_zone_moderate_min": ("中強度の心拍ゾーン時間", "分"),
    "hr_zone_vigorous_min": ("高強度の心拍ゾーン時間", "分"),
    "last_exercise_end_clock_min": ("最後の運動終了時刻・現地", "分"),
    "wear_hours": ("推定装着時間", "時間"),
    "tz_change": ("時差の変化", ""),
    "low_wear": ("装着時間が20時間未満", ""),
}
COLUMNS = list(_FEATURES)
FEATURE_LABELS = {
    key: f"{label}（{unit}）" if unit else label
    for key, (label, unit) in _FEATURES.items()
}
FEATURE_UNITS = {key: unit for key, (_, unit) in _FEATURES.items()}


def _activity(conn):
    return pd.read_sql_query(f"""
        SELECT date({quality._local('start')}) AS date,
            sum(CASE WHEN data_type='steps' AND field='count' THEN value END) steps,
            sum(CASE WHEN data_type='active-energy-burned' AND field='kcal'
                THEN value END) active_kcal,
            sum(CASE WHEN data_type='distance' AND field='millimeters'
                THEN value END) / 1000000.0 distance_km
        FROM intervals WHERE data_type IN ('steps','active-energy-burned','distance')
        GROUP BY 1
    """, conn, index_col="date", parse_dates=["date"])


def _minutes(duration):
    return float(duration.removesuffix("s")) / 60 if duration else nan


def offsets(conn):
    """UTC offsets seen on each local day, most frequent first."""
    queries = []
    for table in ("samples", "intervals", "sessions"):
        prefix, field = ("time", "utc_offset") if table == "samples" else ("start", "start_offset")
        queries.append(f"""SELECT date({quality._local(prefix)}) day,
            cast({field} as integer) seconds, count(*) n FROM {table}
            WHERE {field} IS NOT NULL GROUP BY 1,2""")
    rows = conn.execute(f"""SELECT day, seconds FROM ({" UNION ALL ".join(queries)})
        GROUP BY day, seconds ORDER BY day, sum(n) DESC, seconds""")
    seen = {}
    for day, seconds in rows:
        seen.setdefault(pd.Timestamp(day), []).append(seconds)
    return pd.Series({day: tuple(v) for day, v in seen.items()}, dtype=object,
                     index=pd.DatetimeIndex(list(seen)))


def _new_offset(modes, day):
    """The offset first seen on day (absent the day before), with the previous usual one."""
    before, today = modes.get(day - pd.Timedelta(days=1)), modes.get(day)
    if before is None or today is None:
        return None
    new = [o for o in today if o not in before]
    return (before[0], new[0]) if new else ()


def changes(modes):
    # A move shows on the day the new offset first appears, even if the old one
    # still dominates that day; the following day is then not a change.
    values = {day: _new_offset(modes, day) for day in modes.index}
    return pd.Series({d: (None if v is None else bool(v)) for d, v in values.items()},
                     dtype=object, index=modes.index)


def transition(modes, day):
    def label(seconds):
        h, m = divmod(abs(int(seconds)) // 60, 60)
        return f"UTC{'-' if seconds < 0 else '+'}{h}時間" + (f"{m}分" if m else "")

    found = _new_offset(modes, pd.Timestamp(day))
    if found:
        return f"{label(found[0])}→{label(found[1])}"


def _sessions(conn):
    for start, end, offset, end_offset, label, summary in conn.execute("""
        SELECT start_utc,end_utc,start_offset,end_offset,label,summary_json
        FROM sessions WHERE data_type='exercise' ORDER BY rtrim(end_utc,'Z')
    """):
        a, b = datetime.fromisoformat(start), datetime.fromisoformat(end)
        local_end = sleep._local(b, end_offset)
        info = json.loads(summary or "{}")
        local_start = sleep._local(a, offset)
        minutes = _minutes(info.get("activeDuration")) if info.get("activeDuration") else (b-a).total_seconds()/60
        metrics = info.get("metricsSummary") or {}
        zones = metrics.get("heartRateZoneDurations") or {}
        yield local_start, local_end, info, label, minutes, metrics, zones


def exercises(conn, start, end):
    result = []
    for a, b, info, label, minutes, metrics, _ in _sessions(conn):
        if str(start) <= a.date().isoformat() <= str(end):
            name = EXERCISES.get(info.get("exerciseType") or label, "その他の運動")
            result.append(dict(
                name=info.get("displayName") or name, type_name=name,
                start=a.strftime("%H:%M"), end=b.strftime("%H:%M"), minutes=minutes,
                bpm=float(metrics.get("averageHeartRateBeatsPerMinute", nan)),
                azm=float(metrics.get("activeZoneMinutes", nan)),
                kcal=float(metrics.get("caloriesKcal", nan)),
                km=float(metrics.get("distanceMillimeters", nan))/1e6,
            ))
    return result


def exercise_text(item):
    parts = [item["name"], f"{item['start']}〜{item['end']}", fmt.duration(item["minutes"])]
    for key, title, unit in (("bpm", "平均心拍数", "拍/分"), ("azm", "アクティブゾーン時間", "分"),
                             ("kcal", "消費カロリー", "kcal"), ("km", "距離", "km")):
        value = item[key]
        if pd.notna(value):
            parts.append(title + (f"{value:.1f}km" if key == "km" else fmt.amount(value, unit)))
    return "　".join(parts)


def _exercise(conn):
    rows = []
    for a, local_end, _, _, minutes, metrics, zones in _sessions(conn):
        rows.append({
            "date": pd.Timestamp(a.date()),
            "exercise_min": minutes,
            "exercise_count": 1,
            "azm": float(metrics.get("activeZoneMinutes", nan)),
            "hr_zone_moderate_min": _minutes(zones.get("moderateTime")),
            "hr_zone_vigorous_min": _minutes(zones.get("vigorousTime")),
            "last_exercise_end_clock_min": local_end.hour * 60 + local_end.minute,
        })
    if not rows:
        return pd.DataFrame(index=pd.DatetimeIndex([]))
    sessions = pd.DataFrame(rows)
    clock = sessions.pop("last_exercise_end_clock_min")
    totals = sessions.groupby("date").sum(min_count=1)
    totals[clock.name] = clock.groupby(sessions.date).last()
    return totals


def build_features(conn, start=None, end=None, *, nights=None, by_day=None) -> pd.DataFrame:
    """Inclusive local dates. Compute rolling metrics before slicing history."""
    if by_day is None:
        by_day = wearing.minutes(conn)
    if nights is None:
        nights = sleep.nights(conn, by_day=by_day)
    else:
        nights = nights.copy()
    daily = baseline.load_daily(conn)
    wear = quality.wear_by_day(conn, by_day=by_day, details=False).set_index("date")[["wear_hours"]].astype(float)
    wear.index = pd.to_datetime(wear.index)
    activity = _activity(conn)
    exercise = _exercise(conn)
    frames = [wear, activity, exercise, changes(offsets(conn)).rename("tz_change")]
    if not daily.empty or not nights.empty:
        # score_days also returns the total from sleep_score.score_nights.
        days = recovery.score_days(daily, nights).set_index("date")
        frames.append(days.rename(columns={"score": "recovery_score"}))
    if not nights.empty:
        nights["midpoint_sd_min"] = sleep.regularity(nights).midpoint_sd_min
        nights["short_night"] = nights["flags"].map(lambda flags: "short_night" in flags)
        frames.append(nights.set_index(pd.to_datetime(nights.sleep_date)))

    df = pd.concat(frames, axis=1, sort=True)
    first = pd.Timestamp(start).normalize() if start is not None else df.index.min()
    last = pd.Timestamp(end).normalize() if end is not None else df.index.max()
    index = pd.DatetimeIndex([], name="date")
    if pd.notna(first) and pd.notna(last):
        index = pd.date_range(first, last, name="date")
    df = df.reindex(index=index, columns=COLUMNS)
    worn = df.wear_hours.notna()
    df.loc[~df.index.isin(exercise.index), "exercise_min":"hr_zone_vigorous_min"] = 0
    df.loc[~worn, "steps":"last_exercise_end_clock_min"] = nan
    df["low_wear"] = (df.wear_hours < 20).where(worn)
    return df
