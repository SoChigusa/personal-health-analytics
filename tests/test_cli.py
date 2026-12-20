import pytest

from pha import __version__
from pha.cli import main


def test_all_commands_registered(capsys):
    with pytest.raises(SystemExit):
        main(["--help"])
    out = capsys.readouterr().out
    for command in ("auth", "fetch", "devices", "ingest", "status", "plot", "demo", "sync", "quality", "dashboard", "sleep", "recovery", "log", "correlate", "anomalies", "report", "suggest", "experiment", "llm", "daily", "schedule"):
        assert command in out


def test_version(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == f"pha {__version__}"
