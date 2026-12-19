#!/usr/bin/env python3
"""PreToolUse hook (Bash) installed by orchestrator-doc-review: refuse a `git commit` that includes a
reader-facing document whose committed content has no recorded orchestrator review.

Configuration: .claude/doc-review/config.json ("documents" globs, "log", "companions").  For every
document in the commit: its sha256 must appear in the review log, the log must be in the same commit,
and the companion files (e.g. the pdf of a .tex) must be in the same commit.  Other commands pass.
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import shlex
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import git, is_document, load_config  # noqa: E402

COMMIT = re.compile(r"\bgit\b(?:\s+(?:-C|-c)\s+\S+|\s+--[\w-]+(?:=\S+)?)*\s+commit\b")


def lines(cp) -> list[str]:
    return [l for l in cp.stdout.decode().splitlines() if l]


def added_paths(cmd: str, changed: set[str]) -> set[str]:
    """Working-tree paths that a `git add` earlier in the same command will stage."""
    head = cmd[:COMMIT.search(cmd).start()]
    out: set[str] = set()
    for m in re.finditer(r"\bgit\b(?:\s+(?:-C|-c)\s+\S+)*\s+add\b([^;&|\n]*)", head):
        try:
            args = shlex.split(m.group(1))
        except ValueError:
            args = m.group(1).split()
        pats = [a for a in args if not a.startswith("-")]
        if any(a in ("-A", "--all", "-u", "--update") for a in args) or "." in pats:
            out |= changed
            continue
        for pat in (p.rstrip("/") for p in pats):
            out |= {c for c in changed if c == pat or c.startswith(pat + "/") or fnmatch.fnmatch(c, pat)}
    return out


def main() -> None:
    try:
        data = json.load(sys.stdin)
    except Exception:
        return
    cmd = (data.get("tool_input") or {}).get("command", "")
    if not COMMIT.search(cmd):
        return
    root = Path(os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or ".")
    cfg = load_config(root)
    if not cfg["documents"]:
        return
    all_flag = re.search(r"\bcommit\b[^\n;&|]*\s-[a-zA-Z]*a[a-zA-Z]*\b|\bcommit\b[^\n;&|]*\s--all\b", cmd) is not None
    staged = set(lines(git(root, "diff", "--cached", "--name-only")))
    unstaged = set(lines(git(root, "diff", "--name-only")))
    untracked = set(lines(git(root, "ls-files", "-o", "--exclude-standard")))
    worktree = {p for p in unstaged if all_flag or p in cmd} | added_paths(cmd, unstaged | untracked)
    committed = staged | worktree
    docs = sorted(p for p in committed if is_document(p, cfg) and (root / p).exists())
    if not docs:
        return

    def content(path: str) -> bytes:
        if path in worktree:
            return (root / path).read_bytes()
        return git(root, "show", f":{path}").stdout

    log_path = cfg["log"]
    problems = []
    if log_path not in committed:
        problems.append(f"{log_path} is not part of this commit")
    log = content(log_path).decode(errors="replace") if log_path in committed else ""
    for p in docs:
        h = hashlib.sha256(content(p)).hexdigest()
        if not any(h in row and p in row for row in log.splitlines()):
            problems.append(f"{p}: no review record for this content (sha256 {h[:12]}...)")
        for ext in cfg["companions"].get(Path(p).suffix, []):
            comp = str(Path(p).with_suffix(ext))
            if comp not in committed:
                problems.append(f"{p}: {comp} is not part of this commit (build it)")
    if problems:
        reason = ("Commit blocked by the user's standing orchestration policy (skill orchestrator-doc-review): "
                  "a reader-facing document written or edited by an agent must be reviewed by the orchestrator "
                  "before it is committed. Follow the skill's review procedure for each document, then record it "
                  "with `python3 .claude/doc-review/review_mark.py <doc> --summary \"<what was adjusted>\"` and "
                  f"stage {log_path} in the same commit. Do not work around this check. Problems: "
                  + "; ".join(problems))
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": reason}}, ensure_ascii=False))


if __name__ == "__main__":
    main()
