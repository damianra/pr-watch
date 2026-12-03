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
- `sandbox: docker` preferred; `none` only for low-risk repos.
- `validate_command` — the repo's own test/check command, used when
  the repo has no `pr-watch.yaml`.

## 2. (Optional) Add `pr-watch.yaml` to the target repo

Same schema as quality-gate's `quality-gate.yaml`:

```yaml
steps:
  - name: tests
    argv: [<cmd>, <args...>]
    timeout: 300
    required: true
    net: false
```

No `shell=True` anywhere; argv lists only (repo AGENTS rule).

## 3. Verify

- `pr-watch dry-run <owner/repo#n>` on an open PR.
- Confirm the verdict comment lands and the sha7 marker matches head.
- Only then consider `auto_approve: true`.
