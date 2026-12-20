"""Daily features by local wake date or activity start date, without lags."""

import json
from datetime import datetime
from math import nan

import pandas as pd

from . import baseline, quality, recovery, sleep, wear as wearing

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


def _exercise(conn):
    rows = []
    for start, end, offset, end_offset, summary in conn.execute("""
        SELECT start_utc,end_utc,start_offset,end_offset,summary_json
        FROM sessions WHERE data_type='exercise' ORDER BY rtrim(end_utc,'Z')
    """):
        a, b = datetime.fromisoformat(start), datetime.fromisoformat(end)
        local_end = sleep._local(b, end_offset)
        metrics = json.loads(summary or "{}").get("metricsSummary") or {}
        zones = metrics.get("heartRateZoneDurations") or {}
        rows.append({
            "date": pd.Timestamp(sleep._local(a, offset).date()),
            "exercise_min": (b - a).total_seconds() / 60,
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
    frames = [wear, activity, exercise]
    if not daily.empty or not nights.empty:
        # score_days also returns the total from sleep_score.score_nights.
        days = recovery.score_days(daily, nights).set_index("date")
        frames.append(days.rename(columns={"score": "recovery_score"}))
    if not nights.empty:
        nights["midpoint_sd_min"] = sleep.regularity(nights).midpoint_sd_min
        nights["short_night"] = nights["flags"].map(lambda flags: "short_night" in flags)
        frames.append(nights.set_index(pd.to_datetime(nights.sleep_date)))

    df = pd.concat(frames, axis=1)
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
