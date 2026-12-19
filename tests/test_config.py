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
    assert S_IMODE(paths.secrets_dir.stat().st_mode) == 0o700
