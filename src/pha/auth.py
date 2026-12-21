"""Google desktop OAuth with loopback and manual redirects."""
import base64
import hashlib
import json
import math
import secrets
import re
import sys
import webbrowser
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic
from urllib.parse import parse_qs, urlencode, urlsplit

import requests

from .config import Paths, get_paths

DEFAULT_SCOPES = tuple(
    f"https://www.googleapis.com/auth/googlehealth.{name}.readonly"
    for name in ("activity_and_fitness", "health_metrics_and_measurements", "sleep", "profile")
)
GMAIL = "https://www.googleapis.com/auth/gmail.send"
MAIL_SCOPES = DEFAULT_SCOPES + (GMAIL, "openid", "email")


def has_mail_scope(token):
    scope = token.get("scope")
    return isinstance(scope, str) and GMAIL in scope.split()


def verified_email(jwt):
    # Only for id_token received directly over TLS from Google's pinned token
    # endpoint (no redirects). We therefore omit separate signature verification.
    if not isinstance(jwt, str):
        return None
    try:
        header, payload, signature = jwt.split(".")
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except ValueError:
        return None
    if header and signature and isinstance(claims, dict) and claims.get("email_verified") is True:
        address = claims.get("email")
        if isinstance(address, str) and re.fullmatch(r"[a-zA-Z0-9._%+'-]+@[a-zA-Z0-9.-]+", address):
            return address
    return None


_RELOGIN = "ダッシュボードの「設定」でサインインし直してください（端末では pha auth login）。"


class AuthError(Exception):
    """Safe to display to the user."""


def _read(path: Path, *required: str) -> dict:
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise AuthError(f"{path.name} を読み込めません。{_RELOGIN}") from None
    if not isinstance(obj, dict) or not all(
        isinstance(obj.get(k), str) and obj[k] for k in required
    ):
        raise AuthError(f"{path.name} の形式が不正です。{_RELOGIN}")
    return obj


def _save(path: Path, obj: dict) -> None:
    # Create privately even when replacing a file with permissive permissions.
    stream = NamedTemporaryFile("w", dir=path.parent, delete=False)
    tmp = Path(stream.name)
    try:
        with stream:
            json.dump(obj, stream)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _client(paths: Paths) -> dict:
    obj = _read(paths.secrets_dir / "client_secret.json")
    cfg = obj.get("installed") or obj.get("web")  # desktop app or web server client
    keys = ("client_id", "client_secret", "auth_uri", "token_uri")
    if not isinstance(cfg, dict) or not all(
        isinstance(cfg.get(k), str) and cfg[k] for k in keys
    ):
        raise AuthError("デスクトップ アプリまたはウェブ アプリケーション用の client_secret.json が必要です。")
    if cfg["token_uri"] != "https://oauth2.googleapis.com/token":
        raise AuthError("Google の token_uri を確認してください。")
    return dict(cfg, is_web=not obj.get("installed"))


def start_login(paths: Paths, scopes: Iterable[str] = DEFAULT_SCOPES) -> str:
    cfg = _client(paths)
    redirects = cfg.get("redirect_uris") or ["http://127.0.0.1"]
    if not isinstance(redirects, list) or not isinstance(redirects[0], str) or not redirects[0]:
        raise AuthError("redirect_uris を確認してください。")
    url, pending = _authorization(cfg, redirects[0], scopes)
    _save(paths.secrets_dir / "pending_auth.json", pending)
    return url


def _authorization(cfg, redirect_uri, scopes):
    verifier = secrets.token_urlsafe(32)
    digest = hashlib.sha256(verifier.encode()).digest()
    params = dict(
        redirect_uri=redirect_uri, state=secrets.token_urlsafe(32), scope=" ".join(scopes)
    )
    pending = dict(params, code_verifier=verifier)
    params.update(
        client_id=cfg["client_id"], response_type="code", access_type="offline",
        prompt="consent", code_challenge_method="S256",
        code_challenge=base64.urlsafe_b64encode(digest).decode().rstrip("="),
    )
    if has_mail_scope(params):
        params["include_granted_scopes"] = "true"
    return cfg["auth_uri"] + "?" + urlencode(params), pending


def _code(value: str, state: str) -> str:
    value = value.strip()
    if "://" in value:
        try:
            query = parse_qs(urlsplit(value).query, keep_blank_values=True)
        except ValueError:
            raise AuthError("転送先 URL が不正です。") from None
        if query.get("state") != [state]:
            raise AuthError("state がないか一致しません。")
        if "error" in query or len(query.get("code", [])) != 1:
            raise AuthError("認可コードを取得できませんでした。")
        value = query["code"][0].strip()
    if not value:
        raise AuthError("認可コードが必要です。")
    return value


