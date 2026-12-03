"""End-to-end validation of one PR candidate (SPEC.md §3 flow).

poll → lock → worktree → diff → signals → steps → agent → publish →
state. Everything between the lock and ``state.finish`` is best-effort
isolated: a failure at any stage ends the run ``error`` (FR-P3 posts a
manual-review note) rather than crashing the daemon.
"""

from __future__ import annotations

import tempfile
import time
from pathlib import Path
from typing import Any

from . import agent, checkout, config as cfg, context, proc
from . import publish, review
from . import signals, steps, telemetry, watcher
from .state import State, TERMINAL


def _diff(conf: cfg.Config, co: checkout.Checkout, repo: str,
          base_ref: str, head_sha: str,
          env: dict[str, str]) -> str:
    mirror = co.mirror_path(repo)
    # refresh the base ref — only refs/pull/<n>/head is fetched by the
    # worktree path, so refs/heads/<base> may be stale
    proc.run(["git", "-C", str(mirror), "fetch", "origin",
              f"+refs/heads/{base_ref}:refs/heads/{base_ref}"],
             env=env, timeout=120, nice=conf.resources.nice)
    res = proc.run(["git", "-C", str(mirror), "diff",
                    f"refs/heads/{base_ref}...{head_sha}"],
                   env=env, timeout=120, nice=conf.resources.nice)
    return res.stdout


def _base_file(conf: cfg.Config, co: checkout.Checkout, repo: str,
               base_ref: str, path: str,
               env: dict[str, str]) -> str:
    """Read a file from the BASE ref — never from the PR worktree, so
    repo rules in the prompt come from trusted base content (FR-L3)."""
    mirror = co.mirror_path(repo)
    res = proc.run(["git", "-C", str(mirror), "show",
                    f"refs/heads/{base_ref}:{path}"],
                   env=env, timeout=30, nice=conf.resources.nice)
    return res.stdout if res.exit_code == 0 else ""


