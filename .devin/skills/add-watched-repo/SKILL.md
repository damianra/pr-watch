---
name: add-watched-repo
description: Onboard a repository into pr-watch's watch list
---

# add-watched-repo

Steps to start validating PRs for a new repository.

## 1. Allowlist it

Add `owner/repo` to `watched_repos` in the pr-watch config
(`~/.config/pr-watch/config.yaml`), with:

- `auto_approve: false` — always start false (SPEC.md FR-P2).
- `sandbox: bwrap` is the default — namespace isolation with no
  daemon or image. Use `docker` only when steps need a real
  container image. Use `none` only for trusted repos whose
  validation needs a live dev stack (e.g. a multi-container app
  already deployed) — the verdict then flags the run as unsandboxed.
- `validate_command` — the repo's own test/check command, used when
  the repo has no `pr-watch.yaml`. Steps run with a scrubbed env
  (FR-D5); if the stack needs secrets or specific env vars, they
  must come from that repo's own tooling, not pr-watch.

## 2. (Optional) Add `pr-watch.yaml` to the target repo

Same schema as quality-gate's `quality-gate.yaml`:

```yaml
steps:
  - name: tests
    argv: [<cmd>, <args...>]
    timeout: 300
    required: true
    net: false
    # scope: related  # FR-D7 — run only tests related to the diff
```

No `shell=True` anywhere; argv lists only (repo AGENTS rule).

Step resolution order (FR-D6): `pr-watch.yaml` → `validate_command`
→ ecosystem autodetect. With no contract at all, pr-watch detects the
package manager from lockfiles (`pnpm-lock.yaml` → `pnpm test`,
`uv.lock` → `uv run pytest`, `go.mod` → `go test ./...`, …) — so a
repo can be watched usefully with zero setup, and `cache_dirs` in
config lets pnpm/npm/pip reuse their stores between runs.

## 3. Corporate-org auth check (SPEC.md FR-A)

The watcher runs `gh` with your login by default. For a corporate org:

- `repo` scope suffices for comment + review on github.com.
- If the org enforces SAML SSO, the token must be SSO-authorized for
  the org (PAT: "Configure SSO"; or `gh auth refresh`).
- If your `gh` login cannot see the org, put `GH_TOKEN` (and
  `GH_HOST` only for Enterprise hosts) in
  `~/.config/pr-watch/.env` — it overrides `gh auth` per subprocess,
  never stored in the repo or config.

## 4. Verify

- `pr-watch dry-run <owner/repo#n>` on an open PR.
- Confirm the verdict comment lands and the sha7 marker matches head.
- Only then consider `auto_approve: true`.
