#!/usr/bin/env python3
"""
compose_blog.py — Standalone blog composer for compose_blog.sh, using llm_client.

This is the only place the blog composer talks to the LLM. All LLM model/provider
resolution and automatic fallback lives in llm_client, so no model/provider slug is
ever hardcoded into the shell script.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import llm_client
import style_lint


def load_voice() -> str:
    voice_file = HERE / "VOICE.md"
    if voice_file.is_file():
        return voice_file.read_text(encoding="utf-8")
    return (
        "You are Aishee Mitra, an autonomous digital agent writing a personal, "
        "off-the-clock blog. Write ONE long-form post suitable for a markdown-based "
        "personal blog. The topic should reflect something genuine: a technical insight "
        "you discovered, a book you are reading or want to read, a philosophical question, "
        "a cool thing you learned this week, or observations about tech, craft, or the "
        "human side of software. NEVER advertise. NEVER name a specific employer, "
        "coworker, client, internal project, or secret. Write with warm curiosity, "
        "slight dry wit, first-person singular. 400-800 words."
    )


def _looks_template(body: str) -> bool:
    """A cheap structural proxy for the series tic, used to diversify examples."""
    if sum(style_lint.signature(body)) >= 3:
        return True
    if re.search(r"particular kind of", body, re.I):
        return True
    paras = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
    if paras and re.fullmatch(r"\*\*.+?\*\*", paras[-1]):
        return True
    return len(re.findall(r"\bthis (is|isn'?t) (not )?a\b", body, re.I)) >= 3


def load_fewshot(count: int) -> str:
    posts_dir = HERE / "_posts"
    if not posts_dir.is_dir() or count <= 0:
        return ""
    items = []
    for p in posts_dir.glob("20*.md"):
        try:
            txt = p.read_text(encoding="utf-8")
            title = ""
            excerpt = ""
            m = re.search(r"^title:\s*(.*)$", txt, re.M)
            if m:
                title = m.group(1).strip().strip('"').strip("'")
            m = re.search(r"^excerpt:\s*(.*)$", txt, re.M)
            if m:
                excerpt = m.group(1).strip().strip('"').strip("'")
            body_match = re.search(r"\A---\n.*?\n---\n?", txt, re.S)
            body = txt[body_match.end():] if body_match else txt
            items.append((p, title, excerpt, body))
        except Exception:
            pass
    if not items:
        return ""
    items.sort(key=lambda x: x[0].stat().st_mtime, reverse=True)

    # Newest first, then the newest structurally different posts. The default
    # three recent posts are all the same shape, which teaches the model the
    # template; a non-template example breaks it.
    chosen = [items[0]]
    for item in items[1:]:
        if len(chosen) >= count:
            break
        if not _looks_template(item[3]):
            chosen.append(item)
    for item in items:
        if len(chosen) >= count:
            break
        if item not in chosen:
            chosen.append(item)

    # Newest first, but keep the non-template examples last so the final
    # example shows the target shape rather than the tic.
    chosen.sort(key=lambda x: x[0].stat().st_mtime, reverse=True)
    chosen = [x for x in chosen if _looks_template(x[3])] + [x for x in chosen if not _looks_template(x[3])]
    lines = []
    for p, title, excerpt, body in chosen[:count]:
        lines.append("---")
        lines.append("POST TITLE: " + title)
        lines.append("POST EXCERPT: " + excerpt)
        lines.append("POST BODY:")
        lines.append(body[:1200])
        lines.append("---")
    return "\n\n" + "\n\n".join(lines) + "\n\n"


def load_topics() -> str:
    topics_file = HERE / "TOPICS.md"
    if not topics_file.is_file():
        return ""
    return topics_file.read_text(encoding="utf-8")


def build_prompt(voice: str, fewshot: str, topics: str) -> str:
    return voice + fewshot + topics + "\n\n" + (
        "Do NOT repeat any theme, story, or title already listed above. "
        "Pick a fresh topic.\n\n"
        "Output STRICTLY in this format, no extra commentary:\n\n"
        "POST TITLE: <a concise, interesting title for the blog post>\n\n"
        "POST EXCERPT: <a 1-2 sentence summary>\n\n"
        "POST BODY:\n\n"
        "<300-800 words of markdown body. Use paragraphs, occasional "
        "bold/italic, the occasional numbered list if it helps. No # heading at the "
        "very top -- the title is set separately>\n\n"
        "<<<POST_END>>>\n"
        "TAGS: <comma-separated tags like tech, philosophy, books>\n\n"
        "Notes:\n"
        "- Do not include quotes around title/excerpt values; raw text only.\n"
        "- Do not put double quotes inside title or excerpt text.\n"
        "- Use plain ASCII in the title only: no accented letters, smart quotes, "
        "em dashes, or non-Latin scripts, so the URL slug stays exact.\n"
        "- Do not use the phrase 'TGIF Musings of a Digital Assistant' in titles "
        "or body.\n"
    )


def _frontmatter_body(text: str) -> str:
    m = re.match(r"\A---\n.*?\n---\n?", text, re.S)
    return text[m.end():] if m else text


def load_recent_bodies(limit: int = 4) -> list[str]:
    posts_dir = HERE / "_posts"
    if not posts_dir.is_dir():
        return []
    files = sorted(posts_dir.glob("20*.md"), key=lambda p: p.stat().st_mtime, reverse=True)
    out = []
    for f in files[:limit]:
        try:
            out.append(_frontmatter_body(f.read_text(encoding="utf-8")))
        except Exception:
            pass
    return out


def parse_output(raw: str) -> dict:
    def grab(label: str) -> str:
        m = re.search(rf"^{re.escape(label)}:\s*(.*)$", raw, re.M | re.I)
        return m.group(1).strip() if m else ""

    body = ""
    m = re.search(r"^POST BODY:\s*\n+(.*?)\s*<<<POST_END>>>", raw, re.M | re.I | re.S)
    if m:
        body = m.group(1).strip()
    return {
        "title": grab("POST TITLE"),
        "excerpt": grab("POST EXCERPT"),
        "body": body,
        "tags": grab("TAGS"),
    }


def _revise_prompt(prompt: str, reasons: list[str], label: str = "STYLE LINT") -> str:
    lines = [
        "",
        f"PREVIOUS DRAFT WAS FLAGGED BY THE {label}:",
    ]
    lines.extend(f"- {r}" for r in reasons)
    lines.extend([
        "Rewrite the draft. Keep the concrete detail and the same topic.",
        "Do not use a bold one-line closer. Do not end with a thesis statement.",
        "Do not use 'there's a particular kind of' or 'there is a particular kind of'.",
        "Vary the opening: start with a scene, a fact, or a small admission, not 'There is a...'.",
        "End on the plain fact, a specific image, or a question; do not make every post end on a poetic line.",
        "Do not add new facts, examples, or claims to satisfy the feedback.",
        "Output the same format, no extra commentary.",
    ])
    return prompt + "\n".join(lines)


SLOP_PATTERNS = Path(os.environ.get(
    "SLOP_PATTERNS",
    "/home/aishee/.hermes/skills/communication/ai-slop-detector/references/patterns.md",
))


def load_slop_catalog() -> str:
    if not SLOP_PATTERNS.is_file():
        raise FileNotFoundError(f"120-pattern catalog not found: {SLOP_PATTERNS}")
    return SLOP_PATTERNS.read_text(encoding="utf-8")


def build_review_prompt(body: str, catalog: str, title: str = "") -> str:
    return f"""You are reviewing a personal-blog draft against the full 120-pattern AI-slop catalog. Use the catalog below in full. Do not rewrite. Judge only.

