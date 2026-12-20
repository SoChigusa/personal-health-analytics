import argparse
from contextlib import closing

import numpy as np
import pandas as pd
import pytest

from pha import ingest, recovery
from pha.baseline import METRICS, baselines, load_daily
from pha.config import Paths


def test_calendar_history():
    dates = ["2026-01-01", "2026-01-03", "2026-01-04", "2026-01-06"]
    df = pd.DataFrame({"rhr": [90, 60, 60, 64]}, index=dates)
    b = baselines(df, window=3, min_days=2)["rhr"]
    assert b.n.tolist() == [0, 1, 2, 2]
    assert b.status.iloc[1] == "learning"
    assert b.iloc[1][["center", "spread", "z", "deviation"]].isna().all()
    assert b.spread.iloc[2] == pytest.approx(15 * 1.4826)
    floor = METRICS["rhr"].floor
    assert (b.center.iloc[3], b.spread.iloc[3], b.z.iloc[3]) == pytest.approx((60, floor, 4 / floor))
    excluded = baselines(df, 3, 2, [dates[2]])["rhr"]
    assert excluded.z.iloc[2] == b.z.iloc[2]
    assert excluded.n.iloc[3] == 1


def test_log():
    df = pd.DataFrame({"hrv": [10, 40, 30]}, index=pd.date_range("2026-01-01", periods=3))
    b = baselines(df, min_days=2)["hrv"].iloc[-1]
    assert b.center == pytest.approx(np.log(20))
    assert b.deviation == pytest.approx(50)
    assert b.z == pytest.approx(np.log(1.5) / (1.4826 * np.log(2)))


def test_components():
    dates = pd.date_range("2026-01-01", periods=9)
    df = pd.DataFrame(dict(hrv=40., rhr=60., rr=14., temp=34.), index=dates)
    df.iloc[-2] = [
        40 * np.exp(-2 * METRICS["hrv"].floor),
        60 + 1.5 * METRICS["rhr"].floor,
        14 + 2 * METRICS["rr"].floor,
        34 + 2 * METRICS["temp"].floor,
    ]
    df.iloc[-1] = [np.nan, np.nan, 12, 34]
    result = recovery.score_days(df, pd.DataFrame())
    r = result.iloc[-2]
    assert r.status == "partial"
    assert r.hrv_center == pytest.approx(40)
    assert r.hrv_score == pytest.approx(0)
    assert r.rhr_score == pytest.approx(18.75)
    assert r.rr_score == pytest.approx(50)
    assert r.temp_score == pytest.approx(50)
    assert r.sleep_weight == 0
    assert r.hrv_weight == pytest.approx(3500 / 75)
    assert r.score == pytest.approx((18.75 * 25 + 50 * 15) / 75)
    assert r.notes == [
        "心拍変動が普段より大きく低い",
        "安静時心拍数が普段より高い",
        "呼吸数と皮膚温がともに普段より高い",
    ]
    assert result.rr_score.iloc[-1] == 100
    assert pd.isna(result.score.iloc[-1])
    assert result.notes.iloc[-1] == []


def test_command(tmp_path, monkeypatch, capsys):
    paths = Paths(tmp_path, tmp_path / "output")
    monkeypatch.setattr(recovery, "get_paths", lambda: paths)
    with closing(ingest.connect(paths)) as conn:
        conn.executemany(
            """INSERT INTO daily (data_type,point_key,field,date,value,fetch_id)
            VALUES ('daily-resting-heart-rate',?,'beatsPerMinute',?,60,'f')""",
            [(i, f"2026-01-0{i}") for i in range(1, 10)],
        )
        conn.execute("""
            INSERT INTO sessions (data_type,point_key,start_utc,end_utc,summary_json,fetch_id)
            VALUES ('sleep','s','2026-01-08T01:00:00Z','2026-01-08T02:00:00Z',
                    '{"minutesAsleep":60,"minutesAwake":0}','f')
        """)
        conn.commit()
        assert load_daily(conn, "2026-01-02", "2026-01-03").hrv.isna().tolist() == [True]*2
    parser = argparse.ArgumentParser()
    recovery.register(parser.add_subparsers())
    path = tmp_path / "result.csv"
    args = parser.parse_args(["recovery", "--start", "2026-01-07", "--end",
                              "2026-01-09", "--csv", str(path)])
    assert args.handler(args) == 0
    assert "学習中（あと1日分）" in capsys.readouterr().out
    df = pd.read_csv(path)
    assert df.rhr_n.tolist() == [6, 7, 7]
    assert df.sleep_score.notna().tolist() == [False, True, False]
    assert df.score.iloc[-1] == 75


def test_note_boundaries():
    dates = pd.date_range("2026-01-01", periods=8)
    df = pd.DataFrame(dict(hrv=40., rhr=60., rr=14., temp=34.), index=dates)
    df.iloc[-1] = [
        40 * np.exp(-1.5 * METRICS["hrv"].floor),
        60 + 1.5 * METRICS["rhr"].floor,
        14 + 1.5 * METRICS["rr"].floor,
        34 + 1.5 * METRICS["temp"].floor,
    ]
    assert len(recovery.score_days(df, pd.DataFrame()).notes.iloc[-1]) == 3
    df.loc[dates[-1], ["hrv", "rhr"]] = [40, 60]
    df.loc[dates[-1], "temp"] -= 0.01
    assert recovery.score_days(df, pd.DataFrame()).notes.iloc[-1] == []
