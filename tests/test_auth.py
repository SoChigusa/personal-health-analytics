import argparse
import base64
import hashlib
import json
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest

from pha import auth
from pha.config import Paths


@pytest.fixture
def paths(tmp_path, monkeypatch):
    p = Paths(tmp_path / "data", tmp_path / "output")
    p.ensure_dirs()
    monkeypatch.setenv("PHA_DATA_DIR", str(p.data_dir))
    client = dict(client_id="id", client_secret="private-client",
                  auth_uri="https://accounts.google.com/o/oauth2/auth",
                  token_uri="https://oauth2.googleapis.com/token",
                  redirect_uris=["http://localhost", "http://unused"])
    (p.secrets_dir / "client_secret.json").write_text(json.dumps({"installed": client}))
    return p


@pytest.fixture(autouse=True)
def post(monkeypatch):
    mock = Mock()
    monkeypatch.setattr(auth.requests, "post", mock)
    mock.return_value.status_code = 200
    mock.return_value.json.return_value = dict(
        access_token="private-access", refresh_token="private-refresh",
        expires_in=3600, scope="granted", token_type="Bearer",
    )
    return mock


def test_login(paths, post):
    url = auth.start_login(paths)
    query = parse_qs(urlsplit(url).query)
    pending = paths.secrets_dir / "pending_auth.json"
    assert pending.stat().st_mode & 0o777 == 0o600
    verifier = json.loads(pending.read_text())["code_verifier"]
    digest = hashlib.sha256(verifier.encode()).digest()
    assert query["code_challenge"] == [base64.urlsafe_b64encode(digest).decode().rstrip("=")]
    assert query["code_challenge_method"] == ["S256"]
    assert query["scope"] == [" ".join(auth.DEFAULT_SCOPES)]
    assert query["redirect_uri"] == ["http://localhost"]
    assert query["access_type"] == ["offline"]
    assert query["prompt"] == ["consent"]
    assert query["response_type"] == ["code"]
    assert verifier not in url and "private-client" not in url
    token = auth.complete_login(paths, "http://localhost/?code=a%2Bb&state=" + query["state"][0])
    form = post.call_args.kwargs["data"]
    assert form["code"] == "a+b" and form["code_verifier"] == verifier
    assert form["redirect_uri"] == "http://localhost"
    assert not pending.exists()
    path = paths.secrets_dir / "token.json"
    assert path.stat().st_mode & 0o777 == 0o600
    assert json.loads(path.read_text()) == token
    assert datetime.fromisoformat(token["expiry"]).utcoffset() == timedelta(0)
    assert auth.get_access_token(paths) == "private-access"
    post.assert_called_once()


@pytest.mark.parametrize("suffix", ["", "&state=wrong", "&state=x&state=y"])
def test_bad_state(paths, post, suffix):
    auth.start_login(paths)
    with pytest.raises(auth.AuthError, match="state"):
        auth.complete_login(paths, "http://localhost/?code=test" + suffix)
    post.assert_not_called()


@pytest.mark.parametrize("seconds", [-10, 59])
def test_refresh(paths, post, seconds):
    auth.start_login(paths)
    token = auth.complete_login(paths, " 4/raw ")
    assert post.call_args.kwargs["data"]["code"] == "4/raw"
    path = paths.secrets_dir / "token.json"
    token["expiry"] = (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat()
    path.write_text(json.dumps(token))
    path.chmod(0o644)
    session = Mock()
    session.post.return_value.status_code = 200
    session.post.return_value.json.return_value = dict(access_token="new", expires_in=3600)
    assert auth.get_access_token(paths, session) == "new"
    assert session.post.call_args.kwargs["data"]["refresh_token"] == "private-refresh"
    saved = json.loads(path.read_text())
    assert saved["refresh_token"] == "private-refresh"
    assert saved["scope"] == "granted"
    assert saved["access_token"] == "new"
    assert path.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("missing", [True, False])
def test_relogin(paths, post, missing):
    auth.start_login(paths)
    post.return_value.json.return_value["expires_in"] = 1
    token = auth.complete_login(paths, "test")
    if missing:
        del token["refresh_token"]
        (paths.secrets_dir / "token.json").write_text(json.dumps(token))
    post.return_value.status_code = 400
    post.return_value.json.return_value = dict(error="invalid_grant", error_description="private-refresh")
    with pytest.raises(auth.AuthError, match="pha auth login") as exc:
        auth.get_access_token(paths)
    assert "private" not in str(exc.value)
    assert post.call_count == (1 if missing else 2)


def test_commands(paths, post, monkeypatch, capsys):
    parser = argparse.ArgumentParser()
    auth.register(parser.add_subparsers())

    def run(*argv):
        args = parser.parse_args(["auth", *argv])
        assert args.handler(args) == 0
        return capsys.readouterr().out

    (paths.secrets_dir / "client_secret.json").write_text(json.dumps({
        "installed": dict(client_id="id", client_secret="private-client",
                          auth_uri="https://accounts.google.com/o/oauth2/auth",
                          token_uri="https://oauth2.googleapis.com/token")
    }))
    url = run("login", "--no-wait")
    assert parse_qs(urlsplit(url).query)["redirect_uri"] == ["http://127.0.0.1"]
    post.assert_not_called()
    run("complete", "code")
    status = run("status")
    assert "granted" in status and "期限" in status and "private" not in status
    run("logout")
    assert "なし" in run("status")
    monkeypatch.setattr("builtins.input", lambda prompt: "pasted")
    run("login")
    assert post.call_args.kwargs["data"]["code"] == "pasted"


def test_web_client_redirect_to_google(paths, post):
    # Google's setup guide creates a "Web server" client with redirect https://www.google.com.
    client = dict(client_id="id", client_secret="private-client",
                  auth_uri="https://accounts.google.com/o/oauth2/auth",
                  token_uri="https://oauth2.googleapis.com/token",
                  redirect_uris=["https://www.google.com"])
    (paths.secrets_dir / "client_secret.json").write_text(json.dumps({"web": client}))
    url = auth.start_login(paths)
    query = parse_qs(urlsplit(url).query)
    assert query["redirect_uri"] == ["https://www.google.com"]
    state = query["state"][0]
    auth.complete_login(paths, f"https://www.google.com/?state={state}&code=abc&scope=x")
    assert post.call_args.kwargs["data"]["redirect_uri"] == "https://www.google.com"
    assert post.call_args.kwargs["data"]["code"] == "abc"
