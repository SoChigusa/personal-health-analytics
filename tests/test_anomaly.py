import argparse
import json
from io import StringIO

import pandas as pd
import pytest

from pha import anomaly


def frame(n, **columns):
    return pd.DataFrame(columns, index=pd.date_range("2026-01-01", periods=n))


def detect(df):
    result = anomaly.detect(df)
    assert not result.message.str.contains("病気|診断|感染|疾患|疾病").any()
    return result


@pytest.mark.parametrize("key,sign", [("rhr", 1), ("rr", 1), ("temp", 1), ("hrv", -1)])
def test_single(key, sign):
    df = frame(5, **{key: 50, key + "_z": [sign * v for v in (2.49, -3, 2.5, 3, 4)]},
               low_wear=[False]*3 + [True, False], short_night=[False]*4 + [True])
    result = detect(df)
    assert result.kind.tolist() == ["single"]
    assert result.iloc[0].start_date == df.index[2]
    assert result.iloc[0]["values"][key] == {"value": 50, "z": sign * 2.5}


def test_run_break_and_peak():
    df = frame(8, hrv=40, hrv_z=[-2, -2, -1.49, -1.5, -3, None, 0, -1.5],
               low_wear=[False]*6 + [True, False])
    result = detect(df)
    assert result.kind.tolist() == ["sustained"]
    row = result.iloc[0]
    assert (row.start_date, row.end_date) == (df.index[3], df.index[-1])
    assert row.magnitude == 3
    assert "3日" in row.message and "低い" in row.message


def test_multi_merges_single():
    df = frame(2, rhr=65, rr=15, temp=35, rhr_z=[1.5, 3], rr_z=1.5, temp_z=[1.49, 1.5])
    result = detect(df)
    assert result.kind.tolist() == ["multi"]
    assert result.iloc[0].metrics == ["rhr", "rr", "temp"]
    assert result.iloc[0].magnitude == 3


@pytest.mark.parametrize("key,base,floor", [("tst_min", 450, 30), ("efficiency_pct", 90, 3)])
def test_sleep_history(key, base, floor):
    df = frame(8, **{key: [base]*7 + [base - 2.5*floor]})
    assert detect(df).kind.tolist() == ["single"]
    assert detect(df.iloc[1:]).empty
    df.loc[df.index[0], "short_night"] = True
    assert detect(df).empty
    df.index = [df.index[0] - pd.Timedelta(days=30), *df.index[1:]]
    assert detect(df.drop(columns="short_night")).empty


@pytest.mark.parametrize("delta", [3, -3])
def test_shift(delta):
    df = frame(28, rhr=[60]*5 + [None]*18 + [60 + delta]*5)
    result = detect(df)
    assert result.kind.tolist() == ["level_shift"]
    row = result.iloc[0]
    assert row.start_date == df.index[-7]
    assert row.magnitude == 1.5
    assert ("上昇" if delta > 0 else "低下") in row.message
    assert detect(df.iloc[:-1]).empty
    assert detect(df.iloc[1:]).empty
    assert detect(df.replace(60 + delta, 62.99)).empty
    df.loc[df.index[0], "low_wear"] = True
    assert detect(df).empty


def test_command(monkeypatch, capsys, tmp_path):
    parser = argparse.ArgumentParser()
    anomaly.register(parser.add_subparsers())
    monkeypatch.setattr(anomaly.ingest, "connect", lambda paths: StringIO())
    df = frame(8, tst_min=[450]*7 + [375])
    monkeypatch.setattr(anomaly, "build_features", lambda conn, end: df.loc[:pd.Timestamp(end)] if end else df)
    path = tmp_path / "events.csv"
    args = parser.parse_args(["anomalies", "--days", "1", "--csv", str(path)])
    assert args.handler(args) == 0
    assert json.loads(pd.read_csv(path).iloc[0]["values"])["tst_min"]["z"] == -2.5
    assert "単発" in capsys.readouterr().out
    args = parser.parse_args(["anomalies", "--start", "2026-01-01", "--end", "2026-01-07"])
    args.handler(args)
    assert capsys.readouterr().out.splitlines() == [
        "通常の範囲からの大きな逸脱はありませんでした",
        "これは本人の普段の値からの統計的な逸脱で、診断ではありません。",
    ]


def test_sleep_uses_mad_above_floor():
    history = [360, 390, 390, 450, 510, 510, 540]
    boundary = 450 - 2.5 * 60 * 1.4826
    assert detect(frame(8, tst_min=history + [boundary + 1])).empty
    result = detect(frame(8, tst_min=history + [boundary]))
    assert result.kind.tolist() == ["single"]
    assert result.iloc[0].magnitude == pytest.approx(2.5)


def test_merged_shifts():
    df = frame(17, rhr=[60]*10 + [64]*3 + [68]*4)
    row, = detect(df).itertuples()
    assert (row.start_date, row.end_date) == (df.index[7], df.index[-1])
    assert row.magnitude == 4
    assert row.message.startswith("安静時心拍数の直近7日（測定7日、〜2026-01-17）の中央値が、")
    assert "その前の10日" in row.message and "最大 8" in row.message


def test_exclude_events():
    df = frame(4, rhr=65, rhr_z=[3, 3, 0, 3], travel_count=[1, 0, 0, 0])
    result = anomaly.detect(df, exclude_kinds=["travel"])
    assert result.start_date.tolist() == [df.index[-1]]


def test_adjacent_shift_windows():
    raw = frame(29, rhr=[60]*10 + [65]*12 + [75]*7).rhr
    covered = {(day, "rhr") for day in raw.index if day not in raw.index[[13, 20, 28]]}
    shifts = list(anomaly._shifts("rhr", raw, covered))
    assert [row[:2] for row in shifts] == [(raw.index[7], raw.index[20]),
                                          (raw.index[22], raw.index[28])]
