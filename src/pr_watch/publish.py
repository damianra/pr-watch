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

_VERDICT_PROSE = {
    "approve": "✅ Approved — the validation found no blocking issues.",
    "changes_required": "❌ Changes required — issues must be "
                        "addressed before merge.",
    "error": "⚠️ Error — validation could not complete; review "
             "manually.",
}
_SEVERITY_ORDER = {"blocker": 0, "warning": 1, "info": 2}


def build_verdict_comment(
    verdict: str,
    checks: list[dict[str, Any]],
    head_sha: str,
    summary: str = "",
    result: str = "",
    note: str = "",
    validated_line: str = "",
    metrics: str = "",
) -> str:
    """FR-P1 — the contractual verdict comment, written for humans
    and machines: the verdict states its consequence, a summary says
    what was validated, and entries are grouped into automated checks
    vs. agent findings with severity + location + a full-sentence
    explanation."""
    lines = ["## Functional validation", "",
             f"**Verdict:** {_VERDICT_PROSE.get(verdict, verdict)}", ""]
    if summary:
        lines += [summary, ""]

    automated = [c for c in checks if c.get("kind") != "finding"]
    findings = sorted(
        (c for c in checks if c.get("kind") == "finding"),
        key=lambda c: _SEVERITY_ORDER.get(c.get("severity"), 3))
    if automated:
        lines.append("### Automated checks")
        for c in automated:
            mark = _CHECK_ICONS.get(c.get("severity")) or (
                "✅" if c.get("passed") else "❌")
            lines.append(f"- {mark} **{c.get('name', 'check')}** — "
                         f"{c.get('detail', '')}")
        lines.append("")
    major = [f for f in findings if f.get("severity") != "info"]
    infos = [f for f in findings if f.get("severity") == "info"]
    if major:
        lines.append("### Review findings")
        for f in major:
            sev = f.get("severity", "warning")
            mark = _CHECK_ICONS.get(sev, "⚠️")
            title = f.get("title") or f.get("detail", "")
            lines.append(f"- {mark} **{sev}** `{f.get('name', '')}` — "
                         f"**{title}**")
            if f.get("impact"):
                lines.append(f"  {f['impact']}")
            elif f.get("detail"):
                lines.append(f"  {f['detail']}")
            if f.get("problem"):
                lines += ["", "```python", str(f["problem"]).strip(),
                          "```"]
            if f.get("fix"):
                lines += ["", "**Fix:**", "", "```python",
                          str(f["fix"]).strip(), "```"]
            lines.append("")
    if infos:
        lines += ["### ✅ Info (quick fixes)", "",
                  "| File | Problem | Action |", "|---|---|---|"]
        for f in infos:
            lines.append(f"| `{f.get('name', '')}` | "
                         f"{f.get('problem') or f.get('detail', '')} | "
                         f"{f.get('action', '')} |")
        lines.append("")
    if result:
        lines.append(f"**Result:** {result}")
    if note:
        lines.append(f"**Note:** {note}")
    if validated_line:
        lines += ["", f"**Validated in sandbox:** {validated_line}"]
    if metrics:
        lines += ["", f"**Metrics:** {metrics}"]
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


def publish(watched: Any, env: dict[str, str],
            pr: int, verdict: str, checks: list[dict[str, Any]],
            head_sha: str, summary: str = "", result: str = "",
            note: str = "",
            validated_line: str = "", metrics: str = "",
            dry_run: bool = False) -> dict:
    """Post/edit the verdict comment; approve when eligible.

    ``verdict`` is ``approve`` | ``changes_required`` | ``error``.
    Returns ``{"action", "url"|None, "approved"}``.
    """
    approve = verdict == "approve"
    if verdict == "error":                               # FR-P3
        result = "error — validation could not complete; manual review needed"
        note = note or "see daemon logs"
    body = build_verdict_comment(
        verdict, checks, head_sha, summary=summary,
        result=result, note=note,
        validated_line=validated_line, metrics=metrics)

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

    # FR-P2 — approve only on a clean verdict + explicit opt-in, and
    # only when the head did not move mid-run: a new push means this
    # verdict covers a different sha than what's on the PR now.
    if approve and watched.auto_approve:
        res = _gh(env, "api", f"repos/{watched.name}/pulls/{pr}",
                  "--jq", ".head.sha")
        new_head = res.stdout.strip()
        if res.exit_code != 0 or new_head != head_sha:
            out["action"] += (
                "; approval skipped — "
                + (f"head moved to {new_head[:7]}"
                   if res.exit_code == 0
                   else "head re-check failed"))
            return out
        res = _gh(env, "pr", "review", str(pr), "-R", watched.name,
                  "--approve")
        out["approved"] = res.exit_code == 0
    return out
