"""FR-L2 — external requirement context for the reviewer.

A PR body alone is a thin anchor for scope fidelity — real intent
usually lives in the linked issue/ticket. This module resolves those
links into evidence for the prompt.

Sources are pluggable collectors: each takes the PR body + repo and
returns a list of ``{source, ref, title, body}`` dicts. Today only
GitHub issues are resolved (``Closes #N``, ``owner/repo#N``).
An MCP-based Jira collector (work org) plugs in here later — add a
``_collect_jira`` that calls the MCP tool and registers under
``SOURCES``; the prompt/publish side needs no changes.
"""

from __future__ import annotations

import re
from typing import Any

from . import proc

MAX_ITEMS = 3
_BODY_CAP = 4096

#: Closes #12, Fixes org/repo#34, resolves gh-7 (bare #N also counts
#: when it is the only reference style used in the body).
_KEYED_RX = re.compile(
    r"(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+"
    r"(?:([\w.-]+/[\w.-]+))?#(\d+)", re.I)
_BARE_RX = re.compile(r"(?<![\w/#])#(\d+)")
_JIRA_KEY_RX = re.compile(r"\b([A-Z][A-Z0-9]+-\d+)\b")


def _gh_issue(repo: str, num: int, env: dict[str, str],
              nice: int | None) -> dict[str, Any] | None:
    res = proc.run(
        ["gh", "api", f"repos/{repo}/issues/{num}",
         "--jq", '{title: .title, body: (.body // "")}'],
        env=env, timeout=30, nice=nice)
    if res.exit_code != 0:
        return None
    import json
    try:
        data = json.loads(res.stdout)
    except ValueError:
        return None
    return {"source": "github-issue", "ref": f"{repo}#{num}",
            "title": data.get("title", ""),
            "body": (data.get("body") or "")[:_BODY_CAP]}


def _collect_github_issues(pr_body: str, repo: str,
                           env: dict[str, str],
                           nice: int | None) -> list[dict[str, Any]]:
    refs: list[tuple[str, int]] = []
    for m in _KEYED_RX.finditer(pr_body or ""):
        refs.append((m.group(1) or repo, int(m.group(2))))
    if not refs:                                    # bare #N fallback
        refs = [(repo, int(m.group(1)))
                for m in _BARE_RX.finditer(pr_body or "")]
    seen: set[tuple[str, int]] = set()
    out = []
    for r, n in refs:
        if (r, n) in seen or len(out) >= MAX_ITEMS:
            continue
        seen.add((r, n))
        item = _gh_issue(r, n, env, nice)
        if item:
            out.append(item)
    return out


#: Future sources register here — e.g. a Jira MCP collector that
#: resolves _JIRA_KEY_RX matches via the work MCP server.
SOURCES = [_collect_github_issues]


def collect(pr_body: str, repo: str, env: dict[str, str],
            nice: int | None = None) -> list[dict[str, Any]]:
    """All resolvable linked-context items for the prompt (FR-L2)."""
    out: list[dict[str, Any]] = []
    for source in SOURCES:
        try:
            out.extend(source(pr_body, repo, env, nice))
        except Exception:                           # best-effort
            continue
        if len(out) >= MAX_ITEMS:
            break
    return out[:MAX_ITEMS]


def jira_keys(pr_body: str) -> list[str]:
    """Jira-style keys mentioned in the body (PROJ-123) — collected
    today only to report them; resolution arrives with the MCP
    collector."""
    return sorted(set(_JIRA_KEY_RX.findall(pr_body or "")))
