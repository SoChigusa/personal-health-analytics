import argparse
import json
import os
from pathlib import Path
import plistlib
import subprocess
from unittest.mock import Mock

import pytest

from pha import schedule as s


def invoke(*args):
    p = argparse.ArgumentParser()
    s.register(p.add_subparsers(required=True))
    ns = p.parse_args(["schedule", *args])
    return ns.handler(ns)


def response(out=b"", code=0, error=b""):
    return subprocess.CompletedProcess([], code, out, error)


@pytest.fixture(autouse=True)
def run(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(s.config, "ROOT", tmp_path)
    monkeypatch.setattr(s.sys, "platform", "linux")
    monkeypatch.setattr(s.sys, "executable", str(tmp_path / "python"))
    monkeypatch.setattr(os, "getuid", lambda: 123, raising=False)
    monkeypatch.setenv("PHA_DATA_DIR", "my data")
    monkeypatch.setenv("PHA_OUTPUT_DIR", "reports")
    mock = Mock(return_value=response())
    monkeypatch.setattr(subprocess, "run", mock)
    return mock


@pytest.mark.parametrize("value", ["7:30", "24:00", "12:60", "-1:05", "00:00\n"])
def test_invalid(value, run):
    with pytest.raises(SystemExit):
        invoke("install", "--time", value)
    run.assert_not_called()


@pytest.mark.parametrize("platform", ["darwin", "linux", "win32"])
def test_preview(platform, tmp_path, monkeypatch, run, capsys):
    monkeypatch.setattr(s.sys, "platform", platform)
    assert invoke("install", "--dry-run") == 0
    assert "daily" in capsys.readouterr().out
    assert not list(tmp_path.iterdir())
    run.assert_not_called()


def test_mac(tmp_path, monkeypatch, run):
    monkeypatch.setattr(s.sys, "platform", "darwin")
    exe = tmp_path / "pha"
    exe.touch(mode=0o755)
    path = tmp_path / "Library/LaunchAgents/io.github.pha.daily.plist"
    assert invoke("install", "--time", "23:59", "--weekly", "always") == 0
    job = plistlib.loads(path.read_bytes())
    assert job["ProgramArguments"] == [str(exe), "daily", "--weekly", "always"]
    assert job["StartCalendarInterval"] == {"Hour": 23, "Minute": 59}
    assert job["WorkingDirectory"] == str(tmp_path)
    assert job["EnvironmentVariables"] == {
        "PATH": "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin",
        "PHA_DATA_DIR": str(tmp_path / "my data"),
        "PHA_OUTPUT_DIR": str(tmp_path / "reports"),
    }
    for key, suffix in [("Out", "out"), ("Error", "err")]:
        assert job[f"Standard{key}Path"] == str(tmp_path / f"my data/logs/launchd.{suffix}")
    run.side_effect = [response(), response(code=1), response(), response()]
    assert invoke("install") == invoke("uninstall") == 0
    assert not path.exists()
    assert [c.args[0] for c in run.call_args_list] == [
        ["launchctl", op, domain, str(path)] for op, domain in [
            ("bootstrap", "gui/123"), ("bootout", "gui/123"), ("bootstrap", "gui/123"),
            ("load", "-w"), ("bootout", "gui/123")]]
    assert all(c.kwargs["shell"] is False for c in run.call_args_list)


def test_cron(run, capsys):
    original = b"# keep\n\n0 0,6,12,18 * * * /bin/pha sync >> log\n@hourly unrelated\n"
    run.return_value = response(original)
    assert invoke("install") == 0
    first = run.call_args.kwargs["input"]
    assert first.startswith(original + b"30 7 * * * ")
    assert b"my data" in first and b"-m pha daily --weekly auto # pha-daily" in first
    run.return_value = response(first)
    assert invoke("install", "--time", "00:00") == 0
    second = run.call_args.kwargs["input"]
    assert second.startswith(original + b"0 0 * * * ")
    assert second.count(b"# pha-daily") == 1
    run.return_value = response(second)
    assert invoke("status") == 0
    out = capsys.readouterr().out
    assert s.WARNING in out and "00:00" in out and "DISPLAY" in out
    assert invoke("uninstall") == 0
    assert run.call_args.args[0] == ["crontab", "-"]
    assert run.call_args.kwargs["input"] == original


def test_cron_failure(run, monkeypatch):
    run.return_value = response(code=1, error=b"permission denied")
    assert invoke("install") == 1
    assert run.call_count == 1
    run.return_value = response(code=1, error=b"no crontab for user")
    monkeypatch.setenv("PHA_DATA_DIR", "bad\n@daily command")
    assert invoke("install") == 1
    assert run.call_count == 2


def test_windows(run, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(s.sys, "platform", "win32")
    (tmp_path / "pha.exe").touch(mode=0o755)
    assert invoke("install", "--weekly", "never") == 0
    cmd = run.call_args.args[0]
    assert cmd[:9] == ["schtasks", "/Create", "/TN", "PersonalHealthDaily",
                       "/SC", "DAILY", "/ST", "07:30", "/TR"]
    assert "pha.exe daily --weekly never" in cmd[9]
    assert "my data" in cmd[9] and cmd[10] == "/F"
    run.return_value = response(b'<Task xmlns="urn:test"><CalendarTrigger>'
                                b'<StartBoundary>2026-01-01T13:45:00</StartBoundary>'
                                b'</CalendarTrigger></Task>')
    state = tmp_path / "my data/state/daily.json"
    state.parent.mkdir(parents=True)
    state.write_text(json.dumps(dict(last_run_utc="2026-01-02T15:00Z", stages={"sync": "success"})))
    from datetime import timezone

    import pha.resources
    monkeypatch.setattr(pha.resources, "local_zone", lambda: timezone.utc)
    assert invoke("status") == 0
    out = capsys.readouterr().out
    assert all(x in out for x in [s.WARNING, "13:45", "2026-01-02 15:00（現地）", "差分同期 成功"])
    assert run.call_args.args[0] == ["schtasks", "/Query", "/TN", "PersonalHealthSync"]
    assert invoke("uninstall") == 0
    assert run.call_args.args[0] == ["schtasks", "/Delete", "/TN", "PersonalHealthDaily", "/F"]


@pytest.mark.parametrize("action,code", [("status", 0), ("install", 1), ("uninstall", 1)])
def test_missing_crontab(run, capsys, action, code):
    run.side_effect = FileNotFoundError(2, "No such file or directory", "crontab")
    assert invoke(action) == code
    output = capsys.readouterr()
    assert (output.out + output.err).strip() == (
        "crontab が見つかりません。cron をインストールするか、"
        "systemd のタイマーなど別の方法で pha daily を定期実行してください"
    )


def test_dashboard_job(run, monkeypatch):
    monkeypatch.setattr(s.sys, "platform", "darwin")
    assert invoke("install", "--dashboard") == 0
    job = plistlib.loads((Path.home() / "Library/LaunchAgents/io.github.pha.dashboard.plist").read_bytes())
    assert job["KeepAlive"] and job["RunAtLoad"]
    assert job["ProgramArguments"][-4:] == ["dashboard", "--lan", "--port", "8501"]
