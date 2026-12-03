"""FR-W — poll GitHub for assigned open PRs and dedup by head SHA.

Two-phase poll (FR-W1): ``gh api search/issues`` finds candidate PRs
assigned to ``github_user``; ``gh pr view`` resolves each candidate's
head SHA and draft flag. FR-W2 filters by the watched-repos allowlist,
FR-W3 skips drafts, FR-W4 dedups through ``State.needs_validation``.
FR-W5 is the optional adaptive backoff.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from . import config as cfg
from . import proc
from .state import State

GH_TIMEOUT = 60  # seconds per gh api call


class GhError(Exception):
    """gh api call failed (auth, rate limit, network)."""


@dataclass(frozen=True)
class Candidate:
    repo: str
    pr: int
    title: str
    head_sha: str
    base_ref: str = "main"
    body: str = ""
    author: str = ""


def gh_api(env: dict[str, str], *args: str,
           nice: int | None = None) -> Any:
    """Run ``gh api <args>`` and parse JSON output. FR-A1/A2 — all
    GitHub access goes through the system gh binary + merged env."""
    res = proc.run(("gh", "api", *args), env=env,
                   timeout=GH_TIMEOUT, nice=nice)
    if res.timed_out:
        raise GhError(f"gh api {' '.join(args)} timed out")
    if res.exit_code != 0:
        raise GhError(res.stderr.strip() or
                      f"gh api {' '.join(args)} exited {res.exit_code}")
    return json.loads(res.stdout)


def _repo_of(item: dict[str, Any]) -> str:
    return item["repository_url"].rsplit("/repos/", 1)[-1]


def search_assigned(user: str, env: dict[str, str],
                    nice: int | None = None) -> list[dict[str, Any]]:
    """FR-W1 — the spec's exact query. The query goes inline in the
    path: ``-f`` params would switch gh api to POST, which
    ``search/issues`` rejects."""
    q = f"is:pr+is:open+assignee:{user}"
    data = gh_api(env, f"search/issues?q={q}&per_page=100", nice=nice)
    return data.get("items", [])


def pr_meta(repo: str, number: int, env: dict[str, str],
            nice: int | None = None) -> dict[str, Any]:
    data = gh_api(env, f"repos/{repo}/pulls/{number}", nice=nice)
    return {
        "head_sha": str(data["head"]["sha"]),
        "draft": bool(data.get("draft")),
        "base_ref": str(data["base"]["ref"]),
        "title": str(data.get("title", "")),
        "body": str(data.get("body") or ""),
        "author": (data.get("user") or {}).get("login", ""),
    }


def poll(conf: cfg.Config, env: dict[str, str],
         state: State) -> tuple[list[Candidate], str | None]:
    """One FR-W1 poll pass. Returns (candidates, error): error set when
    the search call failed — candidates may still be empty."""
    watched = {r.name for r in conf.watched_repos}
    try:
        items = search_assigned(conf.github_user, env,
                                nice=conf.resources.nice)
    except GhError as exc:
        return [], str(exc)
    out: list[Candidate] = []
    for item in items:
        repo = _repo_of(item)
        if repo not in watched:                    # FR-W2 allowlist
            continue
        try:
            meta = pr_meta(repo, int(item["number"]), env,
                           nice=conf.resources.nice)
        except GhError:
            continue
        if meta["draft"]:                          # FR-W3
            continue
        if not state.needs_validation(repo, int(item["number"]),
                                      meta["head_sha"]):  # FR-W4
            continue
        out.append(Candidate(
            repo=repo, pr=int(item["number"]),
            title=meta["title"], head_sha=meta["head_sha"],
            base_ref=meta["base_ref"], body=meta["body"],
            author=meta["author"]))
    return out, None


def next_interval(conf: cfg.Config, idle_polls: int) -> int:
    """FR-W5 — adaptive backoff: idle polls grow the interval
    exponentially up to poll_max; any activity resets to
    poll_interval."""
    if not conf.adaptive_poll or idle_polls <= 0:
        return conf.poll_interval
    return min(conf.poll_interval * (2 ** idle_polls), conf.poll_max)
