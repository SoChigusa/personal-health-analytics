import sqlite3
from contextlib import closing
from datetime import date

import pandas as pd
import pytest

from pha import demo
from pha.dashboard import sleep_view as view


def test_sleep_figures(tmp_path):
    path = demo.make_demo_db(tmp_path / "demo.db")
    end = date(2026, 1, 11)
    with closing(sqlite3.connect(path)) as db:
        raw = view.load(db, end, end)
        assert view.score_chart(raw) is None
        assert view.trends(raw.head(3), view.SD, "分", "規則性") is None
        assert view.nightly_table(raw)["スコア"].eq("").all()
        db.execute("""UPDATE sessions SET summary_json='{"minutesAsleep":420}'""")
        df = view.load(db, end, end)

    fig = view.score_chart(df)
    assert fig.layout.barmode == "stack"
    *bars, line = fig.data
    assert "睡眠構成：段階データ不足のため除外" in line.text[-1]
    assert "規則性" in line.text[0]
    assert pd.isna(bars[-1].y[0])
    for i, score in enumerate(line.y):
        assert sum(b.y[i] for b in bars if pd.notna(b.y[i])) == pytest.approx(score)
    fig = view.trends(df, {"tst_min": "睡眠時間"}, "分", "睡眠時間", deltas=True)
    assert fig.data[0].text[0] == ""
    assert fig.layout.yaxis.title.text == "時間"
    assert fig.data[0].y[-1] == 7
    assert fig.data[0].customdata[-1] == "7時間"
    assert "0分" in fig.data[0].text[-1]

    df.at[df.index[-1], "utc_offset_changed"] = True
    df.at[df.index[-1], "flags"] = ["tz_change", "short_night", "unknown"]
    bed, wake = view.clock_chart(df).data
    assert bed.text[-1] == "23:00"
    assert wake.text[-1] == "07:00"
    assert bed.marker.symbol[-1] == "diamond"
    assert view.nightly_table(df).iloc[0]["フラグ"] == "時差あり、3時間未満、unknown"
