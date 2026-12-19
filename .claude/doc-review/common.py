"""Shared helpers for the orchestrator-doc-review scripts (config, glob matching, git)."""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

CONFIG = ".claude/doc-review/config.json"
DEFAULT = {
    "documents": [],                      # globs of reader-facing documents, relative to the repo root
    "log": ".claude/doc-review/review_log.tsv",
    "companions": {},                     # e.g. {".tex": [".pdf"]}: built output committed with the source
    "checks": [],                         # extra commands run by review_mark.py, "{doc}" is replaced
    "watch": [],                          # repository-specific jargon added to the scan's watch list
}


def load_config(root: Path) -> dict:
    cfg = dict(DEFAULT)
    p = root / CONFIG
    if p.exists():
        cfg.update(json.loads(p.read_text(encoding="utf-8")))
    return cfg


def glob_to_regex(pattern: str) -> re.Pattern:
    """Git-style glob: `**` spans directories, `*` and `?` stay inside one path component."""
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif pattern[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return re.compile(out + r"\Z")


def is_document(path: str, cfg: dict) -> bool:
    return any(glob_to_regex(g).match(path) for g in cfg["documents"])


def git(root: Path | str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True)


def repo_root(start: Path | str = ".") -> Path:
    cp = git(start, "rev-parse", "--show-toplevel")
    return Path(cp.stdout.decode().strip() or start).resolve()
