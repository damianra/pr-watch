# reference/

Verbatim copies from the sibling project `quality-gate`
(`~/Documents/quality-gate`). **Read-only porting material** — never
imported at runtime, never edited in place. Port what you need into
`src/pr_watch/` per SPEC.md §5; keep these files untouched as the
source of truth for what was reused.

| File | Ported into | SPEC requirement |
|---|---|---|
| `mcp-tools/tools.py` | `src/pr_watch/signals.py`, `publish.py` | FR-D1, FR-P1, FR-P4 |
| `orchestrator/prompts.py` | `prompts/reviewer.md` (merged) | FR-L2 |
| `orchestrator/sandbox.py` | `src/pr_watch/steps.py` | FR-D3 |
| `orchestrator/functional.py` | `src/pr_watch/steps.py` | FR-D2 |
| `orchestrator/run_queue.py` | `src/pr_watch/watcher.py` (logic) | FR-W4, FR-S2 |
| `orchestrator/state.py` | `src/pr_watch/state.py` | FR-S1 |
| `Dockerfile.sandbox` | sandbox image for FR-D3 | FR-D3 |
| `quality-gate.yaml` | schema reference for `pr-watch.yaml` | FR-D2 |