def _exchange(paths, form, previous, session=None):
    cfg = _client(paths)
    form.update(client_id=cfg["client_id"], client_secret=cfg["client_secret"])
    try:
        response = (session or requests).post(
            cfg["token_uri"], data=form, timeout=30, allow_redirects=False
        )
        body = response.json()
    except (requests.RequestException, ValueError):
        raise AuthError("トークンの取得に失敗しました。") from None
    if not isinstance(body, dict):
        raise AuthError("トークン応答が不正です。")
    if body.get("error") == "invalid_grant":
        raise AuthError("認可が無効です。" + _RELOGIN)
    if response.status_code != 200 or "error" in body:
        raise AuthError("トークンの取得に失敗しました。")
    try:
        expiry = datetime.now(UTC) + timedelta(seconds=int(body["expires_in"]))
    except (KeyError, TypeError, ValueError, OverflowError):
        raise AuthError("トークンの期限が不正です。") from None
    token = dict(
        access_token=body.get("access_token"),
        refresh_token=body.get("refresh_token") or previous.get("refresh_token"),
        expiry=expiry.isoformat(), scope=body.get("scope", previous.get("scope", "不明")),
        token_type=body.get("token_type", previous.get("token_type", "Bearer")),
    )
    if form["grant_type"] == "refresh_token":
        for key in ("email", "refresh_expiry"):
            if key in previous:
                token[key] = previous[key]
    if "id_token" in body:
        token.pop("email", None)
        if address := verified_email(body["id_token"]):
            token["email"] = address
    lifetime = body.get("refresh_token_expires_in")
    if isinstance(lifetime, int) and 0 < lifetime < 10**11:
        token["refresh_expiry"] = (datetime.now(UTC) + timedelta(seconds=lifetime)).isoformat()
    if not token["refresh_token"]:
        raise AuthError("更新用トークンがありません。" + _RELOGIN)
    if not all(isinstance(v, str) and v for v in token.values()):
        raise AuthError("トークン応答が不正です。")
    _save(paths.secrets_dir / "token.json", token)
    return token


def complete_login(paths: Paths, code_or_url: str) -> dict:
    path = paths.secrets_dir / "pending_auth.json"
    pending = _read(path, "state", "code_verifier", "redirect_uri", "scope")
    token = _redeem(paths, pending, code_or_url)
    path.unlink(missing_ok=True)
    return token


def _redeem(paths, pending, code_or_url):
    form = dict(
        grant_type="authorization_code", code=_code(code_or_url, pending["state"]),
        code_verifier=pending["code_verifier"], redirect_uri=pending["redirect_uri"],
    )
    return _exchange(paths, form, pending)


def login_status(paths):
    token = paths.secrets_dir / "token.json"
    client = paths.secrets_dir / "client_secret.json"
    saved = datetime.fromtimestamp(token.stat().st_mtime, UTC) if token.is_file() else None
    return client, client.is_file(), saved


def logout(paths):
    (paths.secrets_dir / "token.json").unlink(missing_ok=True)


