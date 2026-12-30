"""Reading saved API responses."""
import gzip
import json


def read_page(directory, name):
    """Read one saved API response, compressed or not (archives are compressed over time)."""
    path = directory / name
    if not path.exists() and path.suffix == ".json" and path.with_suffix(".json.gz").exists():
        path = path.with_suffix(".json.gz")
    if path.suffix == ".gz":
        with gzip.open(path, "rt", encoding="utf-8") as stream:
            return json.load(stream)
    return json.loads(path.read_text("utf-8"))
