from unittest.mock import Mock

import pytest

from pha import notify


@pytest.fixture
def run(monkeypatch):
    monkeypatch.delenv("PHA_NOTIFY", raising=False)
    command = Mock(return_value=Mock(returncode=0))
    monkeypatch.setattr(notify.subprocess, "run", command)
    monkeypatch.setattr(notify.shutil, "which", lambda name: name)
    return command


@pytest.mark.parametrize("platform,tool", [
    ("darwin", "terminal-notifier"), ("linux", "notify-send"), ("win32", "powershell.exe")
])
def test_command(run, monkeypatch, tmp_path, platform, tool):
    monkeypatch.setattr(notify.sys, "platform", platform)
    path = tmp_path / "a b.html"
    assert notify.send("朝", "あ" * 300, open_path=path) == "sent"
    cmd, = run.call_args.args
    options = run.call_args.kwargs
    assert options["shell"] is False and options["timeout"] == 10
    assert cmd[0] == tool
    if platform == "darwin":
        assert cmd[-2:] == ["-open", path.as_uri()]
    if platform == "win32":
        assert options["env"]["PHA_MESSAGE"] == "あ" * 200
        assert "ToastNotification" in cmd[-1]
    else:
        assert "あ" * 200 in cmd


def test_fallback(run, monkeypatch):
    monkeypatch.setattr(notify.sys, "platform", "darwin")
    monkeypatch.setattr(notify.shutil, "which", lambda name: name if name == "osascript" else None)
    assert notify.send('a"b', r'c\d"') == "sent"
    assert run.call_args.args[0] == [
        "osascript", "-e", r'display notification "c\\d\"" with title "a\"b"'
    ]


def test_failure(run, monkeypatch):
    monkeypatch.setattr(notify.sys, "platform", "linux")
    monkeypatch.setenv("PHA_NOTIFY", "0")
    assert notify.send("", "") == "disabled"
    run.assert_not_called()
    monkeypatch.delenv("PHA_NOTIFY")
    run.return_value.returncode = 1
    assert notify.send("", "") == "failed"
    run.side_effect = notify.subprocess.TimeoutExpired("notify-send", 10)
    assert notify.send("", "") == "failed"
    assert run.call_count == 2


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
def test_unavailable(run, monkeypatch, platform):
    monkeypatch.setattr(notify.sys, "platform", platform)
    monkeypatch.setattr(notify.shutil, "which", lambda name: None)
    assert notify.send("", "") == "unavailable"
    run.assert_not_called()
