import os
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Paths:
    data_dir: Path
    output_dir: Path

    @property
    def secrets_dir(self) -> Path:
        return self.data_dir / "secrets"

    @property
    def raw_dir(self) -> Path:
        return self.data_dir / "raw"

    @property
    def db_dir(self) -> Path:
        return self.data_dir / "db"

    def ensure_dirs(self) -> None:
        self.secrets_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        for directory in (self.raw_dir, self.db_dir, self.output_dir):
            directory.mkdir(parents=True, exist_ok=True)


def _user_data_dir() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/pha"
    if sys.platform == "win32":
        return Path(os.getenv("LOCALAPPDATA") or Path.home() / "AppData/Local") / "pha"
    return Path(os.getenv("XDG_DATA_HOME") or Path.home() / ".local/share") / "pha"


def in_container() -> bool:
    return os.getenv("PHA_CONTAINER") == "1"


READONLY = ("データの保存先に書き込めません。フォルダの権限と、コンテナでは compose.yaml の "
            "user の番号（データの持ち主の番号）を確かめてください")


def storage_writable(paths: Paths) -> bool:
    """True when the database folder and the database file accept writes."""
    import os
    from tempfile import NamedTemporaryFile

    db = paths.db_dir / "health.sqlite3"
    try:
        paths.db_dir.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=paths.db_dir, prefix=".write-test-"):
            pass
    except OSError:
        return False
    return not db.exists() or os.access(db, os.W_OK)


def get_paths() -> Paths:
    editable = (ROOT / "pyproject.toml").is_file()
    data = Path(os.getenv("PHA_DATA_DIR") or (ROOT / "data" if editable else _user_data_dir()))
    output = Path(os.getenv("PHA_OUTPUT_DIR") or (ROOT if editable else data) / "output")
    return Paths(data, output)
