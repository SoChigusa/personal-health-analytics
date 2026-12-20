import os
import sys
import pytest
from pha import config
from pathlib import Path
from stat import S_IMODE

from pha.config import get_paths


def test_defaults(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PHA_DATA_DIR", raising=False)
    monkeypatch.delenv("PHA_OUTPUT_DIR", raising=False)
    root = Path(__file__).resolve().parents[1]
    paths = get_paths()
    assert paths.data_dir == root / "data"
    assert paths.output_dir == root / "output"


def test_overrides_and_directory_creation(tmp_path, monkeypatch):
    data = tmp_path / "storage"
    output = tmp_path / "reports"
    monkeypatch.setenv("PHA_DATA_DIR", str(data))
    monkeypatch.setenv("PHA_OUTPUT_DIR", str(output))
    paths = get_paths()
    assert paths.data_dir == data
    assert paths.output_dir == output
    assert paths.secrets_dir == data / "secrets"
    assert paths.raw_dir == data / "raw"
    assert paths.db_dir == data / "db"

    paths.ensure_dirs()
    paths.ensure_dirs()
    for directory in (paths.secrets_dir, paths.raw_dir, paths.db_dir, output):
        assert directory.is_dir()
    if os.name == "posix":
        assert S_IMODE(paths.secrets_dir.stat().st_mode) == 0o700


@pytest.mark.parametrize("platform,env,relative", [
    ("darwin", None, "Library/Application Support/pha"),
    ("win32", "LOCALAPPDATA", "custom/pha"),
    ("linux", "XDG_DATA_HOME", "custom/pha"),
    ("linux", None, ".local/share/pha"),
])
def test_installed(tmp_path, monkeypatch, platform, env, relative):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    for key in ("PHA_DATA_DIR", "PHA_OUTPUT_DIR", "XDG_DATA_HOME"):
        monkeypatch.delenv(key, raising=False)
    if env:
        monkeypatch.setenv(env, str(tmp_path / "custom"))
    data = tmp_path / relative
    assert get_paths() == config.Paths(data, data / "output")
    monkeypatch.setenv("PHA_DATA_DIR", str(tmp_path))
    assert get_paths() == config.Paths(tmp_path, tmp_path / "output")
    monkeypatch.setenv("PHA_OUTPUT_DIR", str(tmp_path / "reports"))
    assert get_paths().output_dir == tmp_path / "reports"
