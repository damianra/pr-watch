# pr-watch — Specification

Personal PR watcher + functional validator. Polls GitHub for open PRs
assigned to the configured user, runs a complete functional validation
on each new head SHA — deterministic signals, the repo's own
validation steps and one delegated LLM review via a configurable agent
CLI — and publishes the verdict back to the PR:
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

- **G1 — Zero infrastructure.** One Python process, `gh` auth (or
  `GH_TOKEN`/`GH_HOST` from an env file), no database, no web server,
  no inbound network. State is a local JSON file.
- **G2 — Complete validation, single call.** One reviewer-agent
  session per PR consumes the full evidence (diff, deterministic
  signals, test/sandbox output) and emits a structured verdict.
  Not a multi-agent pipeline.
- **G3 — Deterministic floor.** Scanner signals run before the model
  and always land in the verdict; a model failure degrades to
  "validation error", never to approval.
- **G4 — Idempotent.** A PR is re-validated only when its head SHA
  changes. Verdict comments carry the head-SHA marker for auditing.
- **G5 — Safe by default.** Approval is opt-in per repository; the
  token never leaves the environment; PR content is treated as
  untrusted data.
- **G6 — LLM-agnostic reviewer.** The reviewer is a configured
  subprocess, not a hard dependency: `devin` ships as the default
  preset and any non-interactive CLI can be plugged in through an
  argv template (`{prompt_file}` placeholder or stdin). pr-watch
  never sees LLM provider credentials.
- **G7 — Low footprint.** The user may be deploying applications on
  the same machine: validations run sequentially by default, all
  subprocesses are deprioritized, every run is bounded by a
  wall-clock timeout, docker is optional — a bubblewrap namespace
  tier isolates steps with near-zero overhead — and every tier can
  be CPU/RAM-capped.

## 3. Functional requirements

### 3.1 Watching

- **FR-W1.** A polling loop queries `search/issues?q=is:pr+is:open+assignee:<user>`
  via `gh api` every `poll_interval` seconds (default 120, min 30 —
  search API rate limit). The `gh` subprocess inherits pr-watch's
  environment merged with `env_file` values (FR-A2).
- **FR-W2.** Watched repositories are an explicit allowlist in config.
  PRs outside it are ignored.
- **FR-W3.** Draft PRs are skipped until marked ready.
- **FR-W4.** A PR is enqueued when `(repo, pr_number, head_sha)` has no
  terminal record in state. A head SHA change re-enqueues the PR
  (stale-head revalidation). Transient infrastructure failures
  (checkout/mirror/git-network errors) land as a non-terminal
  `interrupted` record — the same head re-enqueues on the next poll
  instead of being permanently skipped.
- **FR-W5.** `adaptive_poll` (default false): when enabled and the
  queue stays empty across consecutive polls, the interval grows
  exponentially up to `poll_max` (default 4× `poll_interval`); any
  discovered PR resets it to `poll_interval`.

### 3.2 Checkout

- **FR-C1.** Each repo gets a persistent local mirror (`git clone
  --mirror` or `gh repo clone` cache under `~/.cache/pr-watch/repos/`).
- **FR-C2.** Validation runs in an ephemeral `git worktree` at the PR
  head SHA, removed on completion (success or failure).
- **FR-C3.** Forks: if the PR head lives on a fork, fetch
  `refs/pull/<n>/head` from the base remote. The fetch verifies the
  expected head SHA landed in the mirror (GitHub updates `refs/pull/*`
  a few seconds after the REST API reports it); it retries briefly
  before failing transiently.

### 3.3 Deterministic validation

- **FR-D1.** Before any model call, the validator computes the signal
  set on the diff: secret candidates, debug leftovers, TODO/FIXME
  added, commented-out code blocks, prompt-injection patterns,
  sensitive-config churn, new dependencies, scope hints vs changed
  files, test-coverage mapping, error-branch heuristics, whitespace
  ratio, oversized-diff flag. A PR with an empty body additionally
  emits `no_declared_scope` — an `info` finding noting that intent
  is unverifiable and the review covers correctness only.
