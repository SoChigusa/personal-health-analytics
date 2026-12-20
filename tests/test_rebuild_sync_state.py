import shutil
from contextlib import closing
from pathlib import Path

from pha import ingest
from pha.config import Paths
from pha.schema import SCHEMA_VERSION


def test_rebuild_keeps_sync_state(tmp_path):
    paths = Paths(tmp_path, tmp_path / "output")
    shutil.copytree(Path(__file__).parent / "fixtures/raw", paths.raw_dir)
    with closing(ingest.connect(paths)) as db:
        ingest.ingest_all(paths, db)
        row = ("steps", "2026-01-02T00:00:00Z", "2026-01-02T00:05:00Z", "f1", "complete", None)
        with db:
            db.execute("INSERT INTO sync_state VALUES (?,?,?,?,?,?)", row)
            db.execute("UPDATE meta SET value=? WHERE key='schema_version'", (str(SCHEMA_VERSION - 1),))
        ingest.ingest_all(paths, db)
        assert db.execute("SELECT * FROM sync_state").fetchall() == [row]
        assert db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone() == (str(SCHEMA_VERSION),)
        assert db.execute("SELECT count(*) FROM samples").fetchone()[0] > 0
