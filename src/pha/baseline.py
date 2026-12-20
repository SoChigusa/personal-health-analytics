"""Personal baselines on local wake dates."""

from dataclasses import dataclass

import numpy as np
import pandas as pd

from .labels import AVG, HRV, TEMP

MIN_DAYS = 7


@dataclass(frozen=True)
class Metric:
    data_type: str
    field: str
    unit: str
    direction: str = ""
    floor: float = 0
    transform: str = "identity"


# floor: 日々の自然な揺らぎより狭い基準幅にならないための下限
# （安静時心拍数 2 拍/分、心拍変動の対数 0.10 ≒ 10%、呼吸数 0.3 回/分、皮膚温 0.3 ℃）。
METRICS = {
    "rhr": Metric("daily-resting-heart-rate", "beatsPerMinute", "拍/分", "down", 2.0),
    "hrv": Metric("daily-" + HRV, AVG, "ms", "up", 0.10, "log"),
    "rr": Metric("daily-respiratory-rate", "breathsPerMinute", "回/分", "lower_only", 0.3),
    "temp": Metric(TEMP, "nightlyTemperatureCelsius", "℃", "lower_only", 0.3),
}
DISPLAY = {
    "non_rem_hr": Metric("daily-" + HRV, "nonRemHeartRateBeatsPerMinute", "拍/分"),
    "spo2": Metric("daily-oxygen-saturation", "averagePercentage", "%"),
    "google_temp": Metric(TEMP, "baselineTemperatureCelsius", "℃"),
}


def load_daily(conn, start=None, end=None):
    """Inclusive dates. Average multiple observations of the same field per day."""
    fields = METRICS | DISPLAY
    keys = {(m.data_type, m.field): key for key, m in fields.items()}
    rows = conn.execute(
        """SELECT date, data_type, field, avg(value) FROM daily
           WHERE date BETWEEN ? AND ? GROUP BY date, data_type, field""",
        (str(start or ""), str(end or "9999-12-31")),
    )
    days = {}
    for day, kind, field, value in rows:
        if key := keys.get((kind, field)):
            days.setdefault(day, {})[key] = value
    df = pd.DataFrame.from_dict(days, orient="index").reindex(columns=list(fields))
    df.index = pd.to_datetime(df.index).rename("date")
    return df.sort_index()


def _mad(values):
    return np.nanmedian(np.abs(values - np.nanmedian(values)))


def baselines(df, window=28, min_days=MIN_DAYS, exclude_dates=None):
    """Return one date-indexed frame per metric. HRV deviation is in percent."""
    if window < 1 or min_days < 1:
        raise ValueError("window and min_days must be positive")
    df = df.copy()
    df.index = pd.to_datetime(df.index)
    df = df.sort_index()
    dates = [] if exclude_dates is None else list(exclude_dates)
    excluded = df.index.isin(pd.to_datetime(dates))
    result = {}
    for key, metric in METRICS.items():
        if key not in df:
            continue
        raw = df[key].astype(float)
        log = metric.transform == "log"
        x = np.log(raw.where(raw > 0)) if log else raw
        history = x.mask(excluded).rolling(f"{window}D", closed="left", min_periods=0)
        n = history.count().astype(int)
        valid = x.mask(excluded).rolling(f"{window}D", closed="left", min_periods=min_days)
        center = valid.median()
        spread = (valid.apply(_mad, raw=True) * 1.4826).clip(lower=metric.floor)
        delta = x - center
        result[key] = pd.DataFrame({
            "n": n, "center": center, "spread": spread, "z": delta / spread,
            "deviation": np.expm1(delta) * 100 if log else delta,
            "status": np.where(n < min_days, "learning", "ok"),
        })
    return result