def _checks(outcome: steps.StepsOutcome,
            llm_findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    checks = list(outcome.findings)
    for r in outcome.results:
        checks.append({
            "severity": "info" if r.exit_code == 0 else "warning",
            "name": f"step: {r.name}",
            "detail": f"`{' '.join(r.argv)}` "
                      f"{'passed' if r.exit_code == 0 else f'exited {r.exit_code}'}"
                      f" in {r.duration_s:.1f}s"
                      + ("" if r.sandboxed else " (unsandboxed)")})
    for f in llm_findings:
        checks.append({
            "kind": "finding",
            "severity": str(f.get("severity", "info")),
            "name": str(f.get("file") or "review"),
            "title": str(f.get("title", "")),
            "impact": str(f.get("impact", "")),
            "problem": str(f.get("problem", "")),
            "fix": str(f.get("fix", "")),
            "action": str(f.get("action", "")),
            "detail": str(f.get("detail", ""))})
    return checks


def _metrics_line(outcome: steps.StepsOutcome,
                  agent_res: proc.ProcResult | None,
                  metrics: dict[str, Any]) -> str:
    """FR-L8 — one compact metrics line for the comment."""
    parts = []
    if outcome.results:
        total = sum(r.duration_s for r in outcome.results)
        parts.append(f"{len(outcome.results)} step(s) in {total:.1f}s")
    if agent_res is not None:
        parts.append(f"agent {agent_res.duration_s:.0f}s")
    if metrics:
        pt = metrics.get("total_prompt_tokens")
        ct = metrics.get("total_completion_tokens")
        cached = metrics.get("total_cached_tokens")
        if pt is not None:
            tok = f"{pt/1000:.1f}k prompt / {ct/1000:.1f}k completion"
            if cached:
                tok += f" ({cached/1000:.1f}k cached)"
            tok += f" tokens, {metrics.get('total_steps', '?')} steps"
            parts.append(tok)
    return " · ".join(parts)


def validate(conf: cfg.Config, env: dict[str, str], state: State,
             cand: watcher.Candidate,
             dry_run: bool = False) -> dict[str, Any]:
    """Validate one candidate end-to-end. Returns the run result dict."""
    watched = next((w for w in conf.watched_repos
                    if w.name == cand.repo), None)
    if watched is None:
        return {"verdict": "error", "detail": "repo not in watch list"}

    # dry-run records nothing — a terminal record would make FR-W4
    # skip the real validation for this same head.
    rec = (None if dry_run
           else state.start_run(cand.repo, cand.pr, cand.head_sha))
    verdict = "error"
    detail = ""
    transient = False
    checks: list[dict[str, Any]] = []
    outcome = steps.StepsOutcome()
    agent_res = None
    metrics: dict[str, Any] = {}
    llm_ran = False
    started = time.time()
    t0 = time.monotonic()
    error_kind = ""
    try:
        with state.repo_lock(cand.repo):
            co = checkout.Checkout(conf, env)
            with co.worktree(cand.repo, cand.pr,
                             cand.head_sha) as wt:
                diff_text = _diff(conf, co, cand.repo, cand.base_ref,
                                  cand.head_sha, env)
                sig = signals.analyze_diff(diff_text, cand.body,
                                           repo_path=str(wt))
                diff_files = sig.get("files", [])
                prompt_diff, notes = signals.summarize_diff(
                    diff_text, conf.resources.max_prompt_bytes)
                deadline = t0 + conf.resources.validation_timeout
                outcome = steps.run_steps(conf, watched, wt, env,
                                          diff_files, sig,
                                          deadline=deadline)
                if sig.get("no_declared_scope"):       # FR-D1
                    outcome.findings.append({
                        "severity": "info", "name": "scope",
                        "detail": "PR declares no scope — intent is"
                                  " unverifiable; the review covers"
                                  " correctness only"})

                llm_findings: list[dict[str, Any]] = []
                llm_ran = False
                remaining = conf.resources.validation_timeout - (
                    time.monotonic() - t0)
                if remaining <= 0:                      # FR-R3
                    raise TimeoutError(
                        f"validation_timeout "
                        f"{conf.resources.validation_timeout}s "
                        "exceeded")
                if review.should_skip_llm(
                        outcome, conf.agent.skip_on_required_failure):
                    verdict = "changes_required"          # FR-L7
                    detail = "required step failed — agent skipped"
                else:
                    verdict, llm_findings, detail, agent_res, metrics = (
                        _review(conf, co, wt, env, cand,
                                prompt_diff, notes, sig, outcome,
                                time_left=remaining))
                    llm_ran = True
                    if (verdict != "approve" and not llm_findings
                            and not detail):
                        # never publish a bare non-approve verdict —
                        # the tail of the agent output explains it
                        raw = ((agent_res.stdout or "")[-300:]
                               if agent_res else "")
                        tail = " ".join(raw.split())          # no
                        tail = tail.replace("\x1b", "")[:200]  # ANSI/ctrl
                        detail = ("agent verdict without findings"
                                  + (f" — output tail: {tail}"
                                     if tail else ""))
                checks = _checks(outcome, llm_findings)
    except Exception as exc:                             # FR-P3 boundary
        verdict, detail = "error", str(exc)
        error_kind = type(exc).__name__
        transient = isinstance(exc, (checkout.CheckoutError,
                                     watcher.GhError))

    if len(checks) > 30:
        checks = checks[:30] + [{
            "kind": "finding", "severity": "info",
            "name": "truncated",
            "detail": f"… and {len(checks) - 30} more findings"}]
    result = {"verdict": verdict, "detail": detail,
              "checks": checks}
    if rec is not None:
        # transient infra failures are non-terminal — the same head
        # re-enqueues on the next poll (FR-W4)
        status = ("interrupted" if transient
                  else (verdict if verdict in TERMINAL else "error"))
        state.finish(rec, status, result)
    n_steps = len(outcome.results)
    scope = (f"{n_steps} automated step(s) "
             f"({'sandboxed: ' + watched.sandbox if outcome.sandboxed else 'unsandboxed'})"
             if n_steps else "no automated steps")
    summary = (f"Validated head `{cand.head_sha[:7]}` of "
               f"{cand.repo}#{cand.pr}: signal scan, {scope}"
               + (f", and a delegated `{conf.agent.preset}` review."
                  if llm_ran else "."))
    metrics_line = _metrics_line(outcome, agent_res, metrics)
    result["metrics"] = metrics_line
    try:
        result["publish"] = publish.publish(
            watched, env, cand.pr, verdict, checks,
            cand.head_sha, summary=summary,
            result=detail or verdict,
            note=("dry-run" if dry_run else ""),
            validated_line=(watched.sandbox
                            if outcome.sandboxed else ""),
            metrics=metrics_line,
            dry_run=dry_run)
    finally:
        telemetry.record(conf, cand, result, outcome, metrics,
                         agent_res, llm_ran,
                         duration_s=time.monotonic() - t0,
                         started=started, error_kind=error_kind,
                         dry_run=dry_run)                          # FR-S6
    return result


def _review(conf: cfg.Config, co: checkout.Checkout, wt: Path,
            env: dict[str, str], cand: watcher.Candidate,
            prompt_diff: str, notes: list[str],
            sig: dict[str, Any],
            outcome: steps.StepsOutcome,
            time_left: float | None = None
            ) -> tuple[str, list, str, proc.ProcResult | None, dict]:
    """FR-L — build the prompt, invoke the agent once, parse.

    Returns (verdict, findings, detail, agent_result, metrics)."""
    role_path = Path(__file__).resolve().parent.parent.parent \
        / "prompts" / "reviewer.md"
    role = role_path.read_text() if role_path.exists() else ""
    agents_md = _base_file(conf, co, cand.repo, cand.base_ref,
                           "AGENTS.md", env)
    prompt = review.build_prompt(
        role, agents_md,
        {"number": cand.pr, "title": cand.title, "body": cand.body,
         "head_sha": cand.head_sha, "user": {"login": cand.author}},
        prompt_diff, notes, sig, outcome,
        conf.resources.max_prompt_bytes,
        context=context.collect(cand.body, cand.repo, env,
                                conf.resources.nice))

    with tempfile.NamedTemporaryFile(
            "w", suffix=".md", prefix="pr-watch-", delete=False,
            dir=conf.state_dir) as fh:
        fh.write(prompt)
        prompt_path = Path(fh.name)
    try:
        agent_timeout = conf.agent.timeout
        if time_left is not None:
            agent_timeout = min(agent_timeout, max(1.0, time_left))
        res, metrics = agent.run_agent(conf, wt, prompt_path, prompt,
                                       env, timeout=agent_timeout)
    finally:
        prompt_path.unlink(missing_ok=True)

    if res.timed_out:
        return ("error", [],
                f"agent timed out after {agent_timeout:.0f}s",
                res, metrics)
    if res.exit_code != 0:
        return ("error", [],
                f"agent exited {res.exit_code}: "
                f"{res.stderr.strip()[:200]}", res, metrics)
    verdict, findings = review.parse_verdict(res.stdout)
    return verdict, findings, "", res, metrics
