import json
from contextlib import closing
from datetime import date, timedelta

import pandas as pd
import pytest

from pha import demo, events, experiment, features, ingest, suggest
from pha.config import Paths

DAY = date(2026, 1, 31)


@pytest.fixture
def paths(tmp_path):
    return Paths(tmp_path, tmp_path / "output")


@pytest.fixture
def db(paths):
    with closing(ingest.connect(paths)) as conn:
        yield conn


def test_rules(db, monkeypatch):
    table = pd.DataFrame(index=pd.date_range(end=DAY, periods=28),
                         columns=features.COLUMNS, dtype=float)
    monkeypatch.setattr(suggest.correlate, "build_features", lambda *a, **kw: table)
    events.add_event(db, "travel", DAY)
    table["tst_min"] = 420
    table["onset_local_clock_min"] = 660
    table["recovery_score"] = 50
    table["last_exercise_end_clock_min"] = 1259
    assert not suggest.generate(db, DAY)
    table["tst_min"] = range(360, 388)
    table["rhr"] = range(50, 78)
    table["onset_local_clock_min"] = [540, 660] * 14
    table["last_exercise_end_clock_min"] = 1260
    table["recovery_score"] = 49
    rows = suggest.generate(db, DAY)
    evidence = {r["rule_id"]: json.loads(r["evidence_json"])["根拠"] for r in rows}
    assert "標準偏差 1時間4分" in evidence["bedtime_irregular"]
    assert {r["rule_id"] for r in rows} == {
        "sleep_short", "bedtime_irregular", "recovery_low_streak",
        "late_exercise", "candidate_followup"}
    assert not suggest.generate(db, DAY)
    for _, _, text in suggest.RULES:
        assert not any(w in text for w in ("薬", "病気", "受診", "治療", "診断"))


def test_feedback_rebuild(db, paths, monkeypatch):
    monkeypatch.setattr(suggest, "_today", lambda: DAY)
    row, = suggest.generate(db)
    assert row["rule_id"] == "log_more"
    id = row["id"]
    suggest.set_status(db, id, "accepted")
    assert not suggest.generate(db)
    suggest.set_status(db, id, "dismissed", "別の案")
    suggest.rate(db, id, -1)
    assert not suggest.generate(db, DAY + timedelta(days=14))
    assert suggest.generate(db, DAY + timedelta(days=15))
    trial = experiment.plan(db, "散歩", "歩く", "steps")
    experiment.start(db, trial)
    experiment.stop(db, trial)
    db.execute("UPDATE meta SET value='1' WHERE key='schema_version'")
    ingest.ingest_all(paths, db)
    saved, = suggest.list_suggestions(db, "dismissed")
    assert saved["rating"] == -1 and saved["user_note"] == "別の案"
    assert db.execute("SELECT status FROM experiments").fetchone()[0] == "finished"
    assert experiment.evaluate(db, trial)["status"] == "insufficient"


def test_compare(db, monkeypatch):
    trial = experiment.plan(db, "散歩", "歩く", "steps", start=DAY)
    events.add_event(db, "travel", DAY)
    table = pd.DataFrame(index=pd.date_range(DAY - timedelta(days=14), periods=29))
    table["steps"] = list(range(15)) + list(range(115, 129))
    table["low_wear"] = table.index == pd.Timestamp(DAY) - pd.Timedelta(days=4)
    table["short_night"] = table.index == pd.Timestamp(DAY) + pd.Timedelta(days=4)
    monkeypatch.setattr(features, "build_features", lambda *args: table.copy())
    r = experiment.evaluate(db, trial)
    assert r["ci_low"] > 0 and r["difference"] == 116
    assert r["p"] < .01 and r["excluded"] == 4
    assert r["baseline"]["n"] == r["experiment"]["n"] == 12
    assert r["events"][0]["kind"] == "travel"
    assert json.loads(db.execute("SELECT result_json FROM experiments").fetchone()[0]) == r
    table.loc[table.index[-10:], "steps"] = float("nan")
    assert experiment.evaluate(db, trial)["status"] == "insufficient"


def test_demo(paths):
    demo.make_demo_db(paths.db_dir / ingest.DB_FILENAME, days=12)
    with closing(ingest.connect(paths)) as conn:
        assert suggest.generate(conn, "2026-01-16")
        trial = experiment.plan(conn, "散歩", "歩く", "steps", days=6, lag=0, start="2026-01-11")
        assert experiment.evaluate(conn, trial)["status"] == "ok"


def test_hrv(db, monkeypatch):
    table = pd.DataFrame(index=pd.date_range(end=DAY, periods=7),
                         columns=features.COLUMNS, dtype=float)
    monkeypatch.setattr(suggest.correlate, "build_features", lambda *a, **kw: table)
    table["hrv"] = 30
    table["hrv_z"] = [0] * 4 + [-2] * 3
    assert "recovery_low_streak" in {r["rule_id"] for r in suggest.generate(db, DAY)}


def test_short_history(db, monkeypatch):
    trial = experiment.plan(db, "散歩", "歩く", "steps", start=DAY, lag=0)
    table = pd.DataFrame(dict(steps=range(17), low_wear=False, short_night=False),
                         index=pd.date_range("2026-01-28", periods=17))
    monkeypatch.setattr(features, "build_features", lambda *args: table)
    result = experiment.evaluate(db, trial)
    assert "データは 2026-01-28 からのため、直前の期間は 3 日分しかありません" in result["interpretation"]
    assert "5日以上" in result["interpretation"]


def test_candidate_wording():
    from types import SimpleNamespace

    c = SimpleNamespace(day=pd.Timestamp(DAY), table=pd.DataFrame(index=[pd.Timestamp(DAY)]))
    for x, y, lag in suggest.correlate.HYPOTHESES:
        c.pairs = pd.DataFrame([dict(x=x, y=y, lag=lag, status="candidate",
                                     description="関連", n=30, rho=.816, q=.02167)])
        reason = suggest._candidate(c)
        assert "順位相関 0.82、q値（補正後のp値） 0.022" in reason
        assert "14日続け、" + ("翌朝" if lag else "同じ朝") in reason
        assert "移動・体調などの影響が混ざっていないか" in reason
        if x == "tst_min":
            assert "就寝を早める" in reason
