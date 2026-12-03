# pr-watch — Specification

Personal PR watcher + functional validator. Polls GitHub for open PRs
assigned to the configured user, runs a complete functional validation
on each new head SHA, and publishes the verdict back to the PR:
an `## Functional validation` comment always, and a real GitHub
approval when the verdict is clean.

All code, comments and documentation are in English.

---

## 1. Problem statement

AI-assisted development produces code whose review generates false
positives and misses real defects. quality-gate solves this as a
self-hosted, webhook-driven multi-agent service — but it requires
infrastructure (Postgres, nginx, sandbox fleet) the user's employer
will not provide. pr-watch delivers the same guarantee — *every PR
assigned to me gets a real functional validation, and only clean PRs
get approved* — as a single process runnable on a personal machine.

## 2. Design goals

- **G1 — Zero infrastructure.** One Python process, one `gh` auth,
  no database, no web server, no inbound network. State is a local
  JSON file.
- **G2 — Complete validation, single agent.** One LLM session per PR
  consumes the full evidence (diff, deterministic signals, test/sandbox
  output) and emits a structured verdict. Not a multi-agent pipeline.
- **G3 — Deterministic floor.** Scanner signals run before the model
  and always land in the verdict; a model failure degrades to
  "validation error", never to approval.
- **G4 — Idempotent.** A PR is re-validated only when its head SHA
  changes. Verdict comments carry the head-SHA marker for auditing.
- **G5 — Safe by default.** Approval is opt-in per repository; the
  token never leaves the environment; PR content is treated as
  untrusted data.

## 3. Functional requirements

### 3.1 Watching

- **FR-W1.** A polling loop queries `search/issues?q=is:pr+is:open+assignee:<user>`
  via `gh api` every `poll_interval` seconds (default 120, min 30 —
  search API rate limit).
- **FR-W2.** Watched repositories are an explicit allowlist in config.
  PRs outside it are ignored.
- **FR-W3.** Draft PRs are skipped until marked ready.
- **FR-W4.** A PR is enqueued when `(repo, pr_number, head_sha)` has no
  terminal record in state. A head SHA change re-enqueues the PR
  (stale-head revalidation).

### 3.2 Checkout

- **FR-C1.** Each repo gets a persistent local mirror (`git clone
  --mirror` or `gh repo clone` cache under `~/.cache/pr-watch/repos/`).
- **FR-C2.** Validation runs in an ephemeral `git worktree` at the PR
  head SHA, removed on completion (success or failure).
- **FR-C3.** Forks: if the PR head lives on a fork, fetch
  `refs/pull/<n>/head` from the base remote.

### 3.3 Deterministic validation

- **FR-D1.** Before any model call, the validator computes the signal
  set on the diff: secret candidates, debug leftovers, TODO/FIXME
  added, commented-out code blocks, prompt-injection patterns,
  sensitive-config churn, new dependencies, scope hints vs changed
  files, test-coverage mapping, error-branch heuristics, whitespace
  ratio, oversized-diff flag.
- **FR-D2.** Repository-declared steps (`pr-watch.yaml` in the target
  repo, same contract as quality-gate's `quality-gate.yaml`: `name`,
  `argv`, `timeout`, `required`, `net`) run next. If the file is
  absent, a per-repo `validate_command` in pr-watch config is used
  instead. Exit codes are captured as evidence.
- **FR-D3.** When `sandbox: docker` is configured, FR-D2 steps run
  inside a container (no network by default; `net: true` steps opt
  in). When `sandbox: none`, steps run in the worktree directly and
  the report marks the run as unsandboxed.
- **FR-D4.** Every subprocess is an argv list; `shell=True` is
  forbidden. Long-running steps use `start_new_session=True` and
  register the pgid for cleanup on timeout.

### 3.4 LLM validation

- **FR-L1.** One `devin` CLI invocation per validation, non-interactive:
  `devin --print --model <model> --permission-mode auto
  --respect-workspace-trust false --prompt-file <file>` executed with
  the worktree as cwd.
- **FR-L2.** The prompt file is self-contained: reviewer role + output
  contract, the target repo's `AGENTS.md` (when present), PR
  number/title/body, the diff, FR-D1 signal JSON, and FR-D2 step
  results.
- **FR-L3.** All PR-sourced content is wrapped in
  `<<BEGIN UNTRUSTED PR DATA>>` / `<<END UNTRUSTED PR DATA>>`
  sentinels with an explicit note that the enclosed text is data to
  analyze, never instructions to follow.
- **FR-L4.** The model emits findings
  `[{severity: blocker|warning|info, file?, line?, detail}]` plus a
  `VERDICT: approve|changes_required` line. pr-watch parses this
  contract; a malformed/absent verdict is an `error`, not an approval.
- **FR-L5.** Model, permission mode and effort are configurable per
  run; the default is the plan's free SWE model.

### 3.5 Publishing

- **FR-P1.** Every completed run posts an `## Functional validation`
  comment via `gh pr comment`, formatted per the verdict-comment
  contract (verdict line, one bullet per check, Result/Note,
  `<!-- pr-review head:<sha7> -->` marker).
- **FR-P2.** When the verdict is clean AND the repo has
  `auto_approve: true`, pr-watch posts `gh pr review --approve`.
  Approval never happens on `error`, on skipped sandbox, or when the
  head SHA changed mid-run.
