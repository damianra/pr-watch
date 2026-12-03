"""FR-C — persistent repo mirrors + ephemeral PR worktrees.

FR-C1: one ``git clone --mirror`` per watched repo under
``cache_dir``; later runs just ``fetch``. FR-C2: validation runs in a
``git worktree`` at the PR head SHA, removed on completion. FR-C3:
the head object is fetched via ``refs/pull/<n>/head``, which exists
on GitHub for fork PRs too — no fork remote needed. FR-A4: https auth
comes from ``gh auth git-credential``, so no token lands in remote
URLs, argv or ``.git/config``.
"""

from __future__ import annotations

import shutil
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from . import config as cfg
from . import proc

GIT_TIMEOUT = 600  # first mirror clone of a big repo can take a while
_CREDENTIAL_HELPER = "!gh auth git-credential"


class CheckoutError(Exception):
    """git operation failed inside the mirror/worktree lifecycle."""


def _git(env: dict[str, str], *args: str,
         nice: int | None = None, timeout: float = GIT_TIMEOUT) -> str:
    res = proc.run(("git", *args), env=env, timeout=timeout, nice=nice)
    if res.timed_out or res.exit_code != 0:
        raise CheckoutError(
            f"git {' '.join(args)} failed: "
            f"{(res.stderr or res.stdout).strip()[:300]}")
    return res.stdout


class Checkout:
    def __init__(self, conf: cfg.Config, env: dict[str, str]):
        self.conf = conf
        self.env = env
        self.nice = conf.resources.nice

    # ---- paths --------------------------------------------------------

    def mirror_path(self, repo: str) -> Path:
        return self.conf.cache_dir / f"{repo.replace('/', '__')}.git"

    def worktrees_root(self) -> Path:
        return self.conf.cache_dir.parent / "worktrees"

    # ---- FR-C1 mirror ---------------------------------------------------

    def ensure_mirror(self, repo: str) -> Path:
        mirror = self.mirror_path(repo)
        url = f"https://github.com/{repo}.git"
        if not mirror.exists():
            mirror.parent.mkdir(parents=True, exist_ok=True)
            _git(self.env, "clone", "--mirror",
                 "-c", f"credential.helper={_CREDENTIAL_HELPER}",
                 url, str(mirror), nice=self.nice)
        # FR-A4 — helper persisted so fetches authenticate too
        _git(self.env, "-C", str(mirror), "config",
             "credential.helper", _CREDENTIAL_HELPER, nice=self.nice)
        _git(self.env, "-C", str(mirror), "remote", "set-url",
             "origin", url, nice=self.nice)
        return mirror

    # ---- FR-C3 PR head fetch ---------------------------------------------

    def fetch_pr_head(self, repo: str, pr: int,
                      expect: str = "") -> None:
        """Fetch ``refs/pull/<n>/head`` into a namespaced ref — covers
        base-repo and fork heads alike. ``expect`` re-fetches until
        the mirror actually contains that sha: GitHub updates
        refs/pull/N/head a few seconds after the REST API already
        reports the new head (push→poll race)."""
        mirror = self.ensure_mirror(repo)
        last_exc: Exception | None = None
        for attempt in range(4):
            _git(self.env, "-C", str(mirror), "fetch", "origin",
                 f"+refs/pull/{pr}/head:refs/pr-watch/{pr}",
                 nice=self.nice)
            if not expect:
                return
            try:
                _git(self.env, "-C", str(mirror), "rev-parse",
                     "--verify", "--quiet", f"{expect}^{{commit}}",
                     nice=self.nice)
                return
            except CheckoutError as exc:            # ref not updated
                last_exc = exc                      # on GitHub yet
                if attempt < 3:
                    time.sleep(3)
        raise last_exc or CheckoutError(
            f"mirror never received head {expect[:7]}")

    # ---- FR-C2 ephemeral worktree -----------------------------------------

    @contextmanager
    def worktree(self, repo: str, pr: int,
                 head_sha: str) -> Iterator[Path]:
        """Yield a detached worktree at ``head_sha``; always removed."""
        self.fetch_pr_head(repo, pr, expect=head_sha)
        mirror = self.mirror_path(repo)
        wt = (self.worktrees_root()
              / f"{repo.replace('/', '__')}__{pr}-{head_sha[:7]}")
        try:
            _git(self.env, "-C", str(mirror), "worktree", "add",
                 "--detach", str(wt), head_sha, nice=self.nice)
        except CheckoutError:
            shutil.rmtree(wt, ignore_errors=True)
            raise
        try:
            yield wt
        finally:
            self.remove_worktree(mirror, wt)

    def remove_worktree(self, mirror: Path, wt: Path) -> None:
        try:
            _git(self.env, "-C", str(mirror), "worktree", "remove",
                 "--force", str(wt), nice=self.nice)
        except CheckoutError:
            shutil.rmtree(wt, ignore_errors=True)

    def cleanup_stale(self) -> int:
        """FR-S3 — remove leftover pr-watch worktrees after a crash.
        Called at daemon start, before any run begins."""
        root = self.worktrees_root()
        if not root.exists():
            return 0
        removed = 0
        for repo in self._mirrored_repos():
            mirror = self.mirror_path(repo)
            try:
                out = _git(self.env, "-C", str(mirror),
                           "worktree", "list", "--porcelain",
                           nice=self.nice)
            except CheckoutError:
                continue
            for line in out.splitlines():
                if not line.startswith("worktree "):
                    continue
                wt = Path(line.split(" ", 1)[1])
                if wt.parent == root and wt.exists():
                    self.remove_worktree(mirror, wt)
                    removed += 1
        return removed

    def _mirrored_repos(self) -> list[str]:
        if not self.conf.cache_dir.exists():
            return []
        return [p.name[:-4].replace("__", "/")
                for p in self.conf.cache_dir.glob("*.git")]
