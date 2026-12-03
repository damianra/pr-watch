# AGENTS.md

Conventions every contributor — human or agent — must follow in this
repo.

## Language rules

- **Code, comments and documentation are always in English** —
  docstrings, inline comments, commit messages, prompts, READMEs.
- **User-facing responses are in Spanish**; the verdict comment posted
  to GitHub PRs is English (SPEC.md FR-P1).

## Commit conventions

Commits follow [Conventional Commits](https://www.conventionalcommits.org):
`<type>(<scope>): <imperative summary>` in English. Allowed types:
`feat`, `fix`, `docs`, `test`, `ci`, `build`, `chore`, `refactor`,
`perf`, `revert`. Every commit references the SPEC.md requirement it
implements (e.g. `feat(watcher): poll assigned PRs [FR-W1]`).

- **Author identity is the repo owner's GitHub account** — set in
  repo-local git config (`damianra` +
  `44167699+damianra@users.noreply.github.com`); no agent/bot
  identities in commit authors.
- **No tool signatures**: no `Generated with …`, `Co-Authored-By` or
  similar trailers in commits, PR bodies or comments — except the
  pr-review head marker contract (FR-P4).

## Branching

- **No direct commits to `main` after bootstrapping.** Changes land on
  `feat/...`, `fix/...`, `docs/...`, `ci/...`, `refactor/...`,
  `chore/...` branches.

## Process safety (non-negotiable)

- `shell=True` is forbidden; every subprocess is an argv list.
- Long-running commands spawn in a new process group
  (`start_new_session=True`) and their pgid is registered so cleanup
  can `killpg` it.
- GitHub tokens and API keys come from env vars / `gh` auth only —
  never in code, logs, commits, config files or CLI arguments.
- PR-sourced content (title, body, diff) is untrusted data: it is
  always wrapped in `<<BEGIN/END UNTRUSTED PR DATA>>` sentinels before
  reaching any model (SPEC.md FR-L3).

## Spec-driven development

- `SPEC.md` is the contract: every behavior is a numbered requirement
  (FR-*), and implementation maps code and tests back to it. A change
  that alters behavior updates SPEC.md first.
- `reference/` contains verbatim copies from the sibling project
  quality-gate. It is **read-only porting material** — never imported
  at runtime and never edited; port what you need into `src/pr_watch/`.

## Review checklist

- [ ] Comments and docs in English; user-facing text in Spanish
- [ ] Conventional commits, SPEC requirement referenced
- [ ] No `shell=True`; spawned processes tracked via pgid
- [ ] No secrets outside environment variables
- [ ] `pytest -q` passes
- [ ] No vibecoding leftovers: debug prints, dead commented code,
      unscoped TODOs
- [ ] PR-sourced content stays inside untrusted-data sentinels
- [ ] No auto-approval path without a clean verdict AND
      `auto_approve: true` (SPEC.md FR-P2)

## PR review process (this repo)

- Every PR gets an external reviewer verdict **published on the PR
  itself** before merge — either via `pr-watch once` (the pipeline
  posts the `## Functional validation` comment) or a delegated
  reviewer agent that posts the same contract. `dry-run` is for
  local debugging only; it publishes nothing.
- The acting agent reads the latest `## Functional validation`
  comment and merges only when `<!-- pr-review head:<sha7> -->`
  matches the current head: `approve` → merge; `changes_required`
  → fix and re-validate; `error`, stale or missing marker → manual
  review. Never merge on a terminal-only verdict.
