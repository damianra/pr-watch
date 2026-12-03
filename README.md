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
