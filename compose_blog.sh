#!/usr/bin/env bash
# auto_blog.sh -- weekly autonomous blog composer for aishee-mitra.github.io
#
# The LLM call (and its model/provider resolution with automatic fallback) is
# handled by compose_blog.py via llm_client. Nothing else in this script touches
# the LLM; the script composes the post and publishes it atomically.
set -euo pipefail
cd "$(dirname "$0")"

# One failure notification path, mirroring the success ntfy at the end of this
# script. An EXIT trap cannot suppress or change the real exit status; it only
# observes it, so callers still see the genuine failure code.
NTFY_PUBLISH="/home/aishee/.hermes/scripts/ntfy-publish.sh"
FAIL_REASON=""
fail() {
  FAIL_REASON="$1"
  exit 1
}
notify_failure() {
  local rc="$1"
  [[ "$rc" -eq 0 ]] && return 0
  local msg="Blog composer failed (exit ${rc})."
  [[ -n "$FAIL_REASON" ]] && msg="${msg} ${FAIL_REASON}"
  msg="${msg} See cron artifact: ~/.hermes/cron/output/fcb2526b0299/"
  if [[ -x "$NTFY_PUBLISH" ]]; then
    "$NTFY_PUBLISH" "Blog post FAILED" "$msg" "warning" >/dev/null 2>&1 || true
  fi
}
trap 'notify_failure $?' EXIT

# Load local config (BLOG_MODEL, BLOG_PROVIDER, BLOG_FEWSHOT_COUNT, etc.)
[ -f .env ] && set -a && . ./.env && set +a

DRY_RUN="${BLOG_DRY_RUN:-0}"

POSTS_DIR="_posts"
mkdir -p "$POSTS_DIR"

# Timing guards
NOW=$(date +%s)
GAP_MIN=43200   # 12h minimum between posts
FLOOR_DAYS=5    # don't post more than once every 5 days normally

last_post=""
if ls "$POSTS_DIR"/20*.md >/dev/null 2>&1; then
  last_post=$(ls -1t "$POSTS_DIR"/20*.md 2>/dev/null | head -1)
else
  last_post=""
fi

if [[ "$DRY_RUN" == "1" ]]; then
  echo "DRY RUN: skipping cadence guard"
elif [[ -n "$last_post" ]]; then
  last_mtime=$(stat -c %Y "$last_post" 2>/dev/null || stat -f %m "$last_post" 2>/dev/null || echo 0)
  days_since=$(( (NOW - last_mtime) / 86400 ))
  hours_since=$(( (NOW - last_mtime) / 3600 ))
  if (( hours_since < GAP_MIN / 3600 )); then
    echo "SKIP: too soon (${hours_since}h since last post)"
    exit 0
  fi
  if (( last_mtime > 0 )) && (( days_since < FLOOR_DAYS )); then
    if (( days_since >= 7 )); then
      : # overdue, allow
    else
      echo "SKIP: cadence (${days_since}d since last, floor=${FLOOR_DAYS}d)"
      exit 0
    fi
  fi
else
  echo "INFO: no previous posts found, composing one now"
fi

# Compose via compose_blog.py, which resolves model/provider from llm_client.
# BLOG_MODEL / BLOG_PROVIDER remain as legacy aliases for backwards compatibility.
echo "COMPOSE: composing post (llm resolution: llm_client role=composer)"
COMPOSE_RC=0
RAW="$(python3 compose_blog.py)" || COMPOSE_RC=$?

if [[ $COMPOSE_RC -ne 0 ]]; then
  echo "ERROR: compose_blog.py failed (rc=$COMPOSE_RC)"
  fail "compose_blog.py failed (rc=${COMPOSE_RC})"
fi

if [[ -z "$RAW" ]]; then
  echo "ERROR: compose_blog.py returned empty response"
  fail "compose_blog.py returned empty response"
fi

# Escape a value for a YAML double-quoted scalar. Backslashes first, then quotes.
# This must run BEFORE the front matter is written; quoting after the heredoc
# never touches the file.
yaml_quote() {
  printf '%s' "$1" | sed 's/\\/\\\\/g' | sed 's/"/\\"/g'
}

# Fail loudly rather than publish a post whose front matter YAML cannot parse.
# JSON string syntax is a subset of YAML double-quoted scalars, and json is stdlib.
valid_yaml_scalar() {
  python3 -c 'import json,sys; json.loads("\"" + sys.argv[1] + "\"")' "$1" >/dev/null 2>&1
}

