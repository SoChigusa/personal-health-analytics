import argparse
from contextlib import closing

import numpy as np
import pandas as pd
import pytest

from pha import correlate as c, events, ingest
from pha.config import Paths


def frame(**columns):
    return pd.DataFrame(columns, index=pd.date_range("2026-01-01", periods=len(next(iter(columns.values())))))


def test_monotone_and_reproducible():
    x = np.arange(40) // 2
    table = frame(x=x, y=x**2, z=np.random.default_rng(4).normal(size=len(x)))
    pairs = [("x", "y", 0), ("x", "z", 0)]
    result = c.correlations(table, pairs)
    assert result.iloc[0].rho == pytest.approx(1)
    assert result.iloc[0].status == "candidate"
    assert result.iloc[0].q == pytest.approx(2 / 5001)
    pd.testing.assert_frame_equal(result, c.correlations(table, pairs))


def test_lag_and_gaps():
    x = np.random.default_rng(2).permutation(50)
    table = frame(x=x, y=np.r_[np.nan, x[:-1]])
    table = table.drop(table.index[15])
    scan = c.lag_scan(table, "x", "y")
    best = scan.loc[scan.rho.idxmax()]
    assert (best.lag, best.n) == (1, 47)
    assert best.rho == pytest.approx(1)
    reverse = c.lag_scan(table, "y", "x")
    assert reverse.loc[reverse.rho.idxmax(), "lag"] == -1


def test_bh():
    assert c.bh_adjust([.04, .01, .03, .002]) == pytest.approx([.04, .02, .04, .008])


def test_quality_and_constant():
    table = frame(x=range(16), y=range(16), z=1, low_wear=False, short_night=False)
    table.loc[table.index[0], "low_wear"] = True
    table.loc[table.index[-1], "short_night"] = True
    a, b = c.correlations(table, [("x", "y", 1), ("z", "x", 0)]).itertuples()
    assert (a.n, a.excluded, a.status) == (13, 2, "insufficient")
    assert b.status == "constant"


def test_event():
    table = frame(travel_count=[1]*5 + [0]*6 + [np.nan, 0],
                  y=[99] + list(range(10, 15)) + list(range(6)) + [99])
    result = c.compare_event(table, "travel", "y")
    assert result["with"] == dict(n=5, mean=12, median=12)
    assert result["without"] == dict(n=6, mean=2.5, median=2.5)
    assert result["difference"] == 9.5
    assert result["ci_low"] < 9.5 < result["ci_high"]
    assert result == c.compare_event(table, "travel", "y")
    assert c.compare_event(table, "travel", "y", min_days=6)["status"] == "insufficient"


def test_join(tmp_path, monkeypatch):
    with closing(ingest.connect(Paths(tmp_path, tmp_path / "out"))) as conn:
        events.add_event(conn, "caffeine", "2026-01-02")
        monkeypatch.setattr(c, "build_features", lambda *_: frame(wear_hours=[22, 22, np.nan]))
        table = c.analysis_table(conn)
    assert table.caffeine_count.tolist()[:2] == [0, 1]
    assert table.caffeine_amount.iloc[0] == table.alcohol_amount.iloc[1] == 0
    assert pd.isna(table.caffeine_amount.iloc[1])
    assert pd.isna(table.caffeine_count.iloc[2])
    assert table.caffeine_last_clock_min.isna().all()


def test_cli(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(c, "get_paths", lambda: Paths(tmp_path, tmp_path / "out"))
    parser = argparse.ArgumentParser()
    c.register(parser.add_subparsers())
    path = tmp_path / "results.csv"
    args = parser.parse_args(["correlate", "--days", "7", "--lags", "--csv", str(path)])
    assert args.handler(args) == 0
    output = capsys.readouterr().out
    assert "データ不足（0 日／必要 14 日）" in output
    assert "逆向き" in output and output.strip().endswith(c.NOTICE)
    assert len(pd.read_csv(path)) == 15


def test_missing_event_records():
    table = frame(y=range(20), caffeine_count=0, caffeine_last_clock_min=np.nan,
                  caffeine_amount=0, late_meal_count=0)
    pairs = [(x, "y", 1) for x in ("caffeine_last_clock_min", "caffeine_amount", "late_meal_count")]
    rows = c.correlations(table, pairs)
    assert rows.status.tolist() == ["no_events"] * 3
    assert c._display(rows.iloc[0]) == "記録なし（pha log add caffeine で記録すると分析できます）"
    table.loc[table.index[-1], "caffeine_count"] = 1
    assert c.correlations(table, pairs).iloc[0].status == "insufficient"


def test_event_exclusions():
    table = frame(x=range(6), y=range(6), travel_count=[0, 1, 0, 0, 0, 0],
                  illness_count=[0, 0, 1, 0, 0, 0])
    row = c.correlations(table, [("x", "y", 1)], exclude_kinds="travel,illness").iloc[0]
    assert (row.n, row.excluded) == (1, 4)
    assert c.lag_scan(table, "x", "y", [0], exclude_kinds=["travel"]).iloc[0].n == 4


def test_cli_exclusion_before_start(tmp_path, monkeypatch, capsys):
    paths = Paths(tmp_path, tmp_path / "out")
    monkeypatch.setattr(c, "get_paths", lambda: paths)
    with closing(ingest.connect(paths)) as conn:
        events.add_event(conn, "travel", "2026-01-01")
        events.add_event(conn, "illness", "2026-01-03")
    parser = argparse.ArgumentParser()
    c.register(parser.add_subparsers())
    args = parser.parse_args(["correlate", "--start", "2026-01-02", "--end", "2026-01-04",
                              "--exclude-kinds", "travel,illness"])
    assert args.handler(args) == 0
    assert "イベントによる除外日数　3 日" in capsys.readouterr().out
