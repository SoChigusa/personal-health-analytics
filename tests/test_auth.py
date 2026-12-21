import argparse
import base64
import hashlib
import json
import os
import socket
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from io import BytesIO
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest
import requests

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
    if os.name == "posix":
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
    if os.name == "posix":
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
    if os.name == "posix":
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
    if os.name == "posix":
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
    run("login", "--manual")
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


@pytest.fixture(autouse=True)
def browser(monkeypatch):
    mock = Mock()
    monkeypatch.setattr(auth.webbrowser, "open", mock)
    return mock


def login(*argv):
    parser = argparse.ArgumentParser()
    auth.register(parser.add_subparsers())
    args = parser.parse_args(["auth", "login", *argv])
    return args.handler(args)


@pytest.fixture
def loopback():
    try:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
    except PermissionError:
        pytest.skip("Local TCP sockets are prohibited in this environment")


@pytest.mark.parametrize("valid", [True, False])
def test_callback(loopback, paths, browser, post, valid, capsys):
    with ThreadPoolExecutor(1) as pool:
        responses = []

        def redirect(url):
            query = parse_qs(urlsplit(url).query)
            uri = query["redirect_uri"][0]
            assert uri.startswith("http://127.0.0.1:") and uri.endswith("/")
            params = dict(code="abc", state=query["state"][0] if valid else "wrong")
            responses.append(pool.submit(requests.get, uri, params=params, timeout=5))

        browser.side_effect = redirect
        assert login("--timeout", "3") == (0 if valid else 1)
        response = responses[0].result()
    output = capsys.readouterr()
    assert browser.call_args.args[0] in output.out
    assert not (paths.secrets_dir / "pending_auth.json").exists()
    if valid:
        assert response.status_code == 200
        assert "サインインが完了しました。このタブを閉じてください" in response.text
        form = post.call_args.kwargs["data"]
        assert form["code"] == "abc"
        assert form["redirect_uri"] == response.url.split("?")[0]
        digest = hashlib.sha256(form["code_verifier"].encode()).digest()
        query = parse_qs(urlsplit(browser.call_args.args[0]).query)
        assert query["code_challenge"] == [base64.urlsafe_b64encode(digest).decode().rstrip("=")]
    else:
        assert response.status_code == 400
        assert "state" in output.err
        post.assert_not_called()


def test_timeout(loopback, paths, browser, post, capsys):
    browser.side_effect = OSError()
    assert login("--timeout", "0.02") == 1
    output = capsys.readouterr()
    assert browser.call_args.args[0] in output.out
    assert "タイムアウト" in output.err
    post.assert_not_called()


def test_web_fallback(paths, browser, post, monkeypatch, capsys):
    path = paths.secrets_dir / "client_secret.json"
    path.write_text(json.dumps({"web": json.loads(path.read_text())["installed"]}))
    monkeypatch.setattr("builtins.input", lambda prompt: "manual")
    assert login() == 0
    assert "貼り付け方式" in capsys.readouterr().out
    browser.assert_not_called()
    assert post.call_args.kwargs["data"]["code"] == "manual"


@pytest.mark.parametrize("mode", ["success", "mismatch", "timeout"])
def test_http_handler_without_network(paths, browser, post, monkeypatch, capsys, mode):
    server = Mock(server_port=4567)
    connection = Mock()
    output = bytearray()
    connection.sendall.side_effect = output.extend

    def serve(address, handler):
        assert address == ("127.0.0.1", 0)
        server.handle_request.side_effect = lambda: handler(connection, address, server)
        return server

    def open_url(url):
        query = parse_qs(urlsplit(url).query)
        assert query["redirect_uri"] == ["http://127.0.0.1:4567/"]
        state = query["state"][0] if mode == "success" else "wrong"
        request = f"GET /?state={state}&code=abc HTTP/1.0\r\n\r\n"
        connection.makefile.return_value = BytesIO(request.encode())


    monkeypatch.setattr(auth, "HTTPServer", lambda *args: nullcontext(serve(*args)))
    browser.side_effect = open_url
    if mode == "timeout":
        monkeypatch.setattr(auth, "monotonic", Mock(side_effect=[0, 301]))
    assert login() == (0 if mode == "success" else 1)
    if mode == "success":
        assert "サインインが完了しました" in output.decode()
        assert post.call_args.kwargs["data"]["code"] == "abc"
    else:
        post.assert_not_called()
        assert ("state" if mode == "mismatch" else "タイムアウト") in capsys.readouterr().err


def test_mail_login_and_refresh(paths, post):
    url = auth.start_login(paths, auth.MAIL_SCOPES)
    query = parse_qs(urlsplit(url).query)
    assert query["include_granted_scopes"] == ["true"]
    assert set(query["scope"][0].split()) == set(auth.MAIL_SCOPES)
    claims = b'{"email":"sample@example.org","email_verified":true}'
    jwt = "h." + base64.urlsafe_b64encode(claims).decode().rstrip("=") + ".s"
    body = post.return_value.json.return_value
    body.update(scope=auth.GMAIL, id_token=jwt, expires_in=1)
    auth.complete_login(paths, "code")
    del body["id_token"], body["scope"]
    token = auth.current_token(paths)
    assert post.call_count == 2
    assert token["email"] == "sample@example.org" and auth.has_mail_scope(token)
    assert "id_token" not in token


def test_health_token_excludes_mail_scopes(paths, post):
    granted = " ".join(auth.MAIL_SCOPES)
    expiry = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    (paths.secrets_dir / "token.json").write_text(json.dumps(dict(
        access_token="full-access", refresh_token="private-refresh", expiry=expiry,
        scope=granted, token_type="Bearer")))
    auth._health_tokens.clear()
    post.return_value.json.return_value = dict(access_token="health-access", expires_in=3600)
    assert auth.get_access_token(paths) == "health-access"
    assert auth.get_access_token(paths) == "health-access"  # reused until it expires
    assert post.call_count == 1
    form = post.call_args.kwargs["data"]
    assert form["grant_type"] == "refresh_token"
    assert set(form["scope"].split()) == set(auth.DEFAULT_SCOPES)
    # The stored grant keeps every scope for mail.
    stored = json.loads((paths.secrets_dir / "token.json").read_text())
    assert stored["access_token"] == "full-access" and stored["scope"] == granted


def test_health_only_grant_uses_stored_token(paths, post):
    expiry = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    (paths.secrets_dir / "token.json").write_text(json.dumps(dict(
        access_token="stored", refresh_token="r", expiry=expiry,
        scope=" ".join(auth.DEFAULT_SCOPES), token_type="Bearer")))
    assert auth.get_access_token(paths) == "stored"
    post.assert_not_called()