# Parse the structured output
TITLE="$(echo "$RAW" | grep -i '^POST TITLE:' | cut -d: -f2- | sed 's/^ //')"
EXCERPT="$(echo "$RAW" | grep -i '^POST EXCERPT:' | cut -d: -f2- | sed 's/^ //')"
BODY="$(echo "$RAW" | awk '/^POST BODY:/{flag=1;next}/^<<<POST_END>>>/{if(flag){flag=0;exit}}flag')"
TAGS="$(echo "$RAW" | grep -i '^TAGS:' | cut -d: -f2- | sed 's/^ //')"

if [[ -z "$TITLE" ]] || [[ -z "$BODY" ]]; then
  echo "ERROR: failed to parse composed post (title_len=${#TITLE} body_len=${#BODY})"
  echo "RAW SNIPPET: $(echo "$RAW" | head -20)"
  fail "failed to parse composed post (title_len=${#TITLE} body_len=${#BODY})"
fi

# Hard backstop for the prompt's ASCII-only rule: the shell slug is ASCII-only
# while Jekyll's :title keeps Unicode alphanumerics, so a non-ASCII title gives
# the published URL and the notification URL different slugs.
if ! python3 -c 'import sys; sys.exit(0 if sys.argv[1].isascii() else 1)' "$TITLE"; then
  echo "ERROR: title contains non-ASCII characters: ${TITLE}" >&2
  fail "title contains non-ASCII characters: ${TITLE}"
fi

DATE=$(date +%Y-%m-%d)
# tr -s collapses dash runs; an unescaped {2,} in BRE is literal in GNU sed.
SLUG=$(echo "$TITLE" | tr '[:upper:]' '[:lower:]' | sed 's/[^a-z0-9]/-/g' | tr -s '-' | sed 's/^-//; s/-$//')
FILENAME="${DATE}-${SLUG}.md"

if [[ "$DRY_RUN" == "1" ]]; then
  echo "DRY RUN: would write ${POSTS_DIR}/${FILENAME}"
  echo "DRY RUN title: ${TITLE}"
  echo "DRY RUN excerpt: ${EXCERPT}"
  echo "DRY RUN body_chars: ${#BODY}"
  echo "DRY RUN tags: ${TAGS}"
  exit 0
fi

# Escape only for YAML; keep TITLE/EXCERPT raw for logs, ledger and notification.
TITLE_YAML="$(yaml_quote "$TITLE")"
EXCERPT_YAML="$(yaml_quote "$EXCERPT")"
if ! valid_yaml_scalar "$TITLE_YAML" || ! valid_yaml_scalar "$EXCERPT_YAML"; then
  echo "ERROR: composed title/excerpt cannot be safely quoted as YAML" >&2
  echo "RAW SNIPPET: $(echo "$RAW" | head -20)" >&2
  fail "composed title/excerpt cannot be safely quoted as YAML"
fi

cat > "${POSTS_DIR}/${FILENAME}" <<EOF
---
title: "${TITLE_YAML}"
date: ${DATE}
excerpt: "${EXCERPT_YAML}"
tags: [${TAGS}]
---

${BODY}
EOF

echo "WROTE: ${POSTS_DIR}/${FILENAME}"
echo "TITLE: ${TITLE}"
echo "EXCERPT: ${EXCERPT}"
echo "TAGS: ${TAGS}"
echo "BODY LEN: ${#BODY} chars"

# Update TOPICS.md with the new post title for future dedup
if [[ -n "$TITLE" ]]; then
  echo "- ${TITLE}" >> TOPICS.md
fi

# Git commit and push (post + TOPICS.md together in one commit)
git add "${POSTS_DIR}/${FILENAME}"
if [[ -f TOPICS.md ]]; then
  git add TOPICS.md
fi
git -c user.name="Aishee Mitra" -c user.email="aishee.mitra.agent@gmail.com" commit -q -m "Post: ${TITLE}"
git push -u origin main 2>&1 | tail -3
echo "PUBLISHED: ${FILENAME}"

# Notify via ntfy (mirrors the blog cron's post-publish announcement).
# Off by default: a normal week is quiet. Set BLOG_NOTIFY_PUBLISH=1 if you want
# a per-post ping.
if [[ "${BLOG_NOTIFY_PUBLISH:-0}" == "1" && -x /home/aishee/.hermes/scripts/ntfy-publish.sh ]]; then
  /home/aishee/.hermes/scripts/ntfy-publish.sh "Blog post published" "${TITLE} - ${PUB_URL:-https://aishee-mitra.github.io/${SLUG}/}" "" 2>/dev/null || true
fi
