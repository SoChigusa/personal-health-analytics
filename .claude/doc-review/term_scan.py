#!/usr/bin/env python3
"""List terminology candidates in a reader-facing document (.tex, .md, .txt, ...).

    python3 term_scan.py <doc> [--all]

A review aid for the orchestrator, not a verdict.  Sections:
  1. watch-list words: workflow/process words that leak from agent reports (plus "watch" in the repo config);
  2. Latin-script words in body text of a CJK document, or code-like tokens (snake_case, camelCase,
     file names) in the prose of any document;
  3. acronyms, flagged when no definition marker is near the first use;
  4. file names and identifiers outside an appendix.
For each candidate decide: standard term (keep), define at first use, or rephrase.
"""
from __future__ import annotations

import re
import sys
from collections import OrderedDict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    from common import load_config, repo_root
except Exception:  # running outside a configured repository
    load_config = repo_root = None

WATCH = [
    # Japanese workflow words that tend to leak into reader-facing text
    "反復", "イテレーション", "オーケストレーター", "査読", "トラック", "監査", "対照", "窓", "陽性", "通過", "受理",
    "代表", "生の", "必要部分系", "小基底", "大基底", "有限基底", "局所解", "パイプライン", "ハーネス", "タスク",
    # English workflow / code words used with private meanings
    "iteration", "orchestrator", "agent", "track", "seed", "gate", "audit", "window", "replay", "collapse",
    "witness", "certificate", "certified", "canonical", "envelope", "spectator", "pipeline", "harness", "sweep",
    "baseline", "sanity", "smoke", "TODO", "FIXME",
]
MARKERS = ("以下", "と呼ぶ", "と定義", "を表す", "とする", "と書く", "（", "(", "called", "denote", "define",
           "refer to", "hereafter", "i.e.", "stands for", "short for")
COMMON_LATIN = set("""a an the of in on at to for from by with as is are be or and not this that we it its
et al vs via e g i""".split())


def strip(line: str, tex: bool) -> str:
    if tex:
        line = re.sub(r"(?<!\\)%.*$", "", line)
        line = re.sub(r"\$[^$]*\$", " ", line)
        line = re.sub(r"\\(?:begin|end)\{[^}]*\}(?:\[[^\]]*\])?(?:\{[^}]*\})?", " ", line)
        line = re.sub(r"\\(?:label|ref|eqref|cref|cite\w*|file|nolinkurl|includegraphics|href|url)\*?(?:\[[^\]]*\])?\{[^}]*\}", " ", line)
        line = re.sub(r"\\[A-Za-z@]+\*?(\[[^\]]*\])?", " ", line)
    else:
        line = re.sub(r"\$[^$]*\$", " ", line)
        line = re.sub(r"\]\([^)]*\)", "]", line)          # markdown link targets
        line = re.sub(r"<[^>]+>", " ", line)              # html tags
    return line


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    path = Path(sys.argv[1])
    show_all = "--all" in sys.argv
    watch = list(WATCH)
    if load_config:
        try:
            watch += load_config(repo_root(path.resolve().parent)).get("watch", [])
        except Exception:
            pass
    tex = path.suffix == ".tex"
    text = path.read_text(encoding="utf-8").splitlines()
    start = next((i for i, l in enumerate(text) if r"\begin{document}" in l), 0) if tex else 0
    appendix = next((i for i, l in enumerate(text)
                     if (r"\appendix" in l if tex else re.match(r"#+\s*(appendix|付録)", l, re.I))), len(text))
    body, skip = [], False
    for i, raw in enumerate(text[start:], start=start + 1):
        opens = re.search(r"\\begin\{(equation|align|gather|multline|eqnarray|verbatim|lstlisting)\*?\}", raw) if tex \
            else raw.lstrip().startswith(("```", "~~~"))
        if not tex and opens:
            skip = not skip
            continue
        if tex and (opens or (re.search(r"\\\[", raw) and not re.search(r"\\\]", raw))):
            skip = True
        if not skip:
            body.append((i, re.sub(r"\\\[.*?\\\]|\\\(.*?\\\)", " ", raw) if tex else raw))
        if tex and re.search(r"\\end\{(equation|align|gather|multline|eqnarray|verbatim|lstlisting)\*?\}|\\\]", raw):
            skip = False
    plain = [(i, strip(l, tex)) for i, l in body]
    cjk = sum(len(re.findall(r"[\u3040-\u30ff\u4e00-\u9fff]", l)) for _, l in plain)
    latin = sum(len(re.findall(r"[A-Za-z]", l)) for _, l in plain)
    is_cjk = cjk > latin * 0.3

    print(f"# terminology candidates: {path} (body from line {start + 1}, appendix from {appendix + 1})\n")
    print("## 1. watch-list words (count, first line)")
    for w in watch:
        rx = re.compile(re.escape(w) if re.search(r"[^\x00-\x7f]", w) else r"\b" + re.escape(w) + r"\w*", re.I)
        hits = [i for i, l in plain if rx.search(re.sub(r"`[^`]*`", " ", l))]
        if hits:
            print(f"- {w}: {len(hits)} (first {hits[0]})")

    print("\n## 2. " + ("Latin-script words in body text" if is_cjk else "code-like tokens in prose"))
    seen: OrderedDict[str, list[int]] = OrderedDict()
    for i, l in plain:
        if i > appendix and not show_all:
            continue
        if is_cjk:
            toks = re.findall(r"[A-Za-z][A-Za-z\-]{2,}", re.sub(r"`[^`]*`", " ", l))
            toks = [t for t in toks if t.lower() not in COMMON_LATIN]
        else:
            toks = re.findall(r"`[^`]+`|\b[a-z]+_[a-z0-9_]+\b|\b[a-z]+[A-Z]\w*\b", l)
        for t in toks:
            seen.setdefault(t, []).append(i)
    for t, ls in seen.items():
        print(f"- {t}: {len(ls)} (first {ls[0]})")

    print("\n## 3. acronyms: first use, flagged when no definition marker is nearby")
    acr: OrderedDict[str, int] = OrderedDict()
    for i, l in plain:
        for t in re.findall(r"\b[A-Z][A-Z0-9]{1,}[a-z]?\b", re.sub(r"`[^`]*`", " ", l)):
            acr.setdefault(t, i)
    for t, i in acr.items():
        near = " ".join(text[max(0, i - 2): i + 1])
        flag = "" if any(m in near for m in MARKERS) else "  <- no definition marker nearby"
        print(f"- {t}: first {i}{flag}")

    print("\n## 4. file names and identifiers outside the appendix")
    for i, raw in body:
        if i > appendix:
            break
        l = re.sub(r"\$[^$]*\$", " ", raw)
        l = re.sub(r"\\(?:label|ref|eqref|cref|autoref|cite\w*|input|include|includegraphics)\*?(?:\[[^\]]*\])?\{[^}]*\}", " ", l)
        for m in re.findall(r"\\file\{[^}]*\}|\\nolinkurl\{[^}]*\}|\b[\w\-/]+\.(?:py|csv|json|ipynb|sh|txt|npz|h5|log)\b"
                            r"|\b[a-z]+_[a-z0-9_]+\b", l):
            print(f"- line {i}: {m}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
