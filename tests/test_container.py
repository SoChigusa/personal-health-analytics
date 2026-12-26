from argparse import Namespace
from datetime import datetime, time, timedelta
from unittest.mock import Mock
import json
from pathlib import Path
import shutil
import signal
import subprocess
from zoneinfo import ZoneInfo

import pytest

from pha import cli, config, daily, dashboard, mail, notify, schedule


@pytest.fixture
def paths(tmp_path, monkeypatch):
    monkeypatch.setenv("PHA_CONTAINER", "1")
    monkeypatch.setenv("PHA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PHA_OUTPUT_DIR", str(tmp_path / "output"))
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    monkeypatch.setenv("PHA_DAILY_TIME", "07:30")
    monkeypatch.setenv("PHA_WEEKLY", "never")
    return config.get_paths()


def test_timing(paths):
    zone = ZoneInfo("America/Los_Angeles")
    clock, weekly = schedule.loop_settings()
    assert weekly == "never"
    now = datetime(2026, 12, 31, 23, 59, tzinfo=zone)
    assert schedule.next_run(now, clock, None) == now
    state = paths.data_dir / "state/daily.json"
    state.parent.mkdir()
    state.write_text('{"last_run_utc":"2027-01-01T04:00:00+00:00"}')
    last = schedule.last_date(paths.data_dir, zone)
    assert last == now.date()
    tomorrow = datetime(2027, 1, 1, 7, 30, tzinfo=zone)
    assert schedule.next_run(now, clock, last) == tomorrow
    assert schedule.next_run(tomorrow.replace(hour=0), clock, last) == tomorrow
    spring = datetime(2026, 3, 8, 0, tzinfo=zone)
    assert schedule.next_run(spring, time(2, 30), None).hour == 3
    autumn = datetime(2026, 11, 1, 1, 10, fold=1, tzinfo=zone)
    assert schedule.next_run(autumn, time(1, 30), None) == autumn


def test_loop_and_sigterm(paths, monkeypatch):
    monkeypatch.setenv("PHA_DAILY_TIME", "00:00")
    jobs = []
    handlers = {}
    monkeypatch.setattr(signal, "signal", lambda sig, fn: handlers.update({sig: fn}))
    monkeypatch.setattr(daily, "execute", lambda job: (0, jobs.append(job) or ["成功"]))

    def stop(seconds):
        assert 0 < seconds <= 25 * 3600
        handlers[signal.SIGTERM](signal.SIGTERM, None)

    monkeypatch.setattr(schedule, "sleep", stop)
    with pytest.raises(SystemExit) as exc:
        cli.main(["schedule", "run"])
    assert exc.value.code == 0 and len(jobs) == 1 and jobs[0].weekly == "never"


def test_container_notifications_and_mail(paths, monkeypatch):
    assert notify.send("test", "test") == "disabled"
    _, lines = daily.execute(Namespace(no_sync=True, no_notify=False, weekly="never", dry_run=False))
    assert "通知 無効（コンテナ）" in lines
    monkeypatch.setattr(mail, "local_url", lambda: pytest.fail("unexpected hostname lookup"))
    cfg = dict(mail.DEFAULT, mobile=True, daily=False)
    _, plain, html = mail.content({"date": "2026-01-01"}, None, cfg, "test", paths)
    assert "前日の記録" not in plain + html
    cfg["mobile_url"] = "http://nas.local:8501"
    assert mail.record_link(paths, cfg, datetime.now().date()).startswith("http://nas.local:8501?")


def test_settings(paths, monkeypatch):
    testing = pytest.importorskip("streamlit.testing.v1")
    paths.ensure_dirs()
    (paths.secrets_dir / "client_secret.json").write_text(json.dumps({"installed": {
        "client_id": "id", "client_secret": "test", "auth_uri": "https://example.org/auth",
        "token_uri": "https://oauth2.googleapis.com/token"}}))
    (paths.data_dir / "state").mkdir()
    (paths.data_dir / "state/daily.json").write_text(json.dumps({
        "last_run_utc": "2026-01-01T00:00:00Z", "stages": {"sync": "success"}}))
    monkeypatch.setattr(schedule, "execute", lambda args: pytest.fail("OS scheduler"))
    app = testing.AppTest.from_file(str(dashboard.APP), default_timeout=20).run()
    next(b for b in app.button if b.label == "サインイン").click().run()
    assert not app.exception and not app.error
    assert any("転送先 URL" in field.label for field in app.text_input)
    assert not {"ブラウザでの許可を待ち受ける", "登録・更新", "解除", "常時起動を登録"} & {b.label for b in app.button}
    output = "".join(t.value for t in app.text)
    assert all(s in output for s in ("scheduler", "07:30", "次回の実行予定", "差分同期 成功"))
    assert any("スマホ用の URL" in w.value for w in app.warning)


