"""FR-D2..D8 — repo-declared validation steps in a sandbox.

Step contract (``pr-watch.yaml`` at the worktree root, same schema as
quality-gate's)::

    steps:
      - name: unit-tests
        argv: [python3, -m, pytest, -q]
        timeout: 300
        required: true
        net: false
        scope: related     # FR-D7 — append diff-related test paths

Resolution order (FR-D6): contract → ``validate_command`` → ecosystem
autodetect. Docs-only diffs skip fallback/autodetected steps (FR-D7).
Every tier runs with the FR-D5 scrubbed env; secrets never reach
PR-controlled code.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from . import config as cfg
from . import proc
from . import signals

CONTRACT_NAME = "pr-watch.yaml"
MAX_STEPS = 8
STEP_TIMEOUT_CAP = 600
_OUTPUT_TAIL = 4000
#: the worktree mounts under the sandbox tmpfs — / itself is ro-bound.
_WT_INSIDE = "/tmp/work"

#: read-only system mounts inside the bwrap sandbox.
_BWRAP_RO_BINDS = ("/usr", "/bin", "/lib", "/lib64", "/sbin", "/etc",
                   "/opt")
#: manifest/lockfile → canonical test argv (FR-D6 autodetect).
_AUTODETECT = [
    ("pnpm-lock.yaml", ["pnpm", "test"]),
    ("yarn.lock", ["yarn", "test"]),
    ("bun.lock", ["bun", "test"]),
    ("bun.lockb", ["bun", "test"]),
    ("uv.lock", ["uv", "run", "pytest"]),
    ("poetry.lock", ["poetry", "run", "pytest"]),
    ("pyproject.toml", ["uv", "run", "pytest"]),
    ("go.mod", ["go", "test", "./..."]),
    ("Cargo.toml", ["cargo", "test"]),
    ("package.json", ["npm", "test"]),
]


class ContractError(Exception):
    pass


@dataclass(frozen=True)
class Step:
    name: str
    argv: tuple[str, ...]
    timeout: int = STEP_TIMEOUT_CAP
    required: bool = False
    net: bool = False
    scope: str = ""          # "" | "related"


@dataclass
class StepResult:
    name: str
    argv: tuple[str, ...]
    exit_code: int
    timed_out: bool
    duration_s: float
    sandboxed: bool
    output_tail: str = ""


@dataclass
class StepsOutcome:
    results: list[StepResult] = field(default_factory=list)
    findings: list[dict[str, Any]] = field(default_factory=list)
    source: str = ""                 # contract|validate_command|autodetect
    skipped: str = ""                # reason steps did not run
    sandboxed: bool = False


# ---------------------------------------------------------------------------
# Contract + resolution
# ---------------------------------------------------------------------------

def _validate_step(raw: Any, index: int) -> Step:
    if not isinstance(raw, dict):
        raise ContractError(f"step {index}: expected a mapping")
    argv = raw.get("argv")
    if (not isinstance(argv, list) or not argv
            or not all(isinstance(a, str) and a for a in argv)):
        raise ContractError(
            f"step {index}: 'argv' must be a non-empty list of strings")
    scope = str(raw.get("scope", ""))
    if scope not in ("", "related"):
        raise ContractError(f"step {index}: unknown scope '{scope}'")
    timeout = raw.get("timeout", STEP_TIMEOUT_CAP)
    if not isinstance(timeout, (int, float)) or timeout <= 0:
        raise ContractError(f"step {index}: 'timeout' must be positive")
    return Step(
        name=str(raw.get("name") or f"step-{index}"),
        argv=tuple(argv),
        timeout=min(int(timeout), STEP_TIMEOUT_CAP),
        required=bool(raw.get("required", False)),
        net=bool(raw.get("net", False)),
        scope=scope)


def load_contract(worktree: Path) -> tuple[list[Step], str | None]:
    """Read ``pr-watch.yaml``. Returns (steps, error)."""
    path = Path(worktree) / CONTRACT_NAME
    if not path.exists():
        return [], None
    try:
        data = yaml.safe_load(path.read_text()) or {}
        steps = data.get("steps")
        if not isinstance(steps, list):
            raise ContractError("'steps' must be a list")
        return ([_validate_step(s, i)
                 for i, s in enumerate(steps[:MAX_STEPS], 1)], None)
    except (yaml.YAMLError, ContractError, OSError) as exc:
        return [], str(exc)


def autodetect(worktree: Path) -> list[Step]:
    """FR-D6 — manifest/lockfile → canonical test command.

    pnpm wins over the package.json fallback via both the lockfile and
    the ``packageManager`` field."""
    wt = Path(worktree)
    steps: list[Step] = []
    pkg_handled = False
    pkg = wt / "package.json"
    if pkg.exists():
        try:
            pm = str(json.loads(pkg.read_text()).get("packageManager", ""))
            for field, argv in (("pnpm", ("pnpm", "test")),
                                ("yarn", ("yarn", "test")),
                                ("bun", ("bun", "test"))):
                if pm.startswith(field):
                    steps.append(Step(f"test-{field}", argv))
                    pkg_handled = True
                    break
        except (json.JSONDecodeError, OSError):
            pass
    for manifest, argv in _AUTODETECT:
        if len(steps) >= MAX_STEPS:
            break
        if manifest == "package.json" and pkg_handled:
            continue
        if (wt / manifest).exists() and not any(
                s.argv[0] == argv[0] for s in steps):
            steps.append(Step(f"test-{Path(manifest).stem}",
                              tuple(argv)))
    return steps


def resolve(conf: cfg.Config, watched: cfg.WatchedRepo,
            worktree: Path,
            diff_files: list[str]) -> tuple[list[Step], str, str]:
    """Returns (steps, source, note). FR-D7: docs-only diffs keep only
    the explicit contract — fallback/autodetect steps are skipped."""
    steps, err = load_contract(worktree)
    if steps:
        return steps, "contract", ""
    note = (f"{CONTRACT_NAME} malformed ({err}); falling back."
            if err else "")
    # FR-D7 — docs-only diffs skip ALL fallbacks (validate_command and
    # autodetect); only an explicit contract runs
    if (diff_files and
            all(signals.is_doc_path(f) for f in diff_files)):
        return [], "none", note + " docs-only diff — fallback steps " \
            "skipped (FR-D7)."
    if watched.validate_command:
        return ([Step("validate-command", watched.validate_command)],
                "validate_command", note)
    steps = autodetect(worktree)
    return steps, ("autodetect" if steps else "none"), note


# ---------------------------------------------------------------------------
# Sandbox argv construction
# ---------------------------------------------------------------------------

def _bwrap_argv(step: Step, worktree: Path,
                senv: dict[str, str],
                cache_dirs: tuple[str, ...]) -> list[str]:
    """FR-D3 bwrap tier: read-only system mounts, private tmpfs
    /tmp+$HOME, worktree rw under the tmpfs, network only on opt-in."""
    argv = ["bwrap", "--ro-bind", "/", "/", "--unshare-pid",
            "--clearenv", "--dev", "/dev", "--proc", "/proc",
            "--tmpfs", "/tmp", "--tmpfs", "/home",
            "--bind", str(worktree), _WT_INSIDE,
            "--chdir", _WT_INSIDE]
    if not step.net:
        argv += ["--unshare-net"]
    for d in cache_dirs:
        if Path(d).is_dir():                     # absent cache dir is
            argv += ["--bind", d, d]             # skipped, not fatal
    for k, v in senv.items():
        argv += ["--setenv", k, v]
    return argv + ["--", *step.argv]


def _docker_argv(step: Step, worktree: Path, senv: dict[str, str],
                 cont: cfg.ContainerLimits,
                 name: str = "",
                 cache_dirs: tuple[str, ...] = ()) -> list[str]:
    """FR-D3 docker tier + FR-R4 resource caps."""
    argv = ["docker", "run", "--rm",
            "--network", "bridge" if step.net else "none",
            *(["--name", name] if name else []),
            "--read-only", "--tmpfs", "/tmp",
            # run as the host uid — bind-mounted worktree/cache_dirs
            # stay writable inside the container
            "--user", str(os.getuid()),
            "-v", f"{worktree}:/work", "-w", "/work"]
    for d in cache_dirs:                          # FR-D3 — same rule
        if Path(d).is_dir():                      # as bwrap: only
            argv += ["-v", f"{d}:{d}"]            # existing dirs
    if cont.cpus:
        argv += ["--cpus", cont.cpus]
    if cont.memory:
        argv += ["--memory", cont.memory]
    if cont.pids:
        argv += ["--pids-limit", str(cont.pids)]
    for k, v in senv.items():
        argv += ["-e", f"{k}={v}"]
    return argv + [cont.image or "pr-watch-sandbox:latest", *step.argv]


def _rm_container(name: str, runtime_env: dict[str, str]) -> None:
    """FR-D9 — best-effort `docker rm -f`: kills and removes the step's
    container. --rm already handles clean exits; this covers the case
    where the `docker run` client was SIGKILLed on timeout and the
    container kept running orphaned inside the daemon."""
    try:
        proc.run(["docker", "rm", "-f", name], env=runtime_env,
                 timeout=15)
    except Exception:
        pass                          # daemon down / name reuse — fine


def _scope_wrap(argv: list[str],
                cont: cfg.ContainerLimits) -> list[str]:
    """FR-R6 — cgroup caps for host/bwrap steps via systemd scope."""
    out = ["systemd-run", "--user", "--scope", "-q", "--collect"]
    if cont.cpus:
        out += ["-p", f"CPUQuota={int(float(cont.cpus) * 100)}%"]
    if cont.memory:
        out += ["-p", f"MemoryMax={cont.memory}"]
    return out + argv


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

def _related_paths(sig: dict[str, Any]) -> list[str]:
    """FR-D7 — union of related test paths from the signals."""
    out: set[str] = set()
    for rt in sig.get("related_tests", []):
        out.update(rt.get("tests", []))
    return sorted(out)


def run_steps(conf: cfg.Config, watched: cfg.WatchedRepo,
              worktree: Path, runtime_env: dict[str, str],
              diff_files: list[str],
              sig: dict[str, Any] | None = None,
              deadline: float | None = None) -> StepsOutcome:
    """Resolve + execute FR-D2 steps. Returns results + findings — the
    caller turns them into prompt evidence / verdict."""
    out = StepsOutcome()
    steps, source, note = resolve(conf, watched, worktree, diff_files)
    out.source = source
    if note:
        out.findings.append({"severity": "info", "name": "steps",
                             "detail": note.strip()})
    if not steps:
        out.skipped = note.strip() or "no steps resolvable"
        return out

    senv = cfg.step_env(
        runtime_env,
        extra={"HOME": "/tmp"} if watched.sandbox != "none" else {})
    sandboxed = watched.sandbox in ("docker", "bwrap")
    out.sandboxed = sandboxed
    if not sandboxed:
        out.findings.append({"severity": "info", "name": "sandbox",
                             "detail": "steps ran unsandboxed "
                                       "(sandbox: none)"})
    related = _related_paths(sig or {})

    for idx, step in enumerate(steps):
        step_timeout = step.timeout
        if deadline is not None:                    # FR-R3 — the
            left = deadline - time.monotonic()      # whole-run cap
            if left <= 0:                           # clamps/surfaces
                out.findings.append({               # inside the loop
                    "severity": "info", "name": "step skipped",
                    "detail": f"{step.name} skipped — "
                              "validation_timeout budget exhausted"})
                break
            step_timeout = min(step_timeout, left)
        argv = list(step.argv)
        if step.scope == "related" and related:
            argv += related                     # FR-D7
        container = ""
        if watched.sandbox == "bwrap":
            full = _bwrap_argv(step, worktree, senv,
                               conf.resources.cache_dirs)
        elif watched.sandbox == "docker":
            container = f"pr-watch-{os.getpid()}-{idx}"
            full = _docker_argv(step, worktree, senv,
                                conf.resources.container, container,
                                conf.resources.cache_dirs)
        else:
            full = argv
        if conf.resources.systemd_scope and watched.sandbox != "docker":
            full = _scope_wrap(full, conf.resources.container)

        # FR-D5: none-tier argv runs directly → scrubbed env; docker gets
        # the runtime env for the host CLI (container inner env is
        # scrubbed via -e); bwrap gets the scrubbed env too — only the
        # --setenv vars exist inside anyway.
        proc_env = (runtime_env if watched.sandbox == "docker" else senv)
        try:
            res = proc.run(full, cwd=worktree, env=proc_env,
                           timeout=step_timeout,
                           nice=conf.resources.nice)
        finally:
            # FR-D9 — a timed-out OR crashed client leaves an orphan
            # container otherwise; rm -f after clean exits is a no-op
            if container:
                _rm_container(container, runtime_env)
        tail = (res.stderr or res.stdout).strip()[-_OUTPUT_TAIL:]
        out.results.append(StepResult(
            name=step.name, argv=tuple(argv), exit_code=res.exit_code,
            timed_out=res.timed_out, duration_s=res.duration_s,
            sandboxed=sandboxed, output_tail=tail))
        cmdline = " ".join(argv)
        if res.timed_out:
            out.findings.append({
                "severity": "warning",
                "name": f"step timed out: {step.name}",
                "detail": f"`{cmdline}` exceeded {step.timeout}s"})
        elif res.exit_code != 0:
            out.findings.append({
                "severity": "blocker" if step.required else "warning",
                "name": f"step failed: {step.name}",
                "detail": f"`{cmdline}` exited {res.exit_code}: "
                          f"{tail.splitlines()[-1][:200] if tail else 'no output'}"})
    return out