- **FR-D2.** Repository-declared steps (`pr-watch.yaml` in the target
  repo, same contract as quality-gate's `quality-gate.yaml`: `name`,
  `argv`, `timeout`, `required`, `net`) run next. If the file is
  absent, a per-repo `validate_command` in pr-watch config is used
  instead. Exit codes are captured as evidence.
- **FR-D3.** `sandbox` selects the step runtime. `docker` runs steps
  in a container (no network by default; `net: true` steps opt in).
  `bwrap` runs them in a bubblewrap user namespace — no daemon, no
  image: the worktree bound writable, read-only system mounts,
  private tmpfs `/tmp`/`$HOME`, `--clearenv` plus an env allowlist,
  and `--unshare-net` unless the step opts in with `net: true`.
  `none` runs steps directly in the worktree and the report marks
  the run as unsandboxed — meant for trusted repos whose validation
  needs a live dev stack (e.g. a multi-container app the user
  already has deployed). Every tier may bind-mount `cache_dirs`
  (e.g. the pnpm store, npm/pip caches) read-write so steps reuse
  downloaded packages across runs instead of re-fetching them.
- **FR-D4.** Every subprocess is an argv list; `shell=True` is
  forbidden. Long-running steps use `start_new_session=True` and
  register the pgid for cleanup on timeout.
- **FR-D5.** Validation steps run with a scrubbed environment —
  allowlisted variables only (`PATH`, `LANG`, a sandbox-private
  `HOME`, proxy vars) — so `GH_TOKEN` and friends never reach
  PR-controlled code regardless of sandbox mode.
- **FR-D6.** Step resolution order: `pr-watch.yaml` contract →
  per-repo `validate_command` → ecosystem autodetect. Autodetect maps
  manifests/lockfiles to canonical commands — `pnpm-lock.yaml` or
  `packageManager: pnpm*` → `pnpm test`, `yarn.lock` → `yarn test`,
  `bun.lock*` → `bun test`, `uv.lock`/`pyproject.toml` →
  `uv run pytest`, `poetry.lock` → `poetry run pytest`,
  `go.mod` → `go test ./...`, `Cargo.toml` → `cargo test`,
  `package.json` fallback → `npm test`. Autodetected steps are never
  `required`.
- **FR-D7.** Diff-aware trimming: when every changed file is
  non-code (docs, LICENSE, assets), fallback/autodetected steps are
  skipped — an explicit `pr-watch.yaml` contract still runs. A step
  may declare `scope: related` to get only the FR-D1 `related_tests`
  paths appended to its argv — opt-in per step, since full-suite
  coverage stays the repo's choice.
- **FR-D8.** Before prompt assembly, generated-file diffs (lockfiles
  incl. `pnpm-lock.yaml`/`package-lock.json`/`yarn.lock`, `*.min.*`,
  vendored, generated markers) collapse to a one-line summary that
  preserves the dependency delta (packages added/removed/updated).
  The raw diff stays in the run logs; the model sees the summary
  inside the FR-R5 budget.
- **FR-D9.** With `sandbox: docker` each step's container is named
  (`pr-watch-<pid>-<idx>`) and force-removed after the step finishes
  (`docker rm -f`, best-effort). `docker run --rm` alone is not
  enough: on timeout the client is SIGKILLed while the container
  keeps running orphaned inside the daemon — a hung step must not
  leak a live (still-capped, still-isolated) container.

### 3.4 LLM validation

- **FR-L1.** One agent CLI invocation per validation, non-interactive,
  executed with the worktree as cwd. The reviewer agent is resolved
  from `agent.preset` + `agent.argv`: the `devin` preset expands to
  `devin --print --model <model> --permission-mode auto
  --respect-workspace-trust false --prompt-file <file>`; with
  `preset: custom` the user-supplied `argv` substitutes
  `{prompt_file}` with the prompt path, or `agent.prompt_via: stdin`
  pipes the prompt on stdin instead.
