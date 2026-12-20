"""Streamlit is optional until the dashboard is launched."""

import os
import subprocess
import sys
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory

from pha.schema import DB_FILENAME

APP = Path(__file__).resolve().with_name("app.py")


def register(subparsers):
    parser = subparsers.add_parser("dashboard")
    parser.add_argument("--port", type=int)
    parser.add_argument("--demo", action="store_true")
    parser.set_defaults(handler=_run)


def _run(args):
    if find_spec("streamlit") is None:
        print(
            "Streamlit をインストールしてください。pip install -e '.[dashboard]'",
            file=sys.stderr,
        )
        return 1
    cmd = [
        sys.executable,
        "-m",
        "streamlit",
        "run",
        str(APP),
        "--server.address=localhost",
    ]
    if args.port is not None:
        cmd.extend(["--server.port", str(args.port)])
    if not args.demo:
        return subprocess.call(cmd)

    from pha.demo import make_demo_db

    with TemporaryDirectory() as root:
        make_demo_db(Path(root) / "db" / DB_FILENAME)
        return subprocess.call(cmd, env={**os.environ, "PHA_DATA_DIR": root, "PHA_OUTPUT_DIR": root, "PHA_DASHBOARD_DEMO": "1"})
