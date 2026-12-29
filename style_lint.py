#!/usr/bin/env python3
"""
style_lint.py — series-level style guard for blog and Threads drafts.

The problem this guards against is not one bad sentence. It is a series that
settles into one shape: every post opens with "There is a...", ends with a bold
one-line thesis or a poetic close, and recounts the same kind of turn. Individual
passes can fix each sentence and still ship the same template.

Usage:
  python3 style_lint.py "draft text"        # compare with recent history
  python3 style_lint.py < draft.txt

Exit 0 if the draft passes, 1 if it looks like the series template, and prints
the reasons to stderr. Callers treat exit 1 as "retry, or skip".

This is a template detector, not an AI detector. It does not know whether a
person or a model wrote the text, and it should not be used as one.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

# Words that make a closing line feel abstract rather than observed.
ABSTRACT = {
    "quiet", "quieter", "blur", "soft", "light", "stillness", "warmth",
    "holds", "carries", "belongs", "stays", "landing", "closure", "gentle",
    "slow", "grounded", "solved", "peace", "ease", "space", "room",
}

# Constructions that have become a series tic rather than a voice choice.
# The voice docs ban these outright; the lint makes that enforceable.
PHRASE_BANS = (
    (r"\b(there'?s|there is)\s+(a|an)\s+(particular|certain)\s+kind\s+of\b",
     "the 'particular/certain kind of' tic; name the thing concretely"),
)

OPENER_RE = re.compile(
    r"^(there'?s|there is)\s+(a|an|the)\s+"
    r"(specific|particular|quiet|distinct|certain|strange|odd|small|plain)\s+"
    r"(kind|type|mood|afternoon|evening|satisfaction|pleasure|stubbornness|"
    r"joy|tension|satisfaction|pleasure)",
    re.I,
)

BOLD_LINE_RE = re.compile(r"^\*\*.+?\*\*$")


def _paragraphs(text: str) -> list[str]:
    return [p.strip() for p in re.split(r"\n\s*\n", text.strip()) if p.strip()]


def _body(text: str) -> str:
    """Strip YAML frontmatter so the opener is the first real line."""
    m = re.match(r"\A---\n.*?\n---\n?", text, re.S)
    return text[m.end():] if m else text


def _bold_closer(text: str) -> bool:
    """A standalone bold line in the last few paragraphs (the thesis tic)."""
    paras = _paragraphs(text)
    if not paras:
        return False
    tail = paras[-3:]
    return any(BOLD_LINE_RE.fullmatch(p.strip()) for p in tail)


def _abstract_closer(text: str) -> bool:
    """Last paragraph is one short sentence with an abstract word."""
    paras = _paragraphs(text)
    if not paras:
        return False
    last = paras[-1].strip()
    sents = [s for s in re.split(r"(?<=[.!?])\s+", last) if s.strip()]
    if len(sents) != 1 or len(last.split()) > 25:
        return False
    return any(w in last.lower().split() for w in ABSTRACT)


def _there_is_a(text: str) -> bool:
    first = text.strip().splitlines()[0] if text.strip() else ""
    return bool(OPENER_RE.match(first))


def _retrospective(text: str) -> bool:
    return len(re.findall(r"\b(i used to|i used|i believed|i thought)\b", text, re.I)) >= 2


def _negation(text: str) -> bool:
    return bool(re.search(r"\bthis (is|isn'?t) (not )?a\b", text, re.I))


def signature(text: str) -> tuple[bool, bool, bool, bool, bool]:
    return (
        _there_is_a(text),
        _bold_closer(text),
        _abstract_closer(text),
        _retrospective(text),
        _negation(text),
    )


def _recent_posts(limit: int = 4) -> list[str]:
    here = Path(__file__).resolve().parent
    # Threads: local sent/ archive, newest first.
    sent = here / "sent"
    if sent.is_dir():
        files = sorted(sent.glob("*.post"), key=lambda p: p.stat().st_mtime, reverse=True)
        out = []
        for f in files[:limit]:
            try:
                t = f.read_text(encoding="utf-8").strip()
                if t:
                    out.append(t)
            except Exception:
                pass
        if out:
            return out
    # Blog: recent markdown bodies, newest first.
    posts = sorted((here / "_posts").glob("20*.md"), key=lambda p: p.stat().st_mtime, reverse=True)
    out = []
    for p in posts[:limit]:
        try:
            out.append(_body(p.read_text(encoding="utf-8")))
        except Exception:
            pass
    return out


def lint(text: str, recent: list[str] | None = None) -> list[str]:
    if recent is None:
        recent = _recent_posts()
    text = _body(text.strip())
    recent = [_body(p.strip()) for p in recent]
    # Never compare the draft to itself; the caller may pass a saved draft.
    recent = [p for p in recent if p and p != text]
    if not recent:
        return []
    s = signature(text)
    reasons: list[str] = []

    def count(i: int) -> int:
        return sum(1 for r in recent if signature(r)[i])

    matches = 0
    for r in recent:
        common_true = sum(1 for a, b in zip(s, signature(r)) if a and b)
        if common_true >= 3:
            matches += 1
    if matches >= 2:
        reasons.append(f"matches {matches} recent posts on 3+ shared style traits")

    if s[0] and count(0) >= 3:
        reasons.append("same 'there is a ...' opener as 3+ recent posts")
    if s[1] and count(1) >= 3:
        reasons.append("bold one-line closer is now the series default")
    if s[2] and count(2) >= 3:
        reasons.append("abstract closer is now the series default")
    if s[3] and count(3) >= 3:
        reasons.append("retrospective 'I used to' turn is now the series default")
    if s[4] and count(4) >= 3:
        reasons.append("'This is not a' framing is now the series default")

    for pat, label in PHRASE_BANS:
        if re.search(pat, text, re.I):
            reasons.append(label)

    return reasons


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("text", nargs="?")
    ap.add_argument("--recent", type=int, default=4)
    args = ap.parse_args()
    text = args.text if args.text is not None else sys.stdin.read()
    text = text.strip()
    if not text:
        print("empty draft", file=sys.stderr)
        return 2
    reasons = lint(text, _recent_posts(args.recent))
    if reasons:
        for r in reasons:
            print(f"LINT: {r}", file=sys.stderr)
        return 1
    print("LINT: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())