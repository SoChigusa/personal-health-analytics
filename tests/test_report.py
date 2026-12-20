import argparse
import json
import sqlite3
from contextlib import closing

import pytest

from pha import demo, features, report
from pha.schema import DB_FILENAME


@pytest.fixture(scope="module")
def db(tmp_path_factory):
    path = tmp_path_factory.mktemp("reports") / "demo.db"
    demo.make_demo_db(path, days=36)
    with closing(sqlite3.connect(path)) as conn:
        # Demo sessions contain stages but no minutesAsleep summary.
        conn.execute("""UPDATE sessions SET summary_json =
            json_object('minutesAsleep', 420 + rowid) WHERE data_type='sleep'""")
        yield conn


@pytest.mark.parametrize("kind", ["daily", "weekly"])
def test_reports(db, kind):
    summary = (report.daily_summary if kind == "daily" else report.weekly_summary)(db)
    json.dumps(summary, allow_nan=False)
    from pha import llm
    assert json.loads(llm.build_messages(summary, kind)[1]["content"]) == llm.to_readable(
        summary, kind, zone=report.resources.local_zone()
    )
    md = report.render_markdown(summary, kind)
    assert "普段" in md if kind == "daily" else "前7日" in md
    assert "差 " in md and md.endswith("医療的な評価ではありません")
    assert not any(word in md for word in ("診断", "病気", "治療", "感染"))
    html = report.render_html(md + "\n<script>")
    assert "<table>" in html and "<ul>" in html and "&lt;script&gt;" in html
    frame = features.build_features(db).loc[: summary["date"]]
    if kind == "daily":
        highlights = summary["highlights"]
        expected = sorted(
            [abs(m["z"]) for m in summary["recovery"]["metrics"].values() if m["z"]],
            reverse=True,
        )
        assert len(highlights) == 3
        assert [abs(m["z"]) for m in highlights] == expected[:3]
        assert (
            summary["sleep"]["metrics"]["tst_min"]["baseline"]
            == frame.tst_min.iloc[-15:-1].median()
        )
        assert (
            summary["activity"]["metrics"]["steps"]["baseline"]
            == frame.steps.iloc[-30:-2].median()
        )
        assert len(summary["sleep"]["components"]) == 4
        assert len(summary["recovery"]["components"]) == 5
    else:
        m = summary["metrics"]["tst_min"]
        assert m["median"] == frame.tst_min.iloc[-7:].median()
        assert m["previous_7"] == frame.tst_min.iloc[-14:-7].median()
        assert m["previous_28"] == frame.tst_min.iloc[-35:-7].median()
        assert summary["best_day"]["score"] == frame.recovery_score.iloc[-7:].max()


def test_missing(db):
    s = report.daily_summary(db, "2026-01-05")
    assert s["recovery"]["score"] is None
    assert s["activity"]["steps"] is None
    assert not s["highlights"]
    assert "欠測" in report.render_markdown(s)
    json.dumps(s, allow_nan=False)


def test_empty(tmp_path):
    path = tmp_path / "empty.db"
    demo.make_demo_db(path, 0)
    with closing(sqlite3.connect(path)) as conn:
        for fn in (report.daily_summary, report.weekly_summary):
            for day in (None, "2026-01-01"):
                assert "睡眠記録" in fn(conn, day)["error"]


