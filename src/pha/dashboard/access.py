"""Shared dashboard credentials and local address."""
import secrets
import socket
import subprocess
import sys

from pha import auth


def access_key(paths, rotate=False):
    path = paths.secrets_dir / "dashboard.json"
    if rotate or not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        auth._save(path, {"key": secrets.token_urlsafe(24)})
    return auth._read(path, "key")["key"]


def local_url(port=8501):
    host = ""
    if sys.platform == "darwin":
        try:
            host = subprocess.check_output(
                ["scutil", "--get", "LocalHostName"], text=True,
                stderr=subprocess.DEVNULL, timeout=3,
            ).strip()
        except (OSError, subprocess.SubprocessError):
            pass
    host = (host or socket.gethostname()).split(".")[0]
    return f"http://{host}.local:{port}"
