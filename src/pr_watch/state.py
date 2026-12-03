"""FR-S1/S2/S5 — JSON state, per-repo locking, crash recovery.

State file: ``<state_dir>/state.json``

    {"version": 1,
     "repos": {"owner/repo": {"<pr_number>": {
         "head_sha": str, "status": str, "run_at": str,
         "result": {verdict, findings_count, duration_s, steps}}}}}

Statuses: ``running`` (in flight), ``interrupted`` (stale ``running``
found on load — the previous process died mid-run; non-terminal so the
PR re-enqueues), and terminal ``approve`` / ``changes_required`` /
``error``. FR-W4 dedup: a sha with any terminal record is done until
the head moves.
"""

from __future__ import annotations

import fcntl
import json
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

STATUS_RUNNING = "running"
STATUS_INTERRUPTED = "interrupted"
STATUS_APPROVE = "approve"
STATUS_CHANGES = "changes_required"
STATUS_ERROR = "error"
TERMINAL = (STATUS_APPROVE, STATUS_CHANGES, STATUS_ERROR)


class RepoBusy(Exception):
    """FR-S2 — another validation already holds this repo's lock."""


@dataclass
class RunRecord:
    repo: str
    pr: int
    head_sha: str
    status: str
    run_at: str
    result: dict[str, Any] = field(default_factory=dict)

    @property
    def sha7(self) -> str:
        return self.head_sha[:7]

    @property
    def terminal(self) -> bool:
        return self.status in TERMINAL


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _parse_ts(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _lock_name(repo: str) -> str:
    return repo.replace("/", "__") + ".lock"


class RepoLock:
    """FR-S2 — advisory flock; non-blocking, released on close."""

    def __init__(self, lock_dir: Path, repo: str):
        lock_dir.mkdir(parents=True, exist_ok=True)
        self._path = lock_dir / _lock_name(repo)
        self._fh = None

    def __enter__(self) -> "RepoLock":
        self._fh = open(self._path, "a")
        try:
            fcntl.flock(self._fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            self._fh.close()
            self._fh = None
            raise RepoBusy(str(self._path)) from exc
        return self

    def __exit__(self, *exc) -> None:
        if self._fh:
            fcntl.flock(self._fh, fcntl.LOCK_UN)
            self._fh.close()
            self._fh = None


class State:
    def __init__(self, state_dir: Path):
        self.dir = Path(state_dir)
        self.path = self.dir / "state.json"
        self._repos: dict[str, dict[str, RunRecord]] = {}
        self.load()

    # ---- persistence -------------------------------------------------

    def load(self) -> None:
        self._repos = {}
        if not self.path.exists():
            return
        data = json.loads(self.path.read_text())
        for repo, prs in data.get("repos", {}).items():
            for pr, rec in prs.items():
                if rec.get("status") == STATUS_RUNNING:
                    # FR-S3 crash recovery: no live process owns this.
                    rec["status"] = STATUS_INTERRUPTED
                self._repos.setdefault(repo, {})[pr] = RunRecord(
                    repo=repo, pr=int(pr), head_sha=rec["head_sha"],
                    status=rec["status"], run_at=rec["run_at"],
                    result=rec.get("result", {}))

    def save(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        payload = {"version": 1, "repos": {
            repo: {pr: asdict(rec) for pr, rec in prs.items()}
            for repo, prs in self._repos.items()}}
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2, sort_keys=True))
        os.replace(tmp, self.path)          # atomic — FR-S1

    # ---- queries -----------------------------------------------------

    def record(self, repo: str, pr: int) -> RunRecord | None:
        return self._repos.get(repo, {}).get(str(pr))

    def needs_validation(self, repo: str, pr: int, head_sha: str) -> bool:
        """FR-W4 — no terminal record for this (repo, pr, head_sha)."""
        rec = self.record(repo, pr)
        return (rec is None or rec.head_sha != head_sha
                or not rec.terminal)

    def records(self) -> list[RunRecord]:
        out = [rec for prs in self._repos.values()
               for rec in prs.values()]
        return sorted(out, key=lambda r: r.run_at, reverse=True)

    def pending(self) -> list[RunRecord]:
        return [r for r in self.records() if not r.terminal]

    # ---- mutations ---------------------------------------------------

    def start_run(self, repo: str, pr: int, head_sha: str) -> RunRecord:
        rec = RunRecord(repo=repo, pr=pr, head_sha=head_sha,
                        status=STATUS_RUNNING, run_at=_now())
        self._repos.setdefault(repo, {})[str(pr)] = rec
        self.save()
        return rec

    def finish(self, rec: RunRecord, status: str,
               result: dict[str, Any] | None = None) -> None:
        # ``interrupted`` is allowed — transient infra errors land here
        # as non-terminal so FR-W4 re-enqueues the same head.
        assert status in TERMINAL + (STATUS_INTERRUPTED,)
        rec.status = status
        rec.run_at = _now()
        rec.result = result or {}
        self.save()

    def prune(self, ttl_days: int) -> int:
        """FR-S5 — drop terminal records older than the TTL. Returns
        the number pruned. ``interrupted`` records are pending work and
        are kept regardless of age."""
        cutoff = datetime.now(timezone.utc) - timedelta(days=ttl_days)
        removed = 0
        for repo in list(self._repos):
            prs = self._repos[repo]
            for pr in list(prs):
                rec = prs[pr]
                if rec.terminal and _parse_ts(rec.run_at) < cutoff:
                    del prs[pr]
                    removed += 1
            if not prs:
                del self._repos[repo]
        if removed:
            self.save()
        return removed

    # ---- locking -----------------------------------------------------

    def repo_lock(self, repo: str) -> RepoLock:
        """FR-S2 — one validation at a time per repo, across processes."""
        return RepoLock(self.dir / "locks", repo)
