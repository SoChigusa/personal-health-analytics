#!/usr/bin/env python3
"""Record that the orchestrator has reviewed a reader-facing document (last step of orchestrator-doc-review).

    python3 .claude/doc-review/review_mark.py <doc> --summary "defined X at first use; rephrased Y (12 edits)"

Refuses unless: the path matches a "documents" glob in .claude/doc-review/config.json; every configured
companion (e.g. the pdf of a .tex) exists and is not older than the document; every configured check
command exits 0; --summary is non-empty ("no change needed: <reason>" is allowed).  Then appends
    date  doc  sha256  remaining-scan-candidates  summary
to the review log.  Editing the document afterwards changes the hash: review the change and record again.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import shlex
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from common import is_document, load_config, repo_root  # noqa: E402

HEADER = "date\tdocument\tsha256\tscan_candidates\tsummary\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("doc")
    ap.add_argument("--summary", required=True)
    a = ap.parse_args()
    doc = Path(a.doc).resolve()
    root = repo_root(doc.parent)
    cfg = load_config(root)
    rel = doc.relative_to(root).as_posix()
    if not is_document(rel, cfg):
        print(f"{rel} does not match the document globs in .claude/doc-review/config.json", file=sys.stderr)
        return 2
    if not " ".join(a.summary.split()):
        print("--summary must say what the review adjusted", file=sys.stderr)
        return 2
    for ext in cfg["companions"].get(doc.suffix, []):
        comp = doc.with_suffix(ext)
        if not comp.exists() or comp.stat().st_mtime < doc.stat().st_mtime:
            print(f"{comp.relative_to(root)} is missing or older than {rel}: build it first", file=sys.stderr)
            return 1
    for check in cfg["checks"]:
        c = check.replace("{doc}", shlex.quote(rel))
        r = subprocess.run(c, shell=True, cwd=root, capture_output=True, text=True)
        if r.returncode != 0:
            print(r.stdout + r.stderr, file=sys.stderr)
            print(f"check failed: {c}", file=sys.stderr)
            return 1
    scan = subprocess.run([sys.executable, str(HERE / "term_scan.py"), str(doc)], cwd=root,
                          capture_output=True, text=True).stdout
    n_cand = sum(1 for l in scan.splitlines() if l.startswith("- "))
    log = root / cfg["log"]
    log.parent.mkdir(parents=True, exist_ok=True)
    if not log.exists():
        log.write_text(HEADER, encoding="utf-8")
    row = [datetime.date.today().isoformat(), rel, hashlib.sha256(doc.read_bytes()).hexdigest(), str(n_cand),
           " ".join(a.summary.split())]
    with log.open("a", encoding="utf-8") as fh:
        fh.write("\t".join(row) + "\n")
    print(f"recorded {rel} ({n_cand} scan candidates remain); stage {cfg['log']} with the document")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
