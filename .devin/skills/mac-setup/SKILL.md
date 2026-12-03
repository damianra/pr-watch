---
name: mac-setup
description: Install and verify pr-watch requirements on macOS
---

# mac-setup

Install + verify every pr-watch requirement on a Mac. Idempotent —
re-runnable, each step checks before acting. See `SPEC.md` §3 for the
contract and `README.md` "Install" for the platform matrix.

## Why docker, not bwrap

`bwrap` and `systemd-run` **do not exist on macOS** — `sandbox: docker`
is the only isolated tier here. `sandbox: none` is acceptable only for
repos where every PR author is trusted (scrubbed env ≠ filesystem
isolation — unsandboxed code can read `~/.config/gh/hosts.yml`,
`~/.ssh`, etc.).

## 1. System requirements

```bash
brew install gh git
docker --version    # Docker Desktop / colima / OrbStack — daemon must be RUNNING
python3 --version   # needs >= 3.11
devin --version     # reviewer agent (or another CLI via preset: custom)
```

- Docker missing → `brew install --cask docker` (then start the app)
  or `brew install colima docker && colima start`.
- `systemd_scope` must stay `false` in config — there is no systemd.
- `nice` works as-is (FR-R2).

## 2. Install pr-watch

```bash
git clone https://github.com/damianra/pr-watch && cd pr-watch
pip install -e .
```

## 3. Sandbox image — one of two paths

```bash
# A) bundled image (python+node+git toolchain):
docker build -f Dockerfile.sandbox -t pr-watch-sandbox .

# B) official image matching the work repo's toolchain, e.g.:
docker pull node:22-slim
```

Set `resources.container.image` accordingly.

## 4. Config — `~/.config/pr-watch/config.yaml`

```yaml
github_user: <gh-login>
watched_repos:
  - repo: owner/repo
    sandbox: docker               # ONLY isolated option on macOS
    auto_approve: false           # always start false (FR-P2)
resources:
  systemd_scope: false            # required on macOS
  cache_dirs: [~/.npm]            # optional; must be under /Users
  container:
    image: pr-watch-sandbox:latest
```

Auth: `gh auth login`, or `GH_TOKEN` (`repo` scope; SSO-authorized if
the org enforces SAML) + `GH_HOST` (Enterprise only) in
`~/.config/pr-watch/.env`. Mounts must live under `/Users` — the
`~/.cache`, `~/.local/state` defaults already do.

## 5. Verify — do not skip

```bash
docker run --rm pr-watch-sandbox:latest python --version   # daemon + image OK
pr-watch dry-run owner/repo#<open-pr>                      # full pipeline, publishes nothing
pr-watch status                                            # queue + last 7d metrics
```

`dry-run` must end with a `verdict:` line — `error` means check
docker daemon, image name, `GH_TOKEN` scope/SSO, or `net: true`
missing in the repo's `pr-watch.yaml` (steps that download deps).

## 6. Keep it running

`launchd` + `pr-watch once` every 2–5 min (preferred — no resident
process, crash-proof), or `pr-watch run` in tmux for a live daemon.

Only promote `auto_approve: true` after several correct published
verdicts on real PRs.