def test_command(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PHA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PHA_OUTPUT_DIR", str(tmp_path))
    demo.make_demo_db(tmp_path / "db" / DB_FILENAME, 2)
    parser = argparse.ArgumentParser()
    report.register(parser.add_subparsers())
    args = parser.parse_args("report daily --format html".split())
    assert args.handler(args) == 0
    path = tmp_path / "reports" / "daily-2026-01-06.html"
    assert str(path) in capsys.readouterr().out
    assert "<html" in path.read_text()


def test_unmodified_demo(tmp_path):
    path = tmp_path / "raw-demo.db"
    demo.make_demo_db(path, 16)
    with closing(sqlite3.connect(path)) as conn:
        for kind, fn in (
            ("daily", report.daily_summary),
            ("weekly", report.weekly_summary),
        ):
            s = fn(conn)
            json.dumps(s, allow_nan=False)
            lead = report.render_markdown(s, kind).split("## 要約")[1].split("##")[0]
            assert lead.count("差 ") == 3
            assert "—" not in lead


def test_daily_display(db, monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    s = report.daily_summary(db)
    s["data_quality"].update(last_sync_utc="2026-12-19T17:35:45Z",
                             night_wear_hours=5.5, sleep_record_hours=6)
    s["anomalies"] = [dict(start_date="2026-12-14", end_date=end, message="変化")
                      for end in ("2026-12-14", "2026-12-15")]
    md = report.render_markdown(s)
    assert "- 2026-12-14　変化" in md
    assert "- 2026-12-14～2026-12-15　変化" in md
    assert "普段からの離れ具合（z）" in md
    assert "2026-12-20 02:35（現地）" in md
    assert "睡眠中 5時間30分（睡眠記録 6時間のうち）" in md


def test_report_units_and_notes(db):
    s = report.daily_summary(db)
    s["events"] = []
    assert "生活習慣の記録" not in report.render_markdown(s)
    s["events"] = [dict(date="2026-12-19", time=None, kind="caffeine", amount=200, unit="mg")]
    s["highlights"] = [dict(metric="hrv", z=-1.7, text="心拍変動は普段より低めです")]
    s["recovery"]["notes"] = ["心拍変動が普段より大きく低い"]
    s["sleep"]["metrics"]["sleep_score"]["value"] = 86.5
    s["sleep"]["metrics"][report.BED]["delta"] = -180
    s["anomalies"] = [dict(start_date="12/19", end_date="12/19", message="最大 0.745 ℃ 上昇")]
    md = report.render_markdown(s)
    html = report.render_html(md)
    assert "<h3>前日と当日の生活習慣の記録</h3>" in html
    for output in (md, html):
        assert "12/19 カフェイン 200mg" in output
        assert "心拍変動は普段より低め" not in output
        assert "心拍変動が普段より大きく低い" in output and "z -1.7" in output
        assert "最大 0.7℃" in output
        assert "87点" in output and "-3時間" in output


def test_device_exercise(db):
    from pha import llm

    day = report.daily_summary(db)["activity"]["date"]
    db.execute("SAVEPOINT exercise_test")
    try:
        for n, extra in enumerate(({}, {"displayName": "ハイキング"})):
            info = dict(extra, activeDuration="1500s", metricsSummary=dict(
                averageHeartRateBeatsPerMinute=111, activeZoneMinutes="23",
                caloriesKcal=140, distanceMillimeters="2350000"))
            db.execute("""INSERT INTO sessions VALUES
                ('exercise',?,?,?,'32400s','32400s','HIKING',?,?,'test')""",
                (f"private-key-{n}", day + f"T0{n}:00:00Z", day + f"T0{n}:30:00Z",
                 json.dumps(info), '{"device":"private-device"}'))
        daily = report.daily_summary(db)
        md = report.render_markdown(daily)
        assert "ハイキング　09:00〜09:30　25分" in md and "距離2.4km" in md
        assert "ハイキング 2回 50分" in report.render_markdown(report.weekly_summary(db), "weekly")
        payload = llm.build_messages(daily, "daily")[1]["content"]
        assert "private" not in payload
        assert json.loads(payload)["前日の運動"][0] == {
            "種類": "ハイキング", "開始時刻": "09:00", "時間": "25分",
            "平均心拍数": "111拍/分", "アクティブゾーン時間": "23分"}
        daily["activity"]["exercises"][0]["point_key"] = "private"
        with pytest.raises(ValueError):
            llm.build_messages(daily, "daily")
    finally:
        db.execute("ROLLBACK TO exercise_test")
        db.execute("RELEASE exercise_test")