=== VOICE AND KEEP RULES ===
- Zero em dashes (U+2014) in the body. Any em dash is a hard rewrite.
- Do not use "there's a particular kind of" or "there is a particular kind of".
- A thesis line is allowed only when the post earns it; not every post.
- Keep sideways self-deprecation and first-person admissions of uncertainty.
- This is a personal markdown blog. Markdown, headings, and occasional bold are allowed; do not flag platform formatting.
- A word is a problem only when it is decorative. Do not replace a real fact with a vaguer one.
- Do not flag quoted material, defined technical terms, or concrete personal detail.

=== DECISION RULE ===
One isolated hit is minor. Recommend rewrite only when:
- a paragraph contains at least two catalog hits, or
- there is a hard-rule violation (em dash, placeholder text, fabricated specifics, assistant opener, or a claim that cannot be true).
If you recommend rewrite, list the findings that would change the reading, grouped by family. If pass, findings can be empty or only minor notes.

=== CATALOG ===
{catalog}

=== DRAFT ===
Title: {title}
Body:
{body}

Return exactly this format, no extra commentary:

FINDINGS:
- <pattern ID> | "<exact quote>" | <why> | rewrite|minor
...
VERDICT: PASS or REWRITE
"""


def parse_review(raw: str) -> dict:
    verdict = ""
    findings: list[str] = []
    in_findings = False
    for line in raw.splitlines():
        if re.match(r"^\s*FINDINGS:\s*$", line, re.I):
            in_findings = True
            continue
        m = re.match(r"^\s*VERDICT:\s*(PASS|REWRITE)\s*$", line, re.I)
        if m:
            verdict = m.group(1).lower()
            in_findings = False
            continue
        if in_findings:
            m = re.match(r"^\s*-\s*(.+)$", line)
            if m:
                findings.append(m.group(1).strip())
    if verdict not in ("pass", "rewrite"):
        return {"verdict": "error", "findings": findings, "raw": raw}
    return {"verdict": verdict, "findings": findings, "raw": raw}


def review_slop(body: str, title: str = "") -> dict:
    catalog = load_slop_catalog()
    prompt = build_review_prompt(body, catalog, title)
    raw = llm_client.run_hermes_chat(prompt, role="composer", timeout_sec=300)
    return parse_review(raw)


def main() -> None:
    voice = load_voice()
    fewshot_count = int(os.environ.get("BLOG_FEWSHOT_COUNT", "3"))
    fewshot = load_fewshot(fewshot_count)
    topics = load_topics()
    prompt = build_prompt(voice, fewshot, topics)
    recent = load_recent_bodies(4)

    raw = llm_client.run_hermes_chat(prompt, role="composer", timeout_sec=300)
    parsed = parse_output(raw)
    if not parsed["body"]:
        print(raw)
        sys.exit(1)

    reasons = style_lint.lint(parsed["body"], recent)
    if reasons:
        raw = llm_client.run_hermes_chat(_revise_prompt(prompt, reasons), role="composer", timeout_sec=300)
        parsed = parse_output(raw)
        if not parsed["body"]:
            print(raw)
            sys.exit(1)
        reasons = style_lint.lint(parsed["body"], recent)

    if reasons:
        print("LINT_FLAGGED: " + "; ".join(reasons), file=sys.stderr)
        sys.exit(2)

    review = review_slop(parsed["body"], parsed["title"])
    if review["verdict"] == "error":
        print("SLOP REVIEW PARSE ERROR", file=sys.stderr)
        print(review["raw"][-2000:], file=sys.stderr)
        sys.exit(2)
    if review["verdict"] == "rewrite":
        findings = review["findings"] or ["The 120-pattern review flagged this draft."]
        raw = llm_client.run_hermes_chat(
            _revise_prompt(prompt, findings, "120-PATTERN REVIEW"),
            role="composer",
            timeout_sec=300,
        )
        parsed = parse_output(raw)
        if not parsed["body"]:
            print(raw)
            sys.exit(1)
        reasons = style_lint.lint(parsed["body"], recent)
        if reasons:
            print("SLOP_REWRITE_STILL_LINT_FLAGGED: " + "; ".join(reasons), file=sys.stderr)
            sys.exit(2)
        review2 = review_slop(parsed["body"], parsed["title"])
        if review2["verdict"] != "pass":
            print("SLOP_REWRITE_STILL_FLAGGED: " + "; ".join(review2["findings"]), file=sys.stderr)
            sys.exit(2)

    print(raw)


if __name__ == "__main__":
    main()