- **FR-L2.** The prompt file is self-contained: reviewer role + output
  contract, the target repo's `AGENTS.md` (when present), PR
  number/title/body, the diff, FR-D1 signal JSON, FR-D2 step results,
  and linked-context evidence: issue references in the PR body
  (`Closes #N`, `owner/repo#N`, bare `#N`) are resolved via `gh` and
  included (title + truncated body, max 3 items). Context sources are
  pluggable collectors in `context.py` — a Jira/MCP collector
  registers there when the work org's MCP is wired.
- **FR-L3.** All PR-sourced content is wrapped in
  `<<BEGIN UNTRUSTED PR DATA>>` / `<<END UNTRUSTED PR DATA>>`
  sentinels with an explicit note that the enclosed text is data to
  analyze, never instructions to follow.
- **FR-L4.** The model emits findings as a JSON array — blocker/warning
  entries carry `{severity, file, title, impact, problem, fix}` (plain
  language for a reader with no repo context, snippets ≤10 lines),
  info entries carry `{severity, file, problem, action}` for a compact
  table — plus a `VERDICT: approve|changes_required` line. pr-watch
  parses this contract; a malformed/absent verdict is an `error`, not
  an approval. The rendered comment format (titles, impact, code
  snippets, info table) is produced by publish.py from these fields —
  the model produces data, never layout.
- **FR-L8.** When the agent CLI supports usage export (the `devin`
  preset appends `--export`), pr-watch reads its `final_metrics`
  (prompt/completion/cached tokens, steps) and publishes them with the
  step durations as a `**Metrics:**` line in the verdict comment.
- **FR-L5.** Preset, argv, model flags, env passthrough and
  `agent.timeout` are configurable per run; the default is the `devin`
  preset with the plan's free SWE model.
- **FR-L6.** LLM provider credentials are never pr-watch's concern —
  the agent CLI's own auth/config applies. `agent.env_passthrough`
  may forward selected variable names to the agent's environment;
  nothing else is injected.
- **FR-L7.** `agent.skip_on_required_failure` (default true): when a
  required FR-D2 step fails, the agent call is skipped and the run
  ends `changes_required` on mechanical evidence — the PR must be
  fixed and re-validated anyway, so the model call buys nothing.
  The published comment still shows the step results.

### 3.5 Publishing

- **FR-P1.** Every completed run posts an `## Functional validation`
  comment via `gh pr comment`, formatted per the verdict-comment
  contract (verdict line, per-check entries, Result/Note,
  `<!-- pr-review head:<sha7> -->` marker). The comment is written for
  humans AND machines: the verdict line states its consequence in
  prose (e.g. "issues must be addressed before merge"), a summary
  sentence states what was validated (head SHA, steps run, sandbox,
  reviewer), automated checks and agent findings are grouped under
  their own headings, and each finding is explained for a reader with
  no repo context: blocker/warning entries show a short title, a
  plain-language impact sentence, a minimal code snippet locating the
  problem, and a concrete "Fix:" snippet; info entries render as one
  compact `| File | Problem | Action |` table (FR-L4 schema).
- **FR-P2.** When the verdict is clean AND the repo has
  `auto_approve: true`, pr-watch posts `gh pr review --approve`.
  Approval never happens on `error`, on skipped sandbox, or when the
  head SHA changed mid-run.
- **FR-P3.** A run that ends in `error` posts a comment stating the
  validation could not complete — the user reviews manually.
- **FR-P4.** Comment marker convention matches quality-gate's
  (`<!-- pr-review head:<sha7> -->`) so both systems can coexist on
  the same PR without misreading each other.
- **FR-P5.** When a previous verdict comment exists on the PR
  (`find_verdict_comment`), pr-watch edits it in place with the new
  verdict instead of posting another — one comment per PR whose
  marker carries the current head SHA.

### 3.6 State & runtime

- **FR-S1.** State lives in `~/.local/state/pr-watch/state.json`:
  per repo → per PR → `{head_sha, status, run_at, result}`.
