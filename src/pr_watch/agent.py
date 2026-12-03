"""FR-L1/L5/L6 — reviewer agent CLI resolution and invocation.

One non-interactive CLI call per validation with the worktree as cwd.
The ``devin`` preset expands to the free SWE model; ``custom`` argv
templates substitute ``{prompt_file}`` (or receive the prompt on
stdin via ``agent.prompt_via: stdin``). LLM credentials are the agent
CLI's own concern (FR-L6) — pr-watch only forwards the runtime env
plus the names listed in ``agent.env_passthrough``.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from . import config as cfg
from . import proc

#: FR-L1 — the default preset argv template.
DEVIN_PRESET = (
    "devin", "--print", "--model", "{model}",
    "--permission-mode", "auto",
    "--respect-workspace-trust", "false",
    "--prompt-file", "{prompt_file}",
)


class AgentError(Exception):
    pass


def agent_argv(agent: cfg.AgentConfig,
               prompt_file: str) -> tuple[list[str], bool]:
    """Resolve the invocation argv. Returns (argv, use_stdin)."""
    if agent.prompt_via == "stdin":
        template = list(agent.argv or DEVIN_PRESET)
        argv: list[str] = []
        for i, a in enumerate(template):
            if a == "{prompt_file}":
                if argv and argv[-1].startswith("-"):
                    argv.pop()          # drop the dangling flag too
                continue
            argv.append(a)
        return ([a.format(model=agent.model) for a in argv], True)
    if agent.preset == "custom":
        if not agent.argv:
            raise AgentError(
                "agent.preset=custom requires agent.argv with "
                "{prompt_file} (or prompt_via: stdin)")
        template = agent.argv
    elif agent.preset == "devin":
        template = agent.argv or DEVIN_PRESET
    else:
        raise AgentError(f"unknown agent.preset: {agent.preset}")
    if not any("{prompt_file}" in a for a in template):
        raise AgentError(
            "agent argv has no {prompt_file} placeholder; "
            "set prompt_via: stdin to pipe the prompt instead")
    return ([a.format(model=agent.model, prompt_file=prompt_file)
             for a in template], False)


def agent_env(agent: cfg.AgentConfig,
              runtime: dict[str, str]) -> dict[str, str]:
    """FR-L6 — runtime env + only the passthrough names."""
    env = dict(runtime)
    for name in agent.env_passthrough:
        if name in os.environ:
            env[name] = os.environ[name]
    return env


def _read_metrics(export_path: Path) -> dict[str, Any]:
    """FR-L8 — parse the devin --export session file's final_metrics."""
    try:
        data = json.loads(export_path.read_text())
        return dict(data.get("final_metrics") or {})
    except (OSError, json.JSONDecodeError, AttributeError):
        return {}


def run_agent(conf: cfg.Config, worktree: Path,
              prompt_path: Path, prompt_text: str,
              runtime: dict[str, str],
              timeout: float | None = None
              ) -> tuple[proc.ProcResult, dict[str, Any]]:
    """FR-L1 — invoke the agent CLI once, worktree as cwd.

    Returns (result, metrics). For the devin preset an ``--export``
    session file is requested and its ``final_metrics`` (token usage,
    steps) is parsed; custom presets return empty metrics."""
    argv, use_stdin = agent_argv(conf.agent, str(prompt_path))
    export_path: Path | None = None
    if conf.agent.preset == "devin":
        fh, name = tempfile.mkstemp(suffix=".json", prefix="pr-watch-")
        os.close(fh)
        export_path = Path(name)
        argv += ["--export", str(export_path)]
    try:
        res = proc.run(argv, cwd=worktree,
                       env=agent_env(conf.agent, runtime),
                       input_text=prompt_text if use_stdin else None,
                       timeout=(timeout if timeout is not None
                          else conf.agent.timeout),
                       nice=conf.resources.nice)
        metrics = (_read_metrics(export_path)
                   if export_path is not None else {})
        return res, metrics
    finally:
        if export_path is not None:
            export_path.unlink(missing_ok=True)
