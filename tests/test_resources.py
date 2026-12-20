import pytest
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock

from pha import resources


def test_data_types():
    source = Path(__file__).resolve().parents[1] / "docs/reference/data-types.json"
    bundled = Path(resources.__file__).parent / "data/data-types.json"
    assert source.read_bytes() == bundled.read_bytes()
    assert resources.load_data_types() == json.loads(source.read_bytes())


def test_zone(monkeypatch):
    detector = Mock()
    detector.get_localzone.return_value = UTC
    monkeypatch.setitem(sys.modules, "tzlocal", detector)
    monkeypatch.setenv("TZ", ":Asia/Tokyo")
    assert resources.local_zone().key == "Asia/Tokyo"
    detector.get_localzone.assert_not_called()
    monkeypatch.delenv("TZ")
    assert resources.local_zone() is UTC
    detector.get_localzone.side_effect = OSError()
    assert resources.local_zone() == datetime.now().astimezone().tzinfo


def test_bundled_data_types_not_ignored_by_git():
    # Regression: a "data/" rule in .gitignore once excluded src/pha/data/ from the repository.
    import shutil
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    if not shutil.which("git") or not (root / ".git").exists():
        pytest.skip("git checkout required")
    result = subprocess.run(["git", "check-ignore", "-q", "src/pha/data/data-types.json"], cwd=root)
    assert result.returncode == 1  # 1 = not ignored