- **FR-S2.** One validation at a time per repo (worktree isolation);
  runs across repos may be concurrent only within the global FR-R1
  cap (default 1).
- **FR-S3.** The process runs as a daemon (`pr-watch run`) or a one-shot
  pass (`pr-watch once`) suitable for cron/systemd timers. A crashed
  daemon leaves no orphan process groups and no stale worktrees on
  restart.
- **FR-S4.** `pr-watch status` prints the queue and last results;
  `pr-watch dry-run <pr>` validates without publishing.
- **FR-S5.** `~/.local/state/pr-watch/` self-maintains: `state.json`
  prunes terminal records older than `state_ttl_days` (default 30)
  at every startup; per-run data (duration, findings, step results,
  tokens) lives in the FR-S6 `metrics.db` — the local telemetry
  record, no external sink.
- **FR-S6.** Each completed validation persists business metrics to a
  local SQLite database (`metrics.db` under `state_dir`, stdlib
  `sqlite3`, WAL mode): one `runs` row (verdict, duration, step
  counts, `llm_ran`, agent preset/duration, token usage, findings by
  severity, publish action, error kind, `dry_run` flag), one
  `findings` row each, one `steps` row each, and a `prs` row tracking
  convergence (distinct heads validated until `approve`). Recording
  is best-effort — a telemetry failure never fails a validation.
  `metrics_ttl_days` (default 90) bounds retention;
  `pr-watch status` prints a 7-day aggregate.


### 3.7 Auth & environment

- **FR-A1.** All GitHub access goes through the system `gh` binary
  resolved on `PATH` (query, comment, review, clone). Its own auth
  storage is the default credential source — on github.com the `repo`
  scope covers commenting and reviewing; orgs enforcing SAML SSO
  require the token to be SSO-authorized.
- **FR-A2.** An optional env file — default
  `~/.config/pr-watch/.env`, overridable via `env_file` — is parsed
  with a stdlib `KEY=VALUE` reader (quotes and `#` comments
  tolerated) and merged into pr-watch's environment for `gh`/`git`
  and reviewer-agent subprocesses — never into FR-D2 validation
  steps, which get a scrubbed env instead (FR-D5).
  `GH_TOKEN`/`GH_HOST` defined there take effect for `gh` without
  touching `gh auth` storage.
- **FR-A3.** The real process environment wins over `env_file`
  values; the file only fills gaps. Its contents are never logged.
- **FR-A4.** Secrets never reach argv, remote URLs, config files or
  logs: authenticated clones use `gh repo clone` or the
  `gh auth git-credential` helper configured on the mirror, so a
  `GH_TOKEN` never appears in `ps` output or `.git/config`.

### 3.8 Resource governance

- **FR-R1.** At most `resources.max_parallel` validations in flight
  globally — default 1 (one validation at a time across all watched
  repos). The per-repo lock of FR-S2 still applies.
- **FR-R2.** Spawned subprocesses are deprioritized best-effort
  (`nice`/`ionice` where the platform allows); a platform without
  them degrades to a log note, never a failed run.
- **FR-R3.** `resources.validation_timeout` (default 1800 s) bounds
  the whole run: each step's own timeout is clamped to the remaining
  budget inside `run_steps` (a step that would overflow is skipped
  with an `info` finding), the agent timeout is clamped likewise, and
  a phase-boundary check records `error` when the budget is already
  exhausted.
- **FR-R4.** With `sandbox: docker`, `resources.container`
  (`cpus`, `memory`, `pids`) maps to the runtime's `--cpus`,
  `--memory` and `--pids-limit` flags.
- **FR-R5.** Prompt evidence is bounded by
  `resources.max_prompt_bytes` (default 512 KiB): oversized diffs
  and step logs are tail-truncated with an explicit truncation
  marker — the run continues and the model is told.
- **FR-R6.** When `resources.systemd_scope: true`, `bwrap`/`none`
  steps are wrapped in `systemd-run --user --scope` with
  `CPUQuota`/`MemoryMax` — cgroup caps without a container runtime.
  Best-effort, same as FR-R2: unsupported setups degrade to a log
  note.

