import argparse
from datetime import UTC, datetime
import json
from unittest.mock import Mock

import pytest

from pha import daily, demo
from pha.schema import DB_FILENAME


def run(*options):
    parser = argparse.ArgumentParser()
    daily.register(parser.add_subparsers())
    args = parser.parse_args(["daily", *options])
    return args.handler(args)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("PHA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PHA_OUTPUT_DIR", str(tmp_path / "output"))
    monkeypatch.delenv("PHA_NOTIFY", raising=False)
    monkeypatch.setattr(daily.resources, "local_zone", lambda: UTC)
    monkeypatch.setattr(daily, "datetime", Mock(now=lambda zone: datetime(2026, 1, 5, tzinfo=zone)))
    sync = Mock(return_value=0)
    send = Mock(return_value="sent")
    monkeypatch.setattr(daily.sync, "run_sync", sync)
    monkeypatch.setattr(daily.notify, "send", send)
    monkeypatch.setattr(daily.backfill, "run", Mock(return_value=({}, False)))
    return daily.get_paths(), sync, send


def test_dry(setup, tmp_path):
    paths, sync, send = setup
    assert run("--dry-run") == 0
    assert not list(tmp_path.iterdir())
    sync.assert_not_called()
    send.assert_not_called()


def test_monday_and_repeat(setup):
    paths, sync, send = setup
    demo.make_demo_db(paths.db_dir / DB_FILENAME, days=15)
    assert run() == 0
    sync.assert_called_once()
    send.assert_called_once()
    target = send.call_args.kwargs["open_path"]
    assert target.exists() and target.with_suffix(".md").exists()
    state = json.loads((paths.data_dir / "state/daily.json").read_text())
    assert state["stages"].pop("notify") == "sent"
    assert state["stages"].pop("mail") == "disabled"
    assert set(state["stages"].values()) == {"success"}
    assert state["last_notified_date"] == target.stem.removeprefix("daily-")
    assert list(target.parent.glob("weekly-*.html"))
    daily.datetime.now = lambda zone: datetime(2026, 1, 6, tzinfo=zone)
    assert run("--no-sync") == 0
    assert "週次レポート 省略" in (paths.data_dir / "logs/daily-20260106.log").read_text()
    send.assert_called_once()
    sync.assert_called_once()


@pytest.mark.parametrize("error,code", [(daily.auth.AuthError("再ログイン"), 2),
                                        (ConnectionError("secret"), 1)])
def test_error(setup, error, code):
    paths, sync, send = setup
    demo.make_demo_db(paths.db_dir / DB_FILENAME)
    sync.side_effect = error
    assert run("--weekly", "never") == code
    assert send.call_args.kwargs["open_path"].exists()
    assert (daily.LOGIN in send.call_args.args[1]) == (code == 2)
    assert "secret" not in (paths.data_dir / "logs/daily-20260105.log").read_text()
    if code == 2:
        assert run("--weekly", "never") == 2
        assert send.call_count == 2 and send.call_args.args[1] == daily.LOGIN


def test_message():
    event = dict(values={"hrv": {"z": -3}}, message="診断・病気・感染・治療")
    summary = dict(sleep=dict(score=77), recovery=dict(score=None), anomalies=[event])
    assert daily._message(summary, 1) == "睡眠 77点。普段より：心拍変動が低め。新しい提案 1件"


def test_sync_callback(tmp_path, monkeypatch):
    from pha.config import Paths

    paths = Paths(tmp_path / "data", tmp_path / "output")
    monkeypatch.setattr(daily.fetch, "DEFAULT_TYPES", ["sleep"])
    fetch = Mock(side_effect=daily.auth.AuthError("認可が無効です。再ログイン"))
    monkeypatch.setattr(daily.fetch, "fetch_range", fetch)
    assert daily._sync(paths, UTC) == "auth_error"
    fetch.assert_called_once()
    fetch.side_effect = daily.auth.AuthError("トークンの取得に失敗しました。")
    assert daily._sync(paths, UTC) == "failed"


