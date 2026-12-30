import argparse
import json
import random
from datetime import UTC, datetime, timedelta

import pandas as pd
import pytest

from pha import ingest, sleep
from pha.config import Paths
from pha.sleep_score import WEIGHTS, score_nights


@pytest.fixture
def paths(tmp_path):
    return Paths(tmp_path, tmp_path / "output")


@pytest.fixture
def db(paths):
    conn = ingest.connect(paths)
    yield conn
    conn.close()


def session(hour, nap=False, offset="0s"):
    start = datetime(2026, 12, 12, tzinfo=UTC) + timedelta(hours=hour)

    def span(a, b):
        return {
            "startTime": (start + timedelta(minutes=a)).isoformat(),
            "endTime": (start + timedelta(minutes=b)).isoformat(),
            "startUtcOffset": "0s",
            "endUtcOffset": offset if b == 60 else "0s",
        }

    return {
        "sleep": {
            "type": "STAGES",
            "interval": span(0, 60),
            "metadata": {
                "mainSleep": False,
                "nap": nap,
                "processed": True,
                "stagesStatus": "SUCCEEDED",
            },
            "summary": {
                "minutesAsleep": "45",
                "minutesAwake": "15",
                "stagesSummary": [{"type": "LIGHT", "minutes": "45"}],
            },
            "stages": [
                dict(type=k, **span(a, b))
                for k, a, b in [
                    ("AWAKE", 0, 5),
                    ("LIGHT", 5, 30),
                    ("AWAKE", 30, 36),
                    ("LIGHT", 36, 56),
                    ("AWAKE", 56, 60),
                ]
            ],
            "shortAwakenings": [span(10, 11)],
        }
    }


def load(paths, db, *records):
    folder = paths.raw_dir / "sleep" / "one"
    folder.mkdir(parents=True)
    (folder / "manifest.json").write_text(
        json.dumps({"status": "complete", "pages": [{"file": "page"}]})
    )
    (folder / "page").write_text(json.dumps({"dataPoints": records}))
    assert ingest.ingest_all(paths, db)["sleep"] == len(records)


def test_rebuild_and_split(paths, db, monkeypatch, capsys):
    load(paths, db, session(22), session(25), session(36), session(34, True))
    db.execute("UPDATE meta SET value='2'")
    db.execute("DELETE FROM sleep_metadata")
    db.execute("INSERT INTO api_daily_rollups VALUES ('a','b','c',1,'d','e')")
    ingest.ingest_all(paths, db)
    assert db.execute("SELECT value FROM meta").fetchone() == (str(ingest.SCHEMA_VERSION),)
    assert not db.execute("SELECT * FROM api_daily_rollups").fetchall()
    assert db.execute(
        "SELECT main_sleep,nap,processed,manually_edited FROM sleep_metadata"
    ).fetchone() == (0, 0, 1, None)
    df = sleep.nights(db)
    assert len(df) == 1
    r = df.iloc[0]
    assert (r.sleep_date, r.n_sessions, r.n_naps, r.nap_minutes) == (
        "2026-12-13",
        2,
        2,
        90,
    )
    assert (r.time_in_bed_min, r.tst_min, r.awake_min, r.efficiency_pct) == (
        120,
        90,
        30,
        75,
    )
    assert (
        r.waso_min,
        r.long_awakenings,
        r.short_awakenings,
        r.gap_between_sessions_min,
    ) == (21, 2, 2, 120)
    assert r.light_pct == 100 and r.deep_pct == r.rem_pct == 0
    assert r["flags"] == ["low_wear", "fragmented", "short_night"]
    assert r.midpoint_local_clock_min == pytest.approx(720.167, abs=0.01)
    monkeypatch.setattr(sleep, "get_paths", lambda: paths)
    parser = argparse.ArgumentParser()
    sleep.register(parser.add_subparsers())
    path = paths.data_dir / "out.csv"
    args = parser.parse_args(["sleep", "--days", "1", "--csv", str(path)])
    assert args.handler(args) == 0
    assert "SRI" in capsys.readouterr().out
    assert pd.read_csv(path).score_version.tolist() == ["sleep-score-v1"]


