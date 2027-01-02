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
import time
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
    m = re.search(
        r"^POST BODY:\s*\n+(.*?)(?:\n\s*<<<POST_END>>>|\n\s*TAGS:|\Z)",
        raw,
        re.M | re.I | re.S,
    )
    if m:
        body = re.sub(r"\n*---\s*$", "", m.group(1)).strip()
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
        "Do not invent a specific person, date, conversation, or event to satisfy the feedback; generalize or cut the claim.",
        "Output the same format, no extra commentary.",
    ])
    return prompt + "\n".join(lines)


SLOP_PATTERNS = Path(os.environ.get(
    "SLOP_PATTERNS",
    "/home/aishee/.hermes/skills/communication/ai-slop-detector/references/patterns.md",
))

DRAFT_MODEL = os.environ.get("BLOG_DRAFT_MODEL") or None
DRAFT_PROVIDER = os.environ.get("BLOG_DRAFT_PROVIDER") or None
REVIEW_MODEL = os.environ.get("BLOG_REVIEW_MODEL") or None
REVIEW_PROVIDER = os.environ.get("BLOG_REVIEW_PROVIDER") or None

MAX_FULL_CANDIDATES = int(os.environ.get("BLOG_MAX_FULL_CANDIDATES", "3"))
MAX_SHORT_CANDIDATES = int(os.environ.get("BLOG_MAX_SHORT_CANDIDATES", "2"))
MAX_LLM_CALLS = int(os.environ.get("BLOG_MAX_LLM_CALLS", "14"))
TIME_BUDGET_SEC = int(os.environ.get("BLOG_TIME_BUDGET_SEC", "900"))

_LLMCALLS = 0
_DEADLINE = time.time() + TIME_BUDGET_SEC


def load_slop_catalog() -> str:
    if not SLOP_PATTERNS.is_file():
        raise FileNotFoundError(f"120-pattern catalog not found: {SLOP_PATTERNS}")
    return SLOP_PATTERNS.read_text(encoding="utf-8")