@pytest.mark.parametrize("show", ["0", "1"])
def test_startup_url(paths, monkeypatch, capsys, show):
    monkeypatch.setenv("PHA_SHOW_ACCESS_URL", show)
    monkeypatch.setattr(dashboard, "find_spec", lambda name: True)
    def launch(*args):
        raise SystemExit
    monkeypatch.setattr(dashboard.os, "execve", launch)
    with pytest.raises(SystemExit):
        cli.main(["dashboard", "--lan"])
    output = capsys.readouterr().out
    key = json.loads((paths.secrets_dir / "dashboard.json").read_text())["key"]
    assert output.count(key) == int(show)


def test_deployment_files():
    root = Path(__file__).resolve().parents[1]
    dockerfile = (root / "Dockerfile").read_text()
    assert all(s in dockerfile for s in ("python:3.12-slim", "USER pha", "HEALTHCHECK", "/_stcore/health"))
    if not shutil.which("docker") or subprocess.run(["docker", "compose", "version"]).returncode:
        pytest.skip("Docker Compose unavailable")
    services = json.loads(subprocess.check_output(
        ["docker", "compose", "config", "--format", "json"], cwd=root))["services"]
    assert set(services) == {"dashboard", "scheduler"}
    for service in services.values():
        assert service["restart"] == "unless-stopped" and service["mem_limit"]
        assert {v["target"] for v in service["volumes"]} == {"/data", "/output"}
        assert "TZ" in service["environment"]
    assert services["scheduler"]["healthcheck"]["disable"]
    for service in services.values():
        assert service["image"] == "ghcr.io/sochigusa/personal-health-analytics:latest"
        assert service["pull_policy"] == "always" and service["user"] == "1026:100"
        assert "build" not in service
    workflow = (root / ".github/workflows/image.yml").read_text()
    assert "linux/arm64" in workflow and "PHA_REVISION" in workflow


def test_loop_retries_until_sleep_arrives(paths, monkeypatch):
    zone = ZoneInfo("America/Los_Angeles")
    clock = [datetime(2026, 12, 22, 7, 30, tzinfo=zone)]
    monkeypatch.setattr(schedule, "datetime", Mock(now=lambda z: clock[0], combine=datetime.combine,
                                                   fromisoformat=datetime.fromisoformat))
    monkeypatch.setenv("PHA_RETRY_MINUTES", "30")
    runs, waits = [], []
    state = paths.data_dir / "state/daily.json"
    state.parent.mkdir(parents=True)

    def execute(job):
        assert job.wait_for_today
        runs.append(clock[0])
        arrived = len(runs) >= 3
        state.write_text(json.dumps(dict(last_run_utc=clock[0].isoformat(),
                                         waiting_date=None if arrived else "2026-12-22")))
        return 0, []

    def sleep(seconds):
        waits.append(seconds)
        if len(runs) >= 3:
            raise SystemExit(0)
        clock[0] += timedelta(seconds=seconds)

    monkeypatch.setattr(daily, "execute", execute)
    monkeypatch.setattr(schedule, "sleep", sleep)
    with pytest.raises(SystemExit):
        cli.main(["schedule", "run"])
    assert [t.strftime("%H:%M") for t in runs] == ["07:30", "08:00", "08:30"]
    assert waits[-1] > 20 * 3600  # Once mailed, the next run is tomorrow at PHA_DAILY_TIME.
    monkeypatch.setenv("PHA_RETRY_MINUTES", "1")
    with pytest.raises(ValueError):
        schedule.retry_interval()


def test_loop_resumes_waiting_after_restart(paths, monkeypatch):
    zone = ZoneInfo("America/Los_Angeles")
    clock = [datetime(2026, 12, 26, 9, 20, tzinfo=zone)]
    monkeypatch.setattr(schedule, "datetime", Mock(now=lambda z: clock[0], combine=datetime.combine,
                                                   fromisoformat=datetime.fromisoformat))
    state = paths.data_dir / "state/daily.json"
    state.parent.mkdir(parents=True)
    state.write_text(json.dumps(dict(last_run_utc=datetime(2026, 12, 26, 9, 10, tzinfo=zone).isoformat(),
                                     waiting_date="2026-12-26")))
    runs = []
    monkeypatch.setattr(daily, "execute", lambda job: (0, runs.append(clock[0]) or []))

    def sleep(seconds):
        if runs:
            raise SystemExit(0)
        clock[0] += timedelta(seconds=seconds)

    monkeypatch.setattr(schedule, "sleep", sleep)
    with pytest.raises(SystemExit):
        cli.main(["schedule", "run"])
    assert [t.strftime("%H:%M") for t in runs] == ["09:40"]