def _loopback(paths, cfg, timeout, show=None, scopes=DEFAULT_SCOPES):
    if not math.isfinite(timeout) or timeout <= 0:
        raise AuthError("--timeout には正の秒数を指定してください。")
    error = None
    finished = False

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # Never log authorization codes or state.

        def setup(self):
            self.request.settimeout(max(0.001, deadline - monotonic()))
            super().setup()

        def do_GET(self):
            nonlocal error, finished
            if self.path.partition("?")[0] != "/":
                self.send_error(404)
                return
            finished = True
            try:
                _redeem(paths, pending, redirect_uri.rstrip("/") + self.path)
            except (AuthError, OSError) as exc:
                error = exc
            message = ("サインインに失敗しました。" if error else
                       "サインインが完了しました。このタブを閉じてください")
            self.send_response(400 if error else 200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(f"<!doctype html><p>{message}</p>".encode())

    with HTTPServer(("127.0.0.1", 0), Callback) as server:
        redirect_uri = f"http://127.0.0.1:{server.server_port}/"
        url, pending = _authorization(cfg, redirect_uri, scopes)
        if show:
            show(url)
        else:
            print(url, flush=True)
        try:
            webbrowser.open(url)
        except (webbrowser.Error, OSError):
            pass
        deadline = monotonic() + timeout
        while not finished:
            server.timeout = deadline - monotonic()
            if server.timeout <= 0:
                raise AuthError("サインインがタイムアウトしました。")
            server.handle_request()
        if error:
            raise error


def current_token(paths: Paths, session: requests.Session | None = None) -> dict:
    token = _read(paths.secrets_dir / "token.json", "access_token", "refresh_token", "expiry")
    try:
        expiry = datetime.fromisoformat(token["expiry"])
        refresh = expiry <= datetime.now(UTC) + timedelta(seconds=60)
    except (ValueError, TypeError):
        raise AuthError("トークンの期限が不正です。" + _RELOGIN) from None
    if refresh:
        form = dict(grant_type="refresh_token", refresh_token=token["refresh_token"])
        token = _exchange(paths, form, token, session)
    return token


# Access tokens limited to the health scopes, per refresh token, for this process.
_health_tokens: dict[tuple[str, tuple[str, ...]], tuple[str, datetime]] = {}


def get_access_token(paths: Paths, session=None) -> str:
    """Access token for the Google Health API.

    The Health API rejects tokens that also carry other scopes ("disallowed OAuth
    scope"), such as gmail.send, openid and email after mail is enabled. In that case
    ask Google for a token limited to the granted health scopes. It is kept in memory
    only; token.json keeps the full grant for mail.
    """
    token = current_token(paths, session)
    granted = token.get("scope", "").split()
    health = tuple(scope for scope in DEFAULT_SCOPES if scope in granted)
    if not health or set(granted) <= set(DEFAULT_SCOPES):
        return token["access_token"]
    key = (token["refresh_token"], health)
    cached = _health_tokens.get(key)
    if cached and cached[1] > datetime.now(UTC) + timedelta(seconds=60):
        return cached[0]
    cfg = _client(paths)
    form = dict(grant_type="refresh_token", refresh_token=token["refresh_token"],
                scope=" ".join(health), client_id=cfg["client_id"],
                client_secret=cfg["client_secret"])
    try:
        response = (session or requests).post(cfg["token_uri"], data=form, timeout=30,
                                              allow_redirects=False)
        body = response.json()
    except (requests.RequestException, ValueError):
        raise AuthError("トークンの取得に失敗しました。") from None
    if not isinstance(body, dict):
        raise AuthError("トークン応答が不正です。")
    if body.get("error") == "invalid_grant":
        raise AuthError("認可が無効です。" + _RELOGIN)
    if response.status_code != 200 or "error" in body:
        raise AuthError("トークンの取得に失敗しました。")
    access = body.get("access_token")
    try:
        expiry = datetime.now(UTC) + timedelta(seconds=int(body["expires_in"]))
    except (KeyError, TypeError, ValueError, OverflowError):
        raise AuthError("トークンの期限が不正です。") from None
    if not isinstance(access, str) or not access:
        raise AuthError("トークン応答が不正です。")
    _health_tokens[key] = (access, expiry)
    return access


def _run(args) -> int:
    paths = get_paths()
    path = paths.secrets_dir / "token.json"
    try:
        if args.action == "login":
            scopes = MAIL_SCOPES if args.with_mail else DEFAULT_SCOPES
            if not (args.manual or args.no_wait):
                cfg = _client(paths)
                if not cfg["is_web"]:
                    _loopback(paths, cfg, args.timeout, scopes=scopes)
                    return 0
                print("ウェブ アプリケーション用のため、貼り付け方式に切り替えます。")
            print(start_login(paths, scopes))
            if args.no_wait:
                return 0
            complete_login(paths, input("転送先 URL または認可コードを貼り付けてください > "))
        elif args.action == "complete":
            complete_login(paths, args.code_or_url)
        elif args.action == "logout":
            logout(paths)
        elif path.exists():
            token = _read(path, "expiry", "scope")
            print(f"トークンあり\n期限 {token['expiry']}\nスコープ {token['scope']}")
        else:
            print("トークンなし")
    except AuthError as exc:
        print(exc, file=sys.stderr)
        return 1
    except (EOFError, OSError):
        print("認証情報の入出力に失敗しました。", file=sys.stderr)
        return 1
    return 0


def register(subparsers) -> None:
    parser = subparsers.add_parser("auth")
    parser.set_defaults(handler=_run)
    commands = parser.add_subparsers(dest="action", required=True)
    login = commands.add_parser("login")
    login.add_argument("--with-mail", action="store_true", help="本人宛てのメール送信権限を追加")
    login.add_argument("--manual", action="store_true", help="転送先を手動で貼り付ける")
    login.add_argument("--timeout", type=float, default=300, help="転送を待つ秒数（既定 300）")
    login.add_argument("--no-wait", action="store_true")
    commands.add_parser("complete").add_argument("code_or_url")
    commands.add_parser("status")
    commands.add_parser("logout")
