# pr-watch

Watches GitHub for pull requests assigned to you and runs a complete
functional validation on each one — deterministic signals, the repo's
own validation steps, and a single delegated LLM review — then posts
the verdict back to the PR. Clean verdicts can auto-approve.

Minimal-infrastructure sibling of
[quality-gate](../quality-gate): polling instead of webhooks, JSON
state instead of Postgres, one reviewer agent instead of three.

GitHub auth comes from the system `gh` CLI or a `GH_TOKEN`/`GH_HOST`
env file — handy when the watched org is not reachable with your
login. The reviewer agent is pluggable: `devin` by default, any
non-interactive CLI via an argv template.

Read [`SPEC.md`](SPEC.md) first — every behavior is a numbered
requirement and every commit maps to one.

## Install

```bash
pip install -e .            # Python ≥3.11; deps: PyYAML only
cp config.example.yaml ~/.config/pr-watch/config.yaml
```

Optional system deps: `bwrap` (namespace sandbox, default),
`docker`/`podman` (container sandbox), `systemd-run` (cgroup caps).

## Commands

```bash
pr-watch once                    # one poll + validation pass, then exit
pr-watch run                     # daemon: poll every poll_interval s
pr-watch status                  # queue + last verdicts per repo/PR
pr-watch dry-run owner/repo#42   # validate a PR now, publish nothing
```

## How a validation works

For each assigned open PR whose head SHA has no terminal record:

1. **Lock** — one validation at a time per repo (global cap
   `resources.max_parallel`).
2. **Checkout** — a persistent bare mirror fetches
   `refs/pull/<n>/head` and the base ref; an ephemeral `git worktree`
   is created at the head SHA and removed afterwards.
3. **Signals** — a deterministic scanner over `git diff base...head`:
   secrets, prompt injection, debug leftovers, new dependencies,
   test-coverage mapping, error-branch heuristics and more (FR-D1).
4. **Steps** — the repo's own checks run sandboxed: `pr-watch.yaml`
   contract → `validate_command` → ecosystem autodetect
   (pnpm/uv/go/cargo/…). Runtime tiers: `bwrap` (default), `docker`,
   `none` — always with a scrubbed environment, so `GH_TOKEN` never
   reaches PR code.
5. **Agent** — one non-interactive reviewer call (default
   `devin --print`) receives a self-contained prompt: role + output
   contract, the base ref's `AGENTS.md`, signals, step results and
   the summarized diff — all PR-sourced content inside
   `<<UNTRUSTED PR DATA>>` sentinels. A failed required step skips
   the model call entirely (FR-L7).
6. **Publish** — an `## Functional validation` comment with a
   `<!-- pr-review head:<sha7> -->` marker is created once and edited
   in place on later runs. `approve` + `auto_approve: true` also
   posts `gh pr review --approve`. Any failure ends `error` — never
   approval.
7. **State** — the result is recorded under
   `~/.local/state/pr-watch/`; `dry-run` runs leave no record so the
   same head is still validated for real later.

## The verdict comment

Written for humans and machines: the verdict line states its
consequence in prose, a summary states what was validated (head SHA,
steps, sandbox, reviewer), automated checks and agent findings are
grouped under separate headings, and each finding is explained in
plain language — title, impact, a code snippet pointing at the
problem, and a concrete `Fix:` suggestion. Info findings render as a
compact table. A `**Metrics:**` line reports step durations and —
for the `devin` preset — real token usage parsed from
`devin --export`.

## Configuration

See `config.example.yaml` — it documents every key. Highlights:

- `watched_repos` — explicit allowlist; per-repo `sandbox`,
  `validate_command`, `auto_approve` (default `false`).
- `agent` — `preset: devin | custom`, argv template with
  `{prompt_file}` or `prompt_via: stdin`, timeout, env passthrough.
- `resources` — `max_parallel`, `nice`, `validation_timeout`,
  `max_prompt_bytes`, `systemd_scope`, `cache_dirs`,
  `container` (image/cpus/memory/pids for `sandbox: docker`).
- `env_file` — `~/.config/pr-watch/.env` for `GH_TOKEN`/`GH_HOST`;
  real env vars win, values are never logged.

Start every repo with `auto_approve: false`; promote only after the
pipeline has produced several correct verdicts.

## Development

```bash
pytest -q                     # test suite
```

`conftest.py` at the repo root puts `src/` on `sys.path` so steps
executed inside a sandbox test the worktree's code, not an
editable-installed checkout. CI (`.github/workflows/ci.yml`) runs
`pytest -q` on every push/PR. Conventions live in `AGENTS.md`.