def test_dates_clocks(paths, db):
    evening = session(17)
    evening["sleep"]["metadata"]["mainSleep"] = True
    load(paths, db, evening, session(47.5), session(72.5, offset="3600s"))
    df = sleep.nights(db)
    assert df.sleep_date.tolist() == ["2026-12-13", "2026-12-14", "2026-12-15"]
    assert df.onset_local_clock_min.iloc[1:].mean() == 720
    assert "tz_change" in df.iloc[-1]["flags"]
    assert df.iloc[-1].wake_local_clock_min == 870


def test_flagged_split_night(paths, db):
    first, second = session(22.25, True), session(25 + 26 / 60, True)
    del first["sleep"]["metadata"]["mainSleep"]
    second["sleep"]["metadata"]["mainSleep"] = True
    for record, minutes in [(first, 83), (second, 137)]:
        data = record["sleep"]
        start = datetime.fromisoformat(data["interval"]["startTime"])
        data["interval"]["endTime"] = (start + timedelta(minutes=minutes)).isoformat()
        data["summary"] = {"minutesAsleep": str(minutes), "minutesAwake": "0"}
        data["stages"] = [dict(type="LIGHT", **data["interval"])]
        data["shortAwakenings"] = []
    load(paths, db, first, second)
    df = sleep.nights(db)
    assert df.sleep_date.tolist() == ["2026-12-13"]
    r = df.iloc[0]
    assert (r.n_sessions, r.api_nap_flagged, r.n_naps, r.tst_min) == (2, 2, 0, 220)


def test_travel(paths, db):
    records = []
    for day, offset in enumerate(["-18000s"] * 2 + ["-28800s"] * 4):
        record = split_record(day * 24 + 10.5, 180, [("LIGHT", 180)])
        data = record["sleep"]
        for part in [data["interval"], *data["stages"], *data["shortAwakenings"]]:
            part["startUtcOffset"] = part["endUtcOffset"] = offset
        records.append(record)
    load(paths, db, *records)
    df = sleep.nights(db)
    assert df.midpoint_local_clock_min.nunique() == 2
    reg = sleep.regularity(df, window=4)
    assert reg.tz_change_in_window.tolist() == [False, False, True, True, True, False]
    for key in ("midpoint", "onset", "wake"):
        assert reg[key + "_sd_min"].iloc[3:].tolist() == pytest.approx([0] * 3)
    assert score_nights(df, reg).regularity_score.iloc[3] == 100


def test_utc_midnight(paths, db):
    load(paths, db, *(split_record(h, 180, [("LIGHT", 180)])
                      for h in (22 + 20 / 60, 46 + 40 / 60)))
    reg = sleep.regularity(sleep.nights(db), min_nights=2)
    assert reg.midpoint_sd_min.iloc[-1] == pytest.approx(10, abs=0.01)


def test_windows():
    dates = ["2026-01-01", "2026-01-04", "2026-01-07", "2026-01-08"]
    wake = pd.to_datetime(dates, utc=True) + pd.to_timedelta([1, 2, 3, 10], unit="m")
    bed = wake - timedelta(hours=8)
    df = pd.DataFrame(dict(
        sleep_date=dates, tst_min=480, bedtime_utc=bed, waketime_utc=wake, bedtime_local=bed,
        midpoint_utc=bed + timedelta(hours=4), utc_offset_changed=False, wake_local_clock_min=[721, 722, 723, 730],
    ))
    reg = sleep.regularity(df, min_nights=3)
    assert reg.n_nights.tolist() == [1, 2, 3, 3]
    assert pd.isna(reg.midpoint_sd_min[1])
    assert reg.midpoint_sd_min[2] == pytest.approx(0.8165, abs=0.0001)
    delta = sleep.personal_deltas(df, ["wake_local_clock_min"], lookback=7, min_nights=3)
    assert delta.wake_local_clock_min_delta[3] == 8


