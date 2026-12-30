from argparse import Namespace
from unittest.mock import Mock

import pytest

from pha import auth, cli, dashboard, llm, schedule
from pha.config import get_paths


@pytest.fixture
def paths(tmp_path, monkeypatch):
    monkeypatch.setenv("PHA_DATA_DIR", str(tmp_path))
    return get_paths()


def test_login_status(paths):
    client, exists, saved = auth.login_status(paths)
    assert not exists and saved is None
    paths.secrets_dir.mkdir()
    client.touch()
    token = paths.secrets_dir / "token.json"
    token.write_text("{}")
    _, exists, saved = auth.login_status(paths)
    assert exists and saved.timestamp() == pytest.approx(token.stat().st_mtime, abs=0.001)
    auth.logout(paths)
    assert not token.exists()


def test_status(paths, monkeypatch, capsys):
    monkeypatch.setattr(schedule.sys, "platform", "linux")
    monkeypatch.setattr(schedule, "_read_cron", lambda: "30 7 * * * pha daily # pha-daily\n0 1 * * * pha sync")
    code, output, errors = schedule.execute(Namespace(action="status"))
    assert not code and not errors and "07:30" in output and schedule.WARNING in output
    assert not capsys.readouterr().out


def test_keychain_and_connection(paths, monkeypatch, capsys):
    args = ["llm", "setup", "--base-url", "https://example.org/v1", "--model", "test",
            "--api-key-keychain", "item", "--yes"]
    with pytest.raises(SystemExit):
        cli.main(args + ["--api-key-env", "ENV"])
    monkeypatch.setattr(llm.sys, "platform", "darwin")
    run = Mock(return_value=Namespace(stdout="synthetic-key\n"))
    monkeypatch.setattr(llm.subprocess, "run", run)
    session = Mock()
    session.get.return_value.status_code = 401
    from contextlib import nullcontext
    monkeypatch.setattr(llm.requests, "Session", lambda: nullcontext(session))
    assert cli.main(args) == 0
    config = llm._load(paths)
    assert llm.check_connection(config) == (True, 401)
    assert run.call_args.args[0] == ["security", "find-generic-password", "-s", "item", "-w"]
    session.get.assert_called_once_with("https://example.org/v1/models",
                                        headers={"Authorization": "Bearer synthetic-key"},
                                        timeout=10, allow_redirects=False)
    assert "synthetic-key" not in str(config) + capsys.readouterr().out
    monkeypatch.setattr(llm.sys, "platform", "linux")
    with pytest.raises(ValueError, match="macOS"):
        llm.read_key(config)


def test_settings_first_run(paths, monkeypatch):
    testing = pytest.importorskip("streamlit.testing.v1")
    monkeypatch.setattr(schedule, "execute", lambda args: (0, "未登録", ""))
    at = testing.AppTest.from_file(str(dashboard.APP), default_timeout=20).run()
    assert not at.exception and not at.error
    assert at.tabs[-1].label == "設定"
    assert len(at.tabs[-1].subheader) == 8
    assert at.sidebar.button[0].label == "今すぐ同期"


def test_exclusive(paths):
    from contextvars import Context
    from pha.operation import Busy, exclusive

    def attempt():
        with exclusive(paths):
            pass

    with exclusive(paths):
        attempt()
        with pytest.raises(Busy):
            Context().run(attempt)
    attempt()


def test_sync_from_settings(paths, monkeypatch):
    from pha import daily, ingest
    testing = pytest.importorskip("streamlit.testing.v1")
    monkeypatch.setattr(schedule, "execute", lambda args: (0, "未登録", ""))

    def sync(paths, zone, emit):
        ingest.connect(paths).close()
        emit("steps", "失敗")
        return "auth_error"

    monkeypatch.setattr(daily, "_sync", sync)
    at = testing.AppTest.from_file(str(dashboard.APP), default_timeout=20).run()
    at.sidebar.button[0].click().run()
    assert not at.exception and not at.error
    assert "再ログイン" in at.sidebar.warning[0].value
    assert not any("steps" in t.value for t in at.sidebar.text)  # auth error shows only the sign-in notice
    assert at.tabs[-1].label == "設定"


def test_sync_result_uses_japanese_names(paths, monkeypatch):
    from pha import daily, ingest
    testing = pytest.importorskip("streamlit.testing.v1")
    monkeypatch.setattr(schedule, "execute", lambda args: (0, "未登録", ""))

    def sync(paths, zone, emit):
        ingest.connect(paths).close()
        emit("steps", "失敗")
        return "failed"

    monkeypatch.setattr(daily, "_sync", sync)
    at = testing.AppTest.from_file(str(dashboard.APP), default_timeout=20).run()
    at.sidebar.button[0].click().run()
    assert at.sidebar.text[0].value == "歩数 失敗"


def test_ai_controls(paths, monkeypatch):
    testing = pytest.importorskip("streamlit.testing.v1")
    monkeypatch.setattr(schedule, "execute", lambda args: (0, "未登録", ""))
    at = testing.AppTest.from_file(str(dashboard.APP), default_timeout=20).run()

    def button(label):
        return next(b for b in at.tabs[-1].button if b.label == label)

    assert button("有効にする").disabled
    at.tabs[-1].text_input[0].set_value("synthetic").run()
    at.tabs[-1].checkbox[0].check().run()
    button("有効にする").click().run()
    assert llm.is_enabled(paths)
    button("無効にする").click().run()
    assert not llm.is_enabled(paths)
    assert not at.exception and not at.error


def test_mail_login_shows_next_to_button(paths, monkeypatch):
    import json
    testing = pytest.importorskip("streamlit.testing.v1")
    monkeypatch.setattr(schedule, "execute", lambda args: (0, "未登録", ""))
    paths.secrets_dir.mkdir(parents=True, exist_ok=True)
    (paths.secrets_dir / "client_secret.json").write_text(json.dumps({"installed": {
        "client_id": "id", "client_secret": "s", "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token", "redirect_uris": ["http://localhost"]}}))
    seen = {}
    monkeypatch.setattr(auth, "start_login", lambda p, scopes=auth.DEFAULT_SCOPES: seen.setdefault("start", scopes) and "https://accounts.google.com/x")
    monkeypatch.setattr(auth, "_loopback", lambda *a, scopes=None, **k: seen.setdefault("wait", scopes))
    at = testing.AppTest.from_file(str(dashboard.APP), default_timeout=20).run()
    next(b for b in at.tabs[-1].button if b.label == "メール送信の権限を追加してサインイン").click().run()
    assert seen["start"] == auth.MAIL_SCOPES
    waits = [b for b in at.tabs[-1].button if b.label == "ブラウザでの許可を待ち受ける"]
    assert len(waits) == 1  # shown once, in the mail section
    waits[0].click().run()
    assert seen["wait"] == auth.MAIL_SCOPES


def test_stale_warning_in_sidebar(paths, monkeypatch):
    from datetime import UTC, datetime
    from pha import daily

    testing = pytest.importorskip("streamlit.testing.v1")
    monkeypatch.setattr(schedule, "execute", lambda args: (0, "未登録", ""))
    monkeypatch.setattr(daily, "stale", lambda p, now: datetime(2026, 1, 2, 6, tzinfo=UTC))
    at = testing.AppTest.from_file(str(dashboard.APP), default_timeout=20).run()
    assert not at.exception
    assert any("届いていません" in w.value for w in at.sidebar.warning)
