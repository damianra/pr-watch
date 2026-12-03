"""FR-P1..P5 — verdict comment publishing.

Comment contract ported verbatim from quality-gate: ``## Functional
validation`` heading, verdict line, one bullet per check, Result/Note,
``<!-- pr-review head:<sha7> -->`` idempotency marker (FR-P4 — the
same marker family, so both systems coexist on one PR). A previous
verdict comment is edited in place while it is still the thread's
last comment (FR-P5). Approval requires a clean verdict AND
``auto_approve: true`` (FR-P2); error runs post a manual-review note
(FR-P3).
"""

from __future__ import annotations

import json
import re
from typing import Any

from . import proc

MARKER_PREFIX = "<!-- pr-review head:"
MARKER_RE = re.compile(
    r"<!--\s*pr-review head:(?P<sha>[0-9a-fA-F]{7,40})\s*-->")
_CHECK_ICONS = {"blocker": "❌", "warning": "⚠️", "info": "✅"}


# ---------------------------------------------------------------------------
# Pure comment building (ported from reference/mcp-tools/tools.py)
# ---------------------------------------------------------------------------

def build_verdict_comment(
    approve: bool,
    checks: list[dict[str, Any]],
    result: str,
    note: str,
    head_sha: str,
    validated_line: str = "",
    metrics_line: str = "",
) -> str:
    """FR-P1 — the contractual verdict comment body."""
    icon = "✅" if approve else "❌"
    verdict = "Approved" if approve else "Changes required"
    lines = ["## Functional validation", "",
             f"**Verdict:** {icon} {verdict}", ""]
    for c in checks:
        mark = _CHECK_ICONS.get(c.get("severity")) or (
            "✅" if c.get("passed") else "❌")
        lines.append(f"- {mark} **{c.get('name', 'check')}** — "
                     f"{c.get('detail', '')}")
    if result:
        lines += ["", f"**Result:** {result}"]
    if note:
        lines.append(f"**Note:** {note}")
    if validated_line:
        lines += ["", f"**Validated in sandbox:** {validated_line}"]
    if metrics_line:
        lines += ["", f"**Metrics:** {metrics_line}"]
    lines += ["", f"{MARKER_PREFIX}{head_sha[:7]} -->"]
    return "\n".join(lines)


def find_verdict_comment(
        comments: list[dict[str, Any]]) -> dict[str, Any] | None:
    marked = [c for c in comments if MARKER_RE.search(c.get("body", ""))]
    return marked[-1] if marked else None


# ---------------------------------------------------------------------------
# gh I/O
# ---------------------------------------------------------------------------

def _gh(env: dict[str, str], *args: str) -> proc.ProcResult:
    return proc.run(["gh", *args], env=env, timeout=60)


def _list_comments(env: dict[str, str], repo: str,
                   pr: int) -> list[dict[str, Any]]:
    res = _gh(env, "api", f"repos/{repo}/issues/{pr}/comments")
    if res.exit_code != 0:
        return []
    try:
        return json.loads(res.stdout)
    except json.JSONDecodeError:
        return []


def publish(conf: Any, watched: Any, env: dict[str, str],
            pr: int, verdict: str, checks: list[dict[str, Any]],
            head_sha: str, result: str = "", note: str = "",
            validated_line: str = "", dry_run: bool = False) -> dict:
    """Post/edit the verdict comment; approve when eligible.

    ``verdict`` is ``approve`` | ``changes_required`` | ``error``.
    Returns ``{"action", "url"|None, "approved"}``.
    """
    approve = verdict == "approve"
    if verdict == "error":                               # FR-P3
        result = "error — validation could not complete; manual review needed"
        note = note or "see daemon logs"
    body = build_verdict_comment(
        approve, checks, result, note, head_sha,
        validated_line=validated_line)

    out = {"action": "dry-run", "url": None, "approved": False}
    if dry_run:
        return out

    comments = _list_comments(env, watched.name, pr)
    existing = find_verdict_comment(comments)
    if (existing is not None and comments
            and comments[-1]["id"] != existing["id"]):
        existing = None                                # FR-P5 — thread continued
    if existing is not None:
        res = _gh(env, "api", "-X", "PATCH",
                  f"repos/{watched.name}/issues/comments/{existing['id']}",
                  "-f", f"body={body}")
        out["action"] = "updated" if res.exit_code == 0 else "failed"
    else:
        res = _gh(env, "api",
                  f"repos/{watched.name}/issues/{pr}/comments",
                  "-f", f"body={body}")
        out["action"] = "created" if res.exit_code == 0 else "failed"

    # FR-P2 — approve only on a clean verdict + explicit opt-in.
    if approve and watched.auto_approve:
        res = _gh(env, "pr", "review", str(pr), "-R", watched.name,
                  "--approve")
        out["approved"] = res.exit_code == 0
    return out