def test_sri(paths, db):
    load(paths, db, session(0, True), session(24, True))
    assert pd.isna(sleep.sleep_regularity_index(db, "2026-12-13", 2))
    start = datetime(2026, 12, 12, tzinfo=UTC)
    times = [
        (start + timedelta(minutes=i)).isoformat().replace("+00:00", "Z")
        for i in range(2881)
    ]

    def wear(a, b):
        db.executemany(
            "INSERT INTO samples VALUES ('heart-rate',?,'beatsPerMinute',?,NULL,70,'bpm',NULL,'f')",
            [(t, t) for t in times[a:b]],
        )

    wear(60, 720)
    wear(1500, 2160)
    assert sleep.sleep_regularity_index(db, "2026-12-13", 2) == 100
    assert sleep.nights(db).api_nap_flagged.tolist() == [1, 1]
    wear(720, 1440)
    wear(2160, 2880)
    rng = random.Random(42)
    db.executemany(
        "INSERT INTO sleep_stages VALUES ('random',?,'LIGHT',?,?,NULL,NULL)",
        [(i, t, times[i + 1]) for i, t in enumerate(times[:-1]) if rng.random() < 0.5],
    )
    assert abs(sleep.sleep_regularity_index(db, "2026-12-13", 2)) < 10


@pytest.mark.parametrize(
    "hours,expected",
    [(3, 0), (4, 0), (5.5, 50), (7, 100), (9, 100), (10, 80), (11, 60), (12, 60)],
)
@pytest.mark.parametrize(
    "eff,waso,long,deep,rem,sd,other",
    [
        (74, 51, 4, 5, 8, 120, 0),
        (85, 20, 1, 13, 18, 30, 100),
        (90, 0, 0, 20, 25, 0, 100),
    ],
)
def test_scores(hours, expected, eff, waso, long, deep, rem, sd, other):
    df = pd.DataFrame(
        [
            {
                "sleep_date": "2026-01-01",
                "flags": [],
                "tst_min": hours * 60,
                "efficiency_pct": eff,
                "waso_min": waso,
                "long_awakenings": long,
                "deep_pct": deep,
                "rem_pct": rem,
                "stages_ok": True,
            }
        ]
    )
    reg = pd.DataFrame({"sleep_date": df.sleep_date, "midpoint_sd_min": [sd]})
    r = score_nights(df, reg).iloc[0]
    assert r.duration_score == expected
    assert r.continuity_score == r.architecture_score == r.regularity_score == other
    assert r.score == pytest.approx(
        sum(r[k + "_score"] * r[k + "_weight"] for k in WEIGHTS) / 100
    )
    df["stages_ok"] = False
    reg["midpoint_sd_min"] = float("nan")
    df["waso_min"] = float("nan")
    r = score_nights(df, reg).iloc[0]
    assert r.duration_weight == pytest.approx(3500 / 60)
    assert r.missing_components == ["architecture", "regularity"]
    assert r.score == pytest.approx((expected * 35 + other * 25) / 60)
    df["tst_min"] = float("nan")
    assert pd.isna(score_nights(df, reg).score[0])


def test_wear_distinct_minutes(paths, db):
    load(paths, db, session(22))
    db.executemany(
        "INSERT INTO samples VALUES ('heart-rate',?,'beatsPerMinute',?,NULL,70,'bpm',NULL,'f')",
        [(i, f"2026-12-12T22:{i//2:02d}:{30*(i%2):02d}Z") for i in range(96)],
    )
    night = sleep.nights(db).iloc[0]
    assert night.wear_coverage_pct == 80
    assert "low_wear" not in night["flags"]


def test_nap_boundaries_and_main_sleep(paths, db):
    morning = session(10)
    del morning["sleep"]["metadata"]["mainSleep"]
    main = session(13, True)
    main["sleep"]["metadata"]["mainSleep"] = True
    load(paths, db, session(9, True), morning, main, session(18, True))
    df = sleep.nights(db)
    assert df.sleep_date.tolist() == ["2026-12-12", "2026-12-13"]
    assert df.n_sessions.tolist() == [2, 1]
    assert df.n_naps.tolist() == [1, 0]
    assert df.api_nap_flagged.tolist() == [2, 1]


