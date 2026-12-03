"""FR-A — configuration loading and environment handling.

Config lives in ``~/.config/pr-watch/config.yaml`` (FR-A1 covers gh).
``env_file`` values fill gaps in the process environment for gh/git
and agent subprocesses — the real environment always wins (FR-A3) and
FR-D2 validation steps get a scrubbed allowlist env instead (FR-D5).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

DEFAULT_CONFIG_PATH = Path("~/.config/pr-watch/config.yaml")
DEFAULT_ENV_FILE = Path("~/.config/pr-watch/.env")
DEFAULT_STATE_DIR = Path("~/.local/state/pr-watch")
DEFAULT_CACHE_DIR = Path("~/.cache/pr-watch/repos")

VALID_SANDBOXES = ("docker", "bwrap", "none")
VALID_PRESETS = ("devin", "custom")
MIN_POLL_INTERVAL = 30  # search API rate-limit floor (FR-W1)

#: FR-D5 — variables a validation step is allowed to see. HOME is
#: overridden by the sandbox runner with a private tmpfs path.
_STEP_ENV_ALLOWLIST = (
    "PATH", "LANG", "LC_ALL", "TZ",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "no_proxy",
)

_ENV_KEY_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class ConfigError(Exception):
    """Raised when the config file or env file is missing/malformed."""


@dataclass(frozen=True)
class AgentConfig:
    preset: str = "devin"
    argv: tuple[str, ...] = ()
    prompt_via: str = "file"  # file | stdin
    model: str = "swe-2-high"
    timeout: int = 1800
    env_passthrough: tuple[str, ...] = ()
    skip_on_required_failure: bool = True


@dataclass(frozen=True)
class ContainerLimits:
    image: str = "pr-watch-sandbox:latest"
    cpus: str | None = None
    memory: str | None = None
    pids: int | None = None


@dataclass(frozen=True)
class Resources:
    max_parallel: int = 1
    nice: int = 10
    validation_timeout: int = 1800
    max_prompt_bytes: int = 512 * 1024
    systemd_scope: bool = False
    cache_dirs: tuple[str, ...] = ()
    container: ContainerLimits = field(default_factory=ContainerLimits)


@dataclass(frozen=True)
class WatchedRepo:
    name: str
    auto_approve: bool = False
    sandbox: str = "bwrap"
    validate_command: tuple[str, ...] = ()


@dataclass(frozen=True)
class Config:
    github_user: str
    poll_interval: int = 120
    adaptive_poll: bool = False
    poll_max: int = 480
    env_file: Path = DEFAULT_ENV_FILE
    state_dir: Path = DEFAULT_STATE_DIR
    cache_dir: Path = DEFAULT_CACHE_DIR
    state_ttl_days: int = 30
    metrics_ttl_days: int = 90
    agent: AgentConfig = field(default_factory=AgentConfig)
    resources: Resources = field(default_factory=Resources)
    watched_repos: tuple[WatchedRepo, ...] = ()

    def __post_init__(self) -> None:
        # Path fields always resolve ~/$VARS — including Config()
        # constructed without load().
        for f in ("env_file", "state_dir", "cache_dir"):
            object.__setattr__(self, f,
                               _expand(str(getattr(self, f))))


def _expand(value: str) -> Path:
    return Path(os.path.expandvars(value)).expanduser()


def _require(cond: bool, msg: str) -> None:
    if not cond:
        raise ConfigError(msg)


def _str_list(raw: Any, key: str) -> tuple[str, ...]:
    _require(isinstance(raw, (list, tuple))
             and all(isinstance(v, str) for v in raw),
             f"'{key}' must be a list of strings")
    return tuple(raw)


def _agent(raw: Any) -> AgentConfig:
    data = raw if isinstance(raw, dict) else {}
    preset = str(data.get("preset", "devin"))
    _require(preset in VALID_PRESETS,
             f"agent.preset must be one of {VALID_PRESETS}")
    argv = _str_list(data.get("argv", []), "agent.argv")
    _require(preset != "custom" or argv,
             "agent.preset 'custom' requires agent.argv")
    prompt_via = str(data.get("prompt_via", "file"))
    _require(prompt_via in ("file", "stdin"),
             "agent.prompt_via must be 'file' or 'stdin'")
    return AgentConfig(
        preset=preset,
        argv=argv,
        prompt_via=prompt_via,
        model=str(data.get("model", "swe-2-high")),
        timeout=int(data.get("timeout", 1800)),
        env_passthrough=_str_list(data.get("env_passthrough", []),
                                  "agent.env_passthrough"),
        skip_on_required_failure=bool(
            data.get("skip_on_required_failure", True)))


def _resources(raw: Any) -> Resources:
    data = raw if isinstance(raw, dict) else {}
    cont = data.get("container") if isinstance(
        data.get("container"), dict) else {}
    max_parallel = int(data.get("max_parallel", 1))
    _require(max_parallel >= 1, "resources.max_parallel must be >= 1")
    return Resources(
        max_parallel=max_parallel,
        nice=int(data.get("nice", 10)),
        validation_timeout=int(data.get("validation_timeout", 1800)),
        max_prompt_bytes=int(data.get("max_prompt_bytes", 512 * 1024)),
        systemd_scope=bool(data.get("systemd_scope", False)),
        cache_dirs=_str_list(data.get("cache_dirs", []),
                             "resources.cache_dirs"),
        container=ContainerLimits(
            image=str(cont.get("image", "pr-watch-sandbox:latest")),
            cpus=(str(cont["cpus"]) if cont.get("cpus") is not None
                  else None),
            memory=(str(cont["memory"]) if cont.get("memory") is not None
                    else None),
            pids=(int(cont["pids"]) if cont.get("pids") is not None
                  else None),
        ))


def _watched(raw: Any) -> tuple[WatchedRepo, ...]:
    _require(isinstance(raw, (list, tuple)),
             "'watched_repos' must be a list")
    repos = []
    for i, entry in enumerate(raw, 1):
        _require(isinstance(entry, dict) and entry.get("repo"),
                 f"watched_repos[{i}]: missing 'repo'")
        sandbox = str(entry.get("sandbox", "bwrap"))
        _require(sandbox in VALID_SANDBOXES,
                 f"watched_repos[{i}].sandbox must be one of "
                 f"{VALID_SANDBOXES}")
        repos.append(WatchedRepo(
            name=str(entry["repo"]),
            auto_approve=bool(entry.get("auto_approve", False)),
            sandbox=sandbox,
            validate_command=_str_list(
                entry.get("validate_command", []),
                f"watched_repos[{i}].validate_command")))
    return tuple(repos)


def load(path: Path | None = None) -> Config:
    """Load ``config.yaml``. Raises ConfigError on missing/malformed."""
    path = (path or DEFAULT_CONFIG_PATH).expanduser()
    _require(path.exists(), f"config file not found: {path}")
    try:
        data = yaml.safe_load(path.read_text()) or {}
    except (yaml.YAMLError, OSError) as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc
    _require(isinstance(data, dict), f"{path}: top level must be a mapping")
    _require(data.get("github_user"),
             f"{path}: 'github_user' is required (FR-W1 assignee filter)")
    poll = int(data.get("poll_interval", 120))
    _require(poll >= MIN_POLL_INTERVAL,
             f"poll_interval must be >= {MIN_POLL_INTERVAL}")
    return Config(
        github_user=str(data["github_user"]),
        poll_interval=poll,
        adaptive_poll=bool(data.get("adaptive_poll", False)),
        poll_max=max(int(data.get("poll_max", 4 * poll)), poll),
        env_file=_expand(str(data.get("env_file", DEFAULT_ENV_FILE))),
        state_dir=_expand(str(data.get("state_dir", DEFAULT_STATE_DIR))),
        cache_dir=_expand(str(data.get("cache_dir", DEFAULT_CACHE_DIR))),
        state_ttl_days=int(data.get("state_ttl_days", 30)),
        metrics_ttl_days=int(data.get("metrics_ttl_days", 90)),
        agent=_agent(data.get("agent")),
        resources=_resources(data.get("resources")),
        watched_repos=_watched(data.get("watched_repos", [])))


def parse_env_file(path: Path) -> dict[str, str]:
    """FR-A2 — minimal KEY=VALUE reader. Tolerates quotes and comments;
    malformed lines and invalid keys are skipped. Never logged."""
    out: dict[str, str] = {}
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] \
                and value[0] in "\"'":
            value = value[1:-1]
        else:
            value = value.split("#", 1)[0].strip()
        if _ENV_KEY_RE.fullmatch(key):
            out[key] = value
    return out


def runtime_env(env_file: Path | None = None,
                base: dict[str, str] | None = None) -> dict[str, str]:
    """FR-A2/A3 — env for gh/git/agent subprocesses: env_file fills
    gaps, the real process environment wins. Values never logged."""
    file_vars = {}
    if env_file and env_file.exists():
        file_vars = parse_env_file(env_file)
    file_vars.update(dict(base if base is not None else os.environ))
    return file_vars


def step_env(runtime: dict[str, str],
             extra: dict[str, str] | None = None) -> dict[str, str]:
    """FR-D5 — scrubbed allowlist env for validation steps; secrets in
    ``runtime`` never leak through. ``extra`` adds sandbox-specific
    overrides (e.g. a private HOME)."""
    env = {k: runtime[k] for k in _STEP_ENV_ALLOWLIST if k in runtime}
    env.update(extra or {})
    return env
