"""Human-readable measurements for reports and interactive views."""

from decimal import Decimal, ROUND_HALF_UP

import pandas as pd


def _rounded(value):
    return int(Decimal(str(value)).to_integral_value(rounding=ROUND_HALF_UP))


def integer(value, sign=False, missing="—"):
    if pd.isna(value):
        return missing
    n = _rounded(value)
    return ("+" if sign and n > 0 else "") + str(n)


def duration(minutes, sign=False, missing="—"):
    if pd.isna(minutes):
        return missing
    n = _rounded(minutes)
    hours, rest = divmod(abs(n), 60)
    prefix = "-" if n < 0 else "+" if sign and n else ""
    return (
        prefix
        + (f"{hours}時間" if hours else "")
        + (f"{rest}分" if rest or not hours else "")
    )


def amount(value, unit, sign=False):
    if pd.isna(value):
        return "—"
    if unit == "分":
        return duration(value, sign)
    if unit == "時間":
        return duration(value * 60, sign)
    if unit == "点":
        return integer(value, sign) + unit
    return (f"{value:+g}" if sign else f"{value:g}") + (unit or "")
