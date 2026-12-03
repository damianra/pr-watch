# pr-watch

Watches GitHub for pull requests assigned to you and runs a complete
functional validation on each one — deterministic signals, the repo's
own validation steps, and a single delegated LLM review — then posts
the verdict back to the PR. Clean verdicts can auto-approve.

Minimal-infrastructure sibling of
[quality-gate](../quality-gate): polling instead of webhooks, JSON
state instead of Postgres, one reviewer agent instead of three.

Read [`SPEC.md`](SPEC.md) first — every behavior is a numbered
requirement and every commit maps to one.