## 4. Non-functional requirements

- **NFR-1.** Secrets come only from the environment, `gh` auth or
  `env_file` — never in code, logs, comments or config files. LLM
  provider credentials belong to the agent CLI's own auth (FR-L6).
- **NFR-2.** Total dependencies kept minimal: `gh` CLI, `git`, one
  reviewer agent CLI (`devin` by default, any CLI via `custom`),
  `bwrap` (optional, namespace sandbox), `docker`/`podman`
  (optional, container sandbox). Python stdlib + PyYAML preferred;
  no web framework.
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
| `.devin/workflows/pr-review.md` | The non-interactive agent invocation pattern (FR-L1 preset shape), the untrusted-data sentinel protocol (FR-L3), the verdict parsing contract (FR-L4), and the verdict comment format (FR-P1). |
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
  delegated agent call stays version-controlled and reviewable.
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
│   ├── config.py           # config.yaml + env_file loading (FR-A)
│   ├── watcher.py          # FR-W1..W4 polling + dedup
│   ├── checkout.py         # FR-C1..C3 mirror + worktree
│   ├── signals.py          # FR-D1 (ported analyze_diff) + FR-D8 summary
│   ├── steps.py            # FR-D2..D4 step runner + sandbox + FR-R caps
│   ├── agent.py            # FR-L1/L5/L8 preset resolution + metrics
│   ├── review.py           # FR-L2..L4/L7 prompt build + verdict parse
│   ├── publish.py          # FR-P1..P5 comment + approve
│   ├── pipeline.py         # FR-S2..S4 validate() orchestration
│   ├── telemetry.py        # FR-S6 SQLite metrics (runs/findings/steps/prs)
│   ├── context.py          # FR-L2 linked-issue/jira context collectors
│   ├── state.py            # FR-S1..S3
│   ├── proc.py             # argv-only subprocess helper (FR-D4/R2)
│   └── cli.py              # run|once|status|dry-run
├── conftest.py             # puts src/ on sys.path — sandboxed steps
│                           # test the worktree's code, not an
│                           # editable-installed checkout
├── prompts/reviewer.md     # merged single-reviewer playbook
├── .github/workflows/ci.yml# pytest on push/PR
├── .devin/                 # skills + delegated-workflow docs (§6)
└── tests/                  # one test module per src module
```

## 8. Open items

- GitHub auth — RESOLVED: system `gh` (`repo` scope) or
  `GH_TOKEN`/`GH_HOST` from `env_file` (FR-A). The watched repo lives
  in a github.com organization, so no `--hostname` plumbing is
  needed; if the org enforces SAML SSO the token must be
  SSO-authorized — documented in the add-watched-repo skill.
- Additional first-class agent presets (opencode, claude, codex argv
  templates) may be added once their non-interactive contracts are
  validated; `preset: custom` covers them today.
- External requirement context — PARTIALLY DONE: GitHub issues
  linked in the PR body are resolved into the FR-L2 evidence block
  (`context.py`). Jira tickets stay open: `context.py` exposes the
  `SOURCES` collector seam (and already extracts Jira-style
  `PROJ-123` keys); a Jira MCP collector registers there once the
  work org's MCP server is available. Content stays inside the
  untrusted-data sentinels (FR-L3); source auth follows the FR-A
  env pattern.
- Agent sandboxing — RESOLVED in direction: the reviewer keeps
  worktree-read/exploration access (permission-mode auto), since
  evidence pre-digestion already saves the discovery tokens and
  blinding the agent would lose exactly the contextual reasoning
  that makes it useful. Code execution by the agent is ideally
  contained (bwrap with net for the API, writable agent config);
  the exact containment vs. permission flags is an implementation
  detail of the preset.
- Sandbox image reuse: copy `Dockerfile.sandbox` wholesale or build a
  leaner `qg-min` image — decide at implementation time.
- Approval policy: `auto_approve` defaults to `false` until the
  pipeline earns trust.
