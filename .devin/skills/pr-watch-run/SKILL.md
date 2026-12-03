---
name: pr-watch-run
description: Operate the pr-watch daemon and inspect validation results
---

# pr-watch-run

How to drive pr-watch once implemented. See `SPEC.md` for the contract.

## Commands

- `pr-watch once` — one polling + validation pass, then exit.
- `pr-watch run` — daemon loop (spec FR-W1 `poll_interval`).
- `pr-watch status` — queue and last results per repo/PR.
- `pr-watch dry-run <owner/repo#n>` — validate without publishing.

## Where things live

- Config: `~/.config/pr-watch/config.yaml`
- Env overrides (`GH_TOKEN`/`GH_HOST`): `~/.config/pr-watch/.env`
- State: `~/.local/state/pr-watch/state.json`
- Repo mirrors: `~/.cache/pr-watch/repos/`
- Logs: `~/.local/state/pr-watch/logs/`

## Reading results

- Verdict comments end with `<!-- pr-review head:<sha7> -->`; a
  comment whose sha7 does not match the current head is stale.
- `error` runs post a "validation could not complete" comment —
  never an approval.

## Safety

Never set `auto_approve: true` for a repo until its pipeline has
produced several correct verdicts on `dry-run` + real PRs.
