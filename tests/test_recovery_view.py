from math import exp

import pandas as pd
import pytest

from pha.dashboard import recovery_view as rv


def test_recovery_history_and_charts(monkeypatch):
    days = pd.date_range("2026-01-01", periods=30)
    daily = pd.DataFrame({"hrv": 40.0, "rhr": 60.0, "spo2": 97.0}, index=days)
    daily.loc[days[-1], ["hrv", "rhr"]] = [44.0, None]

    def measurements(db, start, end):
        assert (start, end) == (days[0].date(), days[-1].date())
        return daily

    monkeypatch.setattr(rv.baseline, "load_daily", measurements)
    monkeypatch.setattr(rv.sleep, "nights", lambda *args: pd.DataFrame())
    df = rv.load(None, days[-1].date(), days[-1].date())
    assert df.hrv_n.iloc[-2] == 28
    assert pd.isna(df.score.iloc[0])
    assert "あと 7 日分" in rv.score_chart(df.iloc[:1]).data[0].text[0]
    last = df.tail(1)
    low, high, center, values = rv.metric_chart(last, "hrv").data
    assert low.y[0] == pytest.approx(40 * exp(-0.1))
    assert high.y[0] == pytest.approx(40 * exp(0.1))
    assert center.y[0] == pytest.approx(40)
    assert "+10.00%" in values.text[0]
    assert "普段からの離れ具合 +0.95" in values.text[0]
    bar, total = rv.score_chart(last).data
    assert bar.y[0] == pytest.approx(last.hrv_score.iloc[0])
    assert "安静時心拍数：欠測" in total.text[0]
    assert rv.daily_table(last)["安静時心拍数"].iloc[0] == ""
    reference = rv.reference_chart(last, "spo2")
    assert reference.data[0].y[0] == 97
    axis = reference.layout.xaxis
    assert (axis.tickangle, axis.tickformat, axis.nticks) == (0, "%m/%d", 4)
    assert rv.reference_chart(last, "google_temp") is None
