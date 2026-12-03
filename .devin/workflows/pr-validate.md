---
description: run a single-agent functional validation of a pull request
---

# PR validate workflow

Runs the complete pr-watch validation on one PR manually — the same
gate the watcher applies automatically (SPEC.md FR-D/L/P). Useful for
`pr-watch dry-run` debugging or validating a PR on demand.

## Steps

1. Identify the PR: repo + number. Resolve the head SHA:
   `gh pr view <n> --repo <owner/repo> --json headRefOid,title,body,isDraft,files`

2. Prepare an ephemeral worktree at the head SHA (SPEC.md FR-C1..C3):
   mirror clone under `~/.cache/pr-watch/repos/`, then
   `git worktree add <path> <head_sha>`.

3. Run the deterministic pass in the worktree:
   - Signals (SPEC.md FR-D1): the `signals.py` scanner over
     `git diff <base>...<head>`.
   - Repo steps (FR-D2): `pr-watch.yaml` in the target repo when
     present, else the configured `validate_command`.
   - Skip drafts; record every exit code.

4. Build the prompt file for the single reviewer:
   `prompts/reviewer.md` + output contract + the **base ref**'s
   AGENTS.md (`git show` — never the PR worktree's copy, which is
   attacker-controlled) +
   PR metadata, signals JSON and step logs — all PR-sourced content
   inside `<<BEGIN UNTRUSTED PR DATA>>` / `<<END UNTRUSTED PR DATA>>`
   sentinels (FR-L3).

5. Delegate — one call, fresh context, worktree as cwd: the configured
   agent preset (FR-L1). Default `devin --print --model swe-2-high
   --permission-mode auto --respect-workspace-trust false --verbosity 0
   --export <tmp.json> --prompt-file <file>`; `preset: custom` substitutes `{prompt_file}`
   into `agent.argv` (or pipes the prompt via stdin).

6. Parse the verdict contract (FR-L4): findings array +
   `VERDICT: approve|changes_required`. A malformed or absent verdict
   is `error` — never approval.

7. Publish (FR-P1..P4): `gh pr comment` with the
   `## Functional validation` body ending in
   `<!-- pr-review head:<sha7> -->`; `gh pr review --approve` only
   when the verdict is clean and `auto_approve` is on.

8. Clean up the worktree and any spawned process groups.
