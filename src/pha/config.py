import os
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


def get_paths() -> Paths:
    return Paths(
        data_dir=Path(os.getenv("PHA_DATA_DIR") or ROOT / "data"),
        output_dir=Path(os.getenv("PHA_OUTPUT_DIR") or ROOT / "output"),
    )