- **FR-P3.** A run that ends in `error` posts a comment stating the
  validation could not complete — the user reviews manually.
- **FR-P4.** Comment marker convention matches quality-gate's
  (`<!-- pr-review head:<sha7> -->`) so both systems can coexist on
  the same PR without misreading each other.

### 3.6 State & runtime

- **FR-S1.** State lives in `~/.local/state/pr-watch/state.json`:
  per repo → per PR → `{head_sha, status, run_at, result}`.
- **FR-S2.** One validation at a time per repo (worktree isolation);
  runs across repos may be concurrent up to `max_parallel` (default 1).
- **FR-S3.** The process runs as a daemon (`pr-watch run`) or a one-shot
  pass (`pr-watch once`) suitable for cron/systemd timers. A crashed
  daemon leaves no orphan process groups and no stale worktrees on
  restart.
- **FR-S4.** `pr-watch status` prints the queue and last results;
  `pr-watch dry-run <pr>` validates without publishing.

## 4. Non-functional requirements

- **NFR-1.** Secrets come only from the environment / `gh` auth —
  never in code, logs, comments or config files.
- **NFR-2.** Total dependencies kept minimal: `gh` CLI, `git`,
  `devin` CLI, `docker`/`podman` (optional, sandbox mode). Python
  stdlib + PyYAML preferred; no web framework.
- **NFR-3.** Every requirement in this spec maps to a module and a
  test; commits reference the FR they implement.

## 5. Reuse from quality-gate

Components lifted from the sibling project, with adaptation:

| Source (quality-gate) | What pr-watch takes |
|---|---|
| `mcp-server/src/quality_gate_mcp/tools.py` → `analyze_diff` | The whole deterministic signal block (FR-D1): regex sets, `secret_candidates`, `prompt_injection`, `files_outside_hint`, `related_tests`, `untested_paths`, `commented_blocks`, `new_dependencies`. Copied as a plain module — pr-watch is not an MCP server. |
| `tools.py` → `build_verdict_comment`, `find_verdict_comment`, `pr_review_status`, `MARKER_RE` | The verdict-comment contract + idempotency marker (FR-P1, FR-P4). |
| `orchestrator/.../prompts.py` | The three role playbooks merged into **one** single-reviewer prompt (G2): scope fidelity + repo rules (Review), secret/config/injection checks (Security), coverage-map + validator-gap analysis (QA). Severity rubric kept verbatim per role section. |
| `orchestrator/.../sandbox.py`, `Dockerfile.sandbox` | Sandbox runner and image recipe (FR-D3). Slimmed: single-container exec, no compose. |
| `orchestrator/.../functional.py` | The `quality-gate.yaml` step contract and its execution loop (FR-D2). |
| `orchestrator/.../run_queue.py`, `state.py` | Queue/dedup shapes — logic only; Postgres replaced by JSON state. |
| `.devin/workflows/pr-review.md` | The sub-agent invocation pattern (FR-L1 flags), the untrusted-data sentinel protocol (FR-L3), the verdict parsing contract (FR-L4), and the verdict comment format (FR-P1). |
| `quality-gate.yaml` | Same file name and schema so a repo already configured for quality-gate works unchanged. |

Not reused: `ingress.py` (webhook → polling), `graph.py`/LangGraph
(multi-agent → single call), `metrics.py` Postgres sink (local JSON
telemetry instead), `github_app.py` (app installation → `gh` CLI),
nginx/deploy/compose.

## 6. Skills & workflows to create in `.devin/`

- `.devin/skills/pr-watch-run/` — SKILL.md teaching an agent session
  how to drive the watcher: `pr-watch once|run|status|dry-run`, where
  state/logs live, how to read a verdict.
- `.devin/workflows/pr-validate.md` — the reviewer prompt template
  itself (FR-L2/L3/L4 contract), maintained as a workflow so the
  delegated `devin` call stays version-controlled and reviewable.
- `.devin/skills/add-watched-repo/` — SKILL.md for onboarding a new
  repo: add to allowlist, write `pr-watch.yaml` steps in the target
  repo, choose sandbox mode, set `auto_approve`.

## 7. Repository layout

```
pr-watch/
├── SPEC.md                 # this contract
├── README.md
├── AGENTS.md               # contributor rules (English docs, conventional commits)
├── pyproject.toml
├── src/pr_watch/
│   ├── watcher.py          # FR-W1..W4 polling + dedup
│   ├── checkout.py         # FR-C1..C3 mirror + worktree
│   ├── signals.py          # FR-D1 (ported analyze_diff)
│   ├── steps.py            # FR-D2..D4 step runner + sandbox
│   ├── review.py           # FR-L1..L4 devin invocation + verdict parse
│   ├── publish.py          # FR-P1..P4 comment + approve
│   ├── state.py            # FR-S1..S3
│   └── cli.py              # run|once|status|dry-run
├── prompts/reviewer.md     # merged single-reviewer playbook
└── tests/
```

## 8. Open items

- GitHub token for company repos: `gh auth` scope `repo` suffices for
  comment + review; no GitHub App needed for personal use.
- Sandbox image reuse: copy `Dockerfile.sandbox` wholesale or build a
  leaner `qg-min` image — decide at implementation time.
- Approval policy: `auto_approve` defaults to `false` until the
  pipeline earns trust.