@pytest.mark.parametrize("status,code,label", [
    ("failed", 1, "失敗"),
    ("unavailable", 0, "利用不可（通知の手段が見つかりません）"),
    ("disabled", 0, "無効（PHA_NOTIFY=0）"),
])
def test_retry_notification(setup, monkeypatch, capsys, status, code, label):
    paths, sync, send = setup
    demo.make_demo_db(paths.db_dir / DB_FILENAME)
    send.return_value = status
    if status == "disabled":
        monkeypatch.setenv("PHA_NOTIFY", "0")
    assert run("--weekly", "never") == code
    assert f"通知 {label}" in capsys.readouterr().out.splitlines()
    state = json.loads((paths.data_dir / "state/daily.json").read_text())
    assert state["last_notified_date"] is None
    assert state["stages"]["notify"] == status
    if status == "disabled":
        send.assert_not_called()
        monkeypatch.delenv("PHA_NOTIFY")
    send.reset_mock()
    send.return_value = "sent"
    assert run("--weekly", "never") == 0
    assert run("--no-notify", "--weekly", "never") == 0
    send.assert_called_once()


def test_mail_once(setup, monkeypatch):
    paths, _, notify = setup
    demo.make_demo_db(paths.db_dir / DB_FILENAME, days=15)
    send = Mock(side_effect=[daily.mail.MailError("private"), None])
    monkeypatch.setattr(daily.mail, "send", send)
    assert run() == 0
    monkeypatch.setattr(daily.mail, "settings", lambda p: dict(daily.mail.DEFAULT, enabled=True))
    assert run("--dry-run") == 0
    send.assert_not_called()
    assert run() == 1
    assert "private" not in (paths.data_dir / "logs/daily-20260105.log").read_text()
    assert run() == 0
    assert "週次レポート" in send.call_args.args[1][1]
    assert run() == 0
    assert send.call_count == 2
    notify.assert_called_once()
    assert json.loads((paths.data_dir / "state/daily.json").read_text())["stages"]["mail"] == "skipped"


def test_sync_reports_unwritable_storage(tmp_path, monkeypatch):
    import os
    from pha import daily
    from pha.config import Paths, storage_writable

    paths = Paths(tmp_path / "data", tmp_path / "output")
    paths.ensure_dirs()
    assert storage_writable(paths)
    if os.name == "posix" and os.geteuid() != 0:
        paths.db_dir.chmod(0o500)
        try:
            assert not storage_writable(paths)
        finally:
            paths.db_dir.chmod(0o700)
    monkeypatch.setattr(daily, "storage_writable", lambda p: False)
    assert daily._sync(paths, None) == "readonly"
    assert "compose.yaml" in daily.STATUS["readonly"]


def test_wait_for_today(setup, monkeypatch):
    paths, _, _ = setup
    demo.make_demo_db(paths.db_dir / DB_FILENAME, days=15)
    send = Mock()
    monkeypatch.setattr(daily.mail, "send", send)
    monkeypatch.setattr(daily.mail, "settings", lambda p: dict(daily.mail.DEFAULT, enabled=True))
    with daily.closing(daily.ingest.connect(paths)) as conn:
        latest = daily.report.daily_summary(conn)["date"]
    later = datetime.fromisoformat(latest).replace(tzinfo=UTC) + daily.timedelta(days=1)
    monkeypatch.setattr(daily, "datetime", Mock(now=lambda zone: later))
    assert run("--wait-for-today", "--no-notify") == 0
    send.assert_not_called()
    state = json.loads((paths.data_dir / "state/daily.json").read_text())
    assert state["stages"]["mail"] == "waiting" and state["waiting_date"] == later.date().isoformat()
    assert run("--no-notify") == 0  # A manual run sends the latest report anyway.
    send.assert_called_once()
    assert json.loads((paths.data_dir / "state/daily.json").read_text())["waiting_date"] == later.date().isoformat()


def test_manual_run_keeps_waiting(setup, monkeypatch):
    paths, _, _ = setup
    demo.make_demo_db(paths.db_dir / DB_FILENAME, days=15)
    monkeypatch.setattr(daily.mail, "send", Mock())
    monkeypatch.setattr(daily.mail, "settings", lambda p: dict(daily.mail.DEFAULT, enabled=True))
    with daily.closing(daily.ingest.connect(paths)) as conn:
        latest = daily.report.daily_summary(conn)["date"]
    later = datetime.fromisoformat(latest).replace(tzinfo=UTC) + daily.timedelta(days=1)
    monkeypatch.setattr(daily, "datetime", Mock(now=lambda zone: later))
    assert run("--wait-for-today", "--no-notify") == 0
    assert run("--no-notify") == 0  # Sends the older report but keeps waiting for today's.
    state = json.loads((paths.data_dir / "state/daily.json").read_text())
    assert state["waiting_date"] == later.date().isoformat() and state["last_mailed_date"] == latest