def split_record(hour, minutes, stages):
    record = session(hour)
    data = record["sleep"]
    start = datetime.fromisoformat(data["interval"]["startTime"])
    data["interval"]["endTime"] = (start + timedelta(minutes=minutes)).isoformat()
    data["summary"] = {"minutesAsleep": str(minutes), "minutesAwake": "0"}
    data["shortAwakenings"] = []
    data["stages"] = []
    for kind, length in stages:
        end = start + timedelta(minutes=length)
        data["stages"].append(dict(
            data["interval"], type=kind, startTime=start.isoformat(), endTime=end.isoformat()
        ))
        start = end
    return record


def test_early_main_sleep_midpoint(paths, db):
    import cmath

    early = split_record(19 + 32 / 60, 37, [])
    early["sleep"]["metadata"]["mainSleep"] = True
    load(paths, db, early, split_record(23, 480, [("LIGHT", 480)]),
         split_record(47, 480, [("LIGHT", 480)]))
    df = sleep.nights(db)
    midnight = datetime(2026, 12, 13, tzinfo=UTC)
    scale = 2 * cmath.pi / 1440
    minutes = [*range(-268, -231), *range(-60, 420)]
    mean = cmath.phase(sum(cmath.exp(1j * scale * (m + .5)) for m in minutes)) / scale
    assert df.midpoint_utc[0] == midnight + timedelta(minutes=mean)
    reg = sleep.regularity(df, min_nights=2)
    assert 0 < reg.midpoint_sd_min[1] < 20
    assert reg.onset_sd_min[1] > 100
    assert reg.wake_sd_min[1] == 0


@pytest.mark.parametrize("extra,ok", [(60, True), (61, False)])
@pytest.mark.parametrize("failed", [True, False])
def test_staged_fraction(paths, db, extra, ok, failed):
    early = split_record(20, extra, [("LIGHT", extra)] if failed else [])
    if failed:
        early["sleep"]["metadata"]["stagesStatus"] = "FAILED"
    main = split_record(23, 240, [("DEEP", 48), ("REM", 60), ("LIGHT", 132)])
    load(paths, db, early, main)
    df = sleep.nights(db)
    r = df.iloc[0]
    assert r.staged_fraction == pytest.approx(240 / (240 + extra))
    assert r.stages_ok == ok
    assert (r.deep_pct, r.rem_pct, r.light_pct) == (20, 25, 55)
    scores = score_nights(df, sleep.regularity(df))
    assert scores.architecture_score.notna()[0] == ok


def test_split_night_without_rem_in_first_session(paths, db):
    first = split_record(22, 120, [("DEEP", 60), ("LIGHT", 60)])
    second = split_record(25, 180, [("LIGHT", 120), ("REM", 60)])
    load(paths, db, first, second)
    night = sleep.nights(db).iloc[0]
    percentages = (night.deep_pct, night.rem_pct, night.light_pct)
    assert percentages == (20, 20, 60)
    assert sum(percentages) == 100


def test_regularity_excludes_short_night(paths, db):
    records = [
        split_record(22 + day * 24, 180, [("LIGHT", 180)])
        for day in (0, 1, 3, 4)
    ]
    records.append(split_record(3 * 24 + 7, 120, [("LIGHT", 120)]))
    load(paths, db, *records)
    df = sleep.nights(db)
    assert ["short_night" in flags for flags in df["flags"]] == [
        False, False, True, False, False
    ]
    reg = sleep.regularity(df)
    assert reg.n_nights.tolist() == [1, 2, 2, 3, 4]
    assert reg.n_excluded_short.tolist() == [0, 0, 1, 1, 1]
    for key in ("midpoint_sd_min", "onset_sd_min", "wake_sd_min"):
        assert pd.isna(reg[key].iloc[-2])
        assert reg[key].iloc[-1] < 0.01
