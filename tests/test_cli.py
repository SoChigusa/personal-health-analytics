import pytest

from pha import __version__
from pha.cli import main


@pytest.mark.parametrize("command", ["auth", "fetch", "ingest", "plot", "status"])
def test_stub(command, capsys):
    assert main([command]) == 2
    assert "未実装" in capsys.readouterr().out


def test_version(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == f"pha {__version__}"
