from datetime import date
import sqlite3
import urllib.error
import urllib.parse
import urllib.request

import pytest

from pha import config, demo, mail, record_page
from pha.dashboard.access import access_key
from pha.schema import DB_FILENAME


@pytest.fixture
def paths(tmp_path, monkeypatch):
    monkeypatch.setenv("PHA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PHA_OUTPUT_DIR", str(tmp_path / "output"))
    paths = config.get_paths()
    paths.ensure_dirs()
    demo.make_demo_db(paths.db_dir / DB_FILENAME, days=10)
    return paths


def test_changes_keep_previous_details():
    old = {"stress": dict(amount=2.0, time="10:00", note="朝"), "travel": dict(amount=None, time=None, note="出張")}
    form = urllib.parse.parse_qs("caffeine=95&caffeine_time=14:30:00&caffeine_mg=&alcohol=&stress=4&travel=1&note=",
                                 keep_blank_values=True)
    result = record_page.changes(old, form)
    assert result["caffeine"] == dict(amount=95.0, time="14:30", note=None)
    assert result["alcohol"] is None and result["note"] is None and result["illness"] is None
    assert result["stress"] == dict(amount=4.0, time="10:00", note="朝")
    assert result["travel"]["note"] == "出張"
    exact = record_page.changes({}, urllib.parse.parse_qs("caffeine=95&caffeine_mg=40"))
    assert exact["caffeine"]["amount"] == 40.0


def test_page_and_saving(paths):
    day = date(2026, 1, 8)
    record_page.prepare(paths, day)
    server = record_page.serve(0, paths, host="127.0.0.1")
    try:
        key = access_key(paths)
        url = f"http://127.0.0.1:{server.server_port}/record?date={day}&key={key}"
        html = urllib.request.urlopen(url).read().decode()
        assert "1/8（木）の記録" in html and "合計歩数" in html and "準備されていません" not in html
        body = urllib.parse.urlencode(dict(caffeine="190", alcohol="1", alcohol_time="22:10",
                                           late_meal="1", note="メモ")).encode()
        response = urllib.request.urlopen(urllib.request.Request(url, data=body))
        assert response.url.endswith("saved=1") and "保存しました" in response.read().decode()
        with sqlite3.connect(paths.db_dir / DB_FILENAME) as db:
            saved = sorted(db.execute("SELECT kind, time, amount, note FROM events WHERE date=?", (str(day),)))
        assert saved == [("alcohol", "22:10", 1.0, None), ("caffeine", None, 190.0, None),
                         ("late_meal", None, None, None), ("note", None, None, "メモ")]
        html = urllib.request.urlopen(url.replace(str(day), "2026-01-09")).read().decode()
        assert "準備されていません" in html
        bad = urllib.parse.urlencode(dict(alcohol_time="25:00", alcohol="1")).encode()
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(urllib.request.Request(url, data=bad))
        assert error.value.code == 400
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(url.replace(key, "wrong"))
        assert error.value.code == 403
    finally:
        server.shutdown()


def test_mail_link_uses_record_page(paths, monkeypatch):
    cfg = dict(mail.DEFAULT, mobile=True, mobile_url="http://100.64.0.1:8501")
    monkeypatch.delenv("PHA_RECORD_PORT", raising=False)
    assert "?view=record&date=2026-12-21" in mail.record_link(paths, cfg, date(2026, 12, 22))
    monkeypatch.setenv("PHA_RECORD_PORT", "8502")
    link = mail.record_link(paths, cfg, date(2026, 12, 22))
    assert link == f"http://100.64.0.1:8502/record?date=2026-12-21&key={access_key(paths)}"
    monkeypatch.setenv("PHA_RECORD_PORT", "80")
    with pytest.raises(ValueError):
        record_page.port()
