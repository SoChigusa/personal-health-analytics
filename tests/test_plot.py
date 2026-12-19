import sqlite3
from contextlib import closing

from pha import demo, plot


def test_figures(tmp_path):
    with closing(sqlite3.connect(demo.make_demo_db(tmp_path / "db", 2))) as db:
        figs = {k: f for k, _, f in plot.figures(db)}
        hr = figs[plot.HR].data[0]
        assert hr.type == "scattergl"
        assert list(hr.y).count(None) == 2
        assert len(hr.x) == 2 * (1440 - 45 + 1)
        assert len(figs[plot.HRV].data) == 2
        assert len(figs["daily"].data) == 6
        assert len(figs["sleep"].data) == 4
        assert len(figs["sleep-2026-01-05"].data) == 1
        assert len(figs["steps-daily"].data[0].x) == 2
        assert sum(figs["steps-hourly"].data[0].y) == sum(figs["steps"].data[0].y)
        stages = plot.load_sleep_stages(db, start="2026-01-06", end="2026-01-06")
        assert len(stages) == 20
        assert str(stages.local_time.iloc[0]) == "2026-01-05 23:00:00"


def test_offsets(tmp_path):
    with closing(sqlite3.connect(demo.make_demo_db(tmp_path / "db", 0))) as db:
        for offset in ("32400s", "-18000s", "1.25s"):
            db.execute(
                """INSERT INTO samples VALUES ('heart-rate',?,'beatsPerMinute',
                       '2026-01-01T00:00:00Z',?,60,'bpm',NULL,'test')""",
                (offset, offset),
            )
        rows = plot.load_samples(db, plot.HR)
        assert rows.time_utc.dt.tz is not None
        assert rows.local_time.dt.tz is None
        assert set(rows.local_time.dt.strftime("%F %T.%f")) == {
            "2026-01-01 09:00:00.000000",
            "2025-12-31 19:00:00.000000",
            "2026-01-01 00:00:01.250000",
        }


def test_html(tmp_path):
    path = demo.make_demo_db(tmp_path / "db", 1)
    index = plot.render(path, tmp_path, cdn=True)
    assert index.read_text().count('src="https://cdn.plot.ly/') == 1
    assert len(list(index.parent.glob("*.html"))) == 9
    empty = plot.render(path, tmp_path, start="2027-01-01")
    assert "データなし" in empty.read_text()