def build_review_prompt(body: str, catalog: str, title: str = "", excerpt: str = "") -> str:
    return f"""You are reviewing a personal-blog draft against the full 120-pattern AI-slop catalog. Use the catalog below in full. Do not rewrite. Judge only.

=== VOICE AND KEEP RULES ===
- Zero em dashes (U+2014) in the body. Any em dash is a hard rewrite.
- Do not use "there's a particular kind of" or "there is a particular kind of".
- A thesis line is allowed only when the post earns it; not every post.
- Keep sideways self-deprecation and first-person admissions of uncertainty.
- This is a personal markdown blog. Markdown, headings, and occasional bold are allowed; do not flag platform formatting.
- A word is a problem only when it is decorative. Do not replace a real fact with a vaguer one.
- Do not flag quoted material, defined technical terms, or concrete personal detail.
- The excerpt is the public summary. A series tic in the excerpt counts as a series tic.

=== DECISION RULE ===
One isolated hit is minor. Recommend rewrite only when:
- a paragraph contains at least two catalog hits, or
- there is a hard-rule violation (em dash, placeholder text, fabricated specifics, assistant opener, or a claim that cannot be true), or
- the draft is fully portable to another post, or
- it contains a fabricated specific (an invented person, date, conversation, or event presented as fact).
If you recommend rewrite, list the findings that would change the reading, grouped by family. If pass, findings can be empty or only minor notes.

=== CATALOG ===
{catalog}

=== DRAFT ===
Title: {title}
Excerpt: {excerpt}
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


def llm_call(
    purpose: str,
    prompt: str,
    model: str | None = None,
    provider: str | None = None,
    timeout_sec: int = 300,
) -> str:
    global _LLMCALLS
    _LLMCALLS += 1
    if _LLMCALLS > MAX_LLM_CALLS:
        raise RuntimeError(f"LLM call budget exceeded ({MAX_LLM_CALLS})")
    if time.time() > _DEADLINE:
        raise RuntimeError("time budget exceeded")
    t0 = time.time()
    out = llm_client.run_hermes_chat(
        prompt,
        role="composer",
        model=model,
        provider=provider,
        timeout_sec=timeout_sec,
    )
    dt = time.time() - t0
    print(
        f"LLMCALL purpose={purpose} model={model or 'default'} provider={provider or 'default'} "
        f"out_chars={len(out)} sec={dt:.1f} call={_LLMCALLS}",
        file=sys.stderr,
    )
    return out


def compose_once(prompt: str, mode: str, constraints: list[str] | None) -> str:
    extra = []
    if mode == "short":
        extra.append(
            "FORM: short note, 150-300 words. One observation, one concrete detail, "
            "plain close. No headings, no lists, no bold closer."
        )
    if constraints:
        extra.append("PREVIOUS ATTEMPTS WERE REJECTED:\n- " + "\n- ".join(constraints))
        extra.append(
            "Choose a different structural approach: different opening, different ending, "
            "no retrospective turn, no bold closer. Do not reuse the rejected structure."
        )
    if extra:
        prompt = prompt + "\n\n" + "\n\n".join(extra)
    return llm_call("compose-" + mode, prompt, model=DRAFT_MODEL, provider=DRAFT_PROVIDER)


def revise_once(
    prompt: str,
    reasons: list[str],
    label: str,
    mode: str,
    constraints: list[str] | None,
) -> str:
    full = _revise_prompt(prompt, reasons, label)
    extra = []
    if mode == "short":
        extra.append(
            "FORM: short note, 150-300 words. One observation, one concrete detail, "
            "plain close. No headings, no lists, no bold closer."
        )
    if constraints:
        extra.append("PREVIOUS ATTEMPTS WERE REJECTED:\n- " + "\n- ".join(constraints))
    if extra:
        full += "\n\n" + "\n\n".join(extra)
    return llm_call("revise-" + label, full, model=DRAFT_MODEL, provider=DRAFT_PROVIDER)


def review_slop(body: str, title: str = "", excerpt: str = "") -> dict:
    catalog = load_slop_catalog()
    prompt = build_review_prompt(body, catalog, title, excerpt)
    raw = llm_call(
        "review",
        prompt,
        model=REVIEW_MODEL,
        provider=REVIEW_PROVIDER,
        timeout_sec=300,
    )
    return parse_review(raw)


def try_candidate(
    prompt: str,
    recent: list[str],
    mode: str,
    constraints: list[str] | None,
    label: str,
) -> tuple[dict | None, str, str]:
    try:
        raw = compose_once(prompt, mode, constraints)
    except RuntimeError as e:
        return None, "", f"{label}: compose failed ({e})"
    parsed = parse_output(raw)
    if not parsed["body"]:
        return None, "", f"{label}: empty body"

    reasons = style_lint.lint(parsed["body"], recent)
    if reasons:
        try:
            raw = revise_once(prompt, reasons, "STYLE LINT", mode, constraints)
        except RuntimeError as e:
            return None, "", f"{label}: lint revise failed ({e})"
        parsed = parse_output(raw)
        if not parsed["body"]:
            return None, "", f"{label}: empty body after lint revise"
        reasons = style_lint.lint(parsed["body"], recent)
        if reasons:
            return None, "", f"{label}: LINT {'; '.join(reasons)}"

    try:
        review = review_slop(parsed["body"], parsed["title"], parsed["excerpt"])
    except RuntimeError as e:
        return None, "", f"{label}: review failed ({e})"
    if review["verdict"] == "error":
        return None, "", f"{label}: review parse error"
    if review["verdict"] == "pass":
        return parsed, raw, ""

    findings = review["findings"] or ["The 120-pattern review flagged this draft."]
    try:
        raw = revise_once(prompt, findings, "120-PATTERN REVIEW", mode, constraints)
    except RuntimeError as e:
        return None, "", f"{label}: review revise failed ({e})"
    parsed = parse_output(raw)
    if not parsed["body"]:
        return None, "", f"{label}: empty body after review revise"
    reasons = style_lint.lint(parsed["body"], recent)
    if reasons:
        return None, "", f"{label}: LINT after review revise {'; '.join(reasons)}"
    try:
        review2 = review_slop(parsed["body"], parsed["title"], parsed["excerpt"])
    except RuntimeError as e:
        return None, "", f"{label}: re-review failed ({e})"
    if review2["verdict"] != "pass":
        return None, "", f"{label}: review after rewrite {'; '.join(review2['findings'])}"
    return parsed, raw, ""


def budget_exhausted() -> bool:
    return time.time() > _DEADLINE or _LLMCALLS >= MAX_LLM_CALLS


def main() -> None:
    global _DEADLINE
    _DEADLINE = time.time() + TIME_BUDGET_SEC
    voice = load_voice()
    fewshot_count = int(os.environ.get("BLOG_FEWSHOT_COUNT", "3"))
    fewshot = load_fewshot(fewshot_count)
    topics = load_topics()
    prompt = build_prompt(voice, fewshot, topics)
    recent = load_recent_bodies(4)

    started = time.time()
    full_constraints: list[str] = []
    short_constraints: list[str] = []
    draft_raw = ""
    draft_label = ""
    last_reason = ""

    stopped = False
    for i in range(MAX_FULL_CANDIDATES):
        label = f"full-{i+1}"
        constraints = full_constraints if i > 0 else None
        parsed, raw, reason = try_candidate(prompt, recent, "essay", constraints, label)
        if parsed:
            draft_raw = raw
            draft_label = label
            break
        last_reason = reason
        print(f"CANDIDATE {label} REJECTED: {reason}", file=sys.stderr)
        full_constraints.append(f"{label}: {reason}"[:400])
        if budget_exhausted():
            stopped = True
            print("BUDGET_EXHAUSTED", file=sys.stderr)
            break

    if not draft_raw and not stopped:
        for i in range(MAX_SHORT_CANDIDATES):
            label = f"short-{i+1}"
            constraints = short_constraints if i > 0 else None
            parsed, raw, reason = try_candidate(prompt, recent, "short", constraints, label)
            if parsed:
                draft_raw = raw
                draft_label = label
                break
            last_reason = reason
            print(f"CANDIDATE {label} REJECTED: {reason}", file=sys.stderr)
            short_constraints.append(f"{label}: {reason}"[:400])

    if not draft_raw:
        print("NO_CANDIDATE_PASSED", file=sys.stderr)
        print(f"LAST_REASON: {last_reason}", file=sys.stderr)
        print(f"CALLS: {_LLMCALLS} SECONDS: {time.time() - started:.1f}", file=sys.stderr)
        sys.exit(2)

    print(
        f"PUBLISHING {draft_label} calls={_LLMCALLS} seconds={time.time() - started:.1f}",
        file=sys.stderr,
    )
    print(draft_raw)


if __name__ == "__main__":
    main()