def test_wait_after_yesterday_was_mailed(setup, monkeypatch):
    paths, _, _ = setup
    demo.make_demo_db(paths.db_dir / DB_FILENAME, days=15)
    send = Mock()
    monkeypatch.setattr(daily.mail, "send", send)
    monkeypatch.setattr(daily.mail, "settings", lambda p: dict(daily.mail.DEFAULT, enabled=True))
    with daily.closing(daily.ingest.connect(paths)) as conn:
        latest = daily.report.daily_summary(conn)["date"]
    day = datetime.fromisoformat(latest).replace(tzinfo=UTC)
    monkeypatch.setattr(daily, "datetime", Mock(now=lambda zone: day))
    monkeypatch.setattr(daily, "_awake", lambda paths, now: True)
    assert run("--wait-for-today", "--no-notify") == 0  # The usual morning: today's report is mailed.
    send.assert_called_once()
    monkeypatch.setattr(daily, "datetime", Mock(now=lambda zone: day + daily.timedelta(days=1)))
    assert run("--wait-for-today", "--no-notify") == 0  # Next morning, before the phone syncs.
    state = json.loads((paths.data_dir / "state/daily.json").read_text())
    assert state["stages"]["mail"] == "waiting"
    assert state["waiting_date"] == (day + daily.timedelta(days=1)).date().isoformat()
    send.assert_called_once()


def test_wait_until_awake(setup, monkeypatch):
    paths, _, _ = setup
    demo.make_demo_db(paths.db_dir / DB_FILENAME, days=15)
    send = Mock()
    monkeypatch.setattr(daily.mail, "send", send)
    monkeypatch.setattr(daily.mail, "settings", lambda p: dict(daily.mail.DEFAULT, enabled=True))
    with daily.closing(daily.ingest.connect(paths)) as conn:
        latest = daily.report.daily_summary(conn)["date"]
        end = conn.execute("SELECT max(end_utc) FROM sessions WHERE data_type='sleep'").fetchone()[0]
        conn.execute("DELETE FROM intervals WHERE data_type='steps' AND start_utc >= ?", (end,))
        conn.commit()
    later = datetime.fromisoformat(latest).replace(tzinfo=UTC) + daily.timedelta(hours=23)
    monkeypatch.setattr(daily, "datetime", Mock(now=lambda zone: later))
    assert run("--wait-for-today", "--no-notify") == 0  # Few steps since the end: maybe back in bed.
    state = json.loads((paths.data_dir / "state/daily.json").read_text())
    assert state["stages"]["mail"] == "waking" and state["waiting_date"] == latest
    send.assert_not_called()
    with daily.closing(daily.ingest.connect(paths)) as conn:
        conn.execute("""INSERT INTO intervals (data_type, point_key, field, start_utc, end_utc, value, fetch_no)
                        VALUES ('steps', 'walk', 'count', ?, ?, 500, 'test')""", (end, end))
        conn.commit()
    assert run("--wait-for-today", "--no-notify") == 0
    send.assert_called_once()


def test_history_stage(setup, monkeypatch):
    paths, sync, send = setup
    demo.make_demo_db(paths.db_dir / DB_FILENAME, days=15)
    stuck = {"heart-rate": {"done": False, "error": "HTTP 503", "points": 0}}
    monkeypatch.setattr(daily.backfill, "run", Mock(return_value=(stuck, True)))
    assert run("--no-notify") == 0  # A paused import never fails the morning run.
    state = json.loads((paths.data_dir / "state/daily.json").read_text())
    assert state["stages"]["history"] == "paused"
    finished = Mock()
    monkeypatch.setattr(daily.backfill, "run", finished)
    monkeypatch.setattr(daily.backfill, "load", lambda p: {
        name: {"done": True, "points": 0} for name in daily.fetch.DEFAULT_TYPES})
    assert run("--no-notify") == 0
    finished.assert_not_called()
    state = json.loads((paths.data_dir / "state/daily.json").read_text())
    assert state["stages"]["history"] == "done"


def test_stale_sync_notice(setup, monkeypatch):
    paths, _, _ = setup
    demo.make_demo_db(paths.db_dir / DB_FILENAME, days=15)
    monkeypatch.setattr(daily.mail, "settings", lambda p: dict(daily.mail.DEFAULT, enabled=True))
    monkeypatch.setattr(daily.mail, "send", Mock())
    alert = Mock(return_value="success")
    monkeypatch.setattr(daily.mail, "stale_alert", alert)
    last = datetime(2026, 1, 2, 6, tzinfo=UTC)  # About three days before the run.
    monkeypatch.setattr(daily, "last_data", lambda p: last)
    assert run("--wait-for-today", "--no-notify") == 0
    alert.assert_called_once()
    assert alert.call_args.args[2] == last
    state = json.loads((paths.data_dir / "state/daily.json").read_text())
    assert state["last_stale_alert_date"] == "2026-01-05"
    assert "同期切れの知らせを送信" in (paths.data_dir / "logs/daily-20260105.log").read_text()
    assert run("--wait-for-today", "--no-notify") == 0
    alert.assert_called_once()  # At most once a day.
    monkeypatch.setattr(daily, "last_data", lambda p: datetime(2026, 1, 4, 12, tzinfo=UTC))
    assert daily.stale(paths, datetime(2026, 1, 5, tzinfo=UTC)) is None


@pytest.mark.parametrize("outcome", ["text", "error"])
def test_mail_with_advice(setup, monkeypatch, outcome):
    paths, _, _ = setup
    demo.make_demo_db(paths.db_dir / DB_FILENAME, days=15)
    monkeypatch.setattr(daily.mail, "settings", lambda p: dict(daily.mail.DEFAULT, enabled=True))
    deliver = Mock(return_value="success")
    monkeypatch.setattr(daily.mail, "deliver", deliver)
    create = Mock(return_value="今日は散歩を。") if outcome == "text" else Mock(side_effect=ValueError("x"))
    monkeypatch.setattr(daily.advice, "create", create)
    assert run("--no-notify") == 0  # A failed advice never stops the morning mail.
    deliver.assert_called_once()
    assert deliver.call_args.kwargs["advice"] == ("今日は散歩を。" if outcome == "text" else None)
    log = (paths.data_dir / "logs/daily-20260105.log").read_text()
    assert ("助言あり" if outcome == "text" else "助言の作成に失敗") in log


def test_correction_after_back_to_sleep(setup, monkeypatch):
    from pha import schedule

    paths, _, _ = setup
    demo.make_demo_db(paths.db_dir / DB_FILENAME, days=15)
    send = Mock()
    monkeypatch.setattr(daily.mail, "send", send)
    monkeypatch.setattr(daily.mail, "settings", lambda p: dict(daily.mail.DEFAULT, enabled=True))
    create = Mock(return_value="散歩を。")
    monkeypatch.setattr(daily.advice, "create", create)
    with daily.closing(daily.ingest.connect(paths)) as conn:
        latest = daily.report.daily_summary(conn)["date"]
    day = datetime.fromisoformat(latest).replace(tzinfo=UTC, hour=7)
    monkeypatch.setattr(daily, "datetime", Mock(now=lambda zone: day))
    monkeypatch.setattr(daily, "_awake", lambda paths, now: True)
    state_path = paths.data_dir / "state/daily.json"
    assert run("--wait-for-today", "--no-notify") == 0
    send.assert_called_once()
    state = json.loads(state_path.read_text())
    assert state["mailed_wake"] and state["watch_until"]
    assert schedule.waiting(paths.data_dir, day.date(), day + daily.timedelta(hours=1))
    assert not schedule.waiting(paths.data_dir, day.date(), day + daily.timedelta(hours=5))

    assert run("--wait-for-today", "--no-notify") == 0  # Nothing new: no second mail.
    send.assert_called_once()

    # Pretend the first mail covered the night only up to a trip out of bed.
    early = datetime.fromisoformat(state["mailed_wake"]) - daily.timedelta(hours=2)
    state_path.write_text(json.dumps(json.loads(state_path.read_text()) | {"mailed_wake": early.isoformat()}))
    monkeypatch.setattr(daily, "_awake", lambda paths, now: False)
    assert run("--wait-for-today", "--no-notify") == 0  # Back in bed: wait until up again.
    assert json.loads(state_path.read_text())["stages"]["mail"] == "waking"
    send.assert_called_once()
    monkeypatch.setattr(daily, "_awake", lambda paths, now: True)
    assert run("--wait-for-today", "--no-notify") == 0
    assert send.call_count == 2
    subject, plain, html = send.call_args.args[1]
    assert subject.startswith("【訂正】") and daily.mail.CORRECTION_NOTE in plain
    assert create.call_args.kwargs == {"refresh": True}
    state = json.loads(state_path.read_text())
    assert state["stages"]["mail"] == "corrected" and state["watch_until"] is None
    assert state["last_corrected_date"] == latest

    state_path.write_text(json.dumps(state | {"mailed_wake": early.isoformat()}))
    assert run("--wait-for-today", "--no-notify") == 0  # At most one correction a day.
    assert send.call_count == 2
