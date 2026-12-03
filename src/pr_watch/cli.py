"""pr-watch entrypoint — run|once|status|dry-run (SPEC.md FR-S3/S4).

Only ``status`` is wired so far; the remaining commands land as their
FR sections are implemented.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from . import config as cfg
from . import watcher
from .state import State


def _status(conf: cfg.Config) -> int:
    print(f"github_user:    {conf.github_user}")
    print(f"poll_interval:  {conf.poll_interval}s"
          + (" (adaptive)" if conf.adaptive_poll else ""))
    print(f"agent:          {conf.agent.preset}"
          f" (model {conf.agent.model}, timeout {conf.agent.timeout}s)")
    envf = conf.env_file
    if envf.exists():
        n = len(cfg.parse_env_file(envf))
        print(f"env_file:       {envf} ({n} var(s), values hidden)")
    else:
        print(f"env_file:       {envf} (absent)")
    print(f"watched repos ({len(conf.watched_repos)}):")
    for r in conf.watched_repos:
        print(f"  - {r.name}  sandbox={r.sandbox}"
              f" auto_approve={r.auto_approve}")

    state = State(conf.state_dir)
    pending = state.pending()
    print(f"queue ({len(pending)} pending):")
    for r in pending:
        print(f"  * {r.repo}#{r.pr}  {r.sha7}  {r.status}")
    done = [r for r in state.records() if r.terminal]
    print(f"last results ({len(done)}):")
    for r in done[:10]:
        verdict = r.result.get("verdict", "")
        print(f"  - {r.repo}#{r.pr}  {r.sha7}  {r.status}"
              f"  {verdict}  {r.run_at}")
    return 0


def _poll_report(conf: cfg.Config, env: dict[str, str],
                 state: State) -> int:
    """One FR-W poll pass. Validation of candidates lands with FR-C/D."""
    candidates, err = watcher.poll(conf, env, state)
    if err:
        print(f"poll error: {err}", file=sys.stderr)
        return 1
    if not candidates:
        print("no PRs pending validation")
        return 0
    print(f"{len(candidates)} PR(s) pending validation:")
    for c in candidates:
        print(f"  * {c.repo}#{c.pr}  {c.head_sha[:7]}  {c.title}")
    return 0


def _run_loop(conf: cfg.Config, env: dict[str, str],
              state: State) -> int:
    """FR-S3 daemon loop with FR-W5 adaptive backoff."""
    idle = 0
    print("pr-watch run — polling "
          f"every {conf.poll_interval}s; Ctrl-C to stop")
    try:
        while True:
            candidates, err = watcher.poll(conf, env, state)
            if err:
                print(f"poll error: {err}", file=sys.stderr)
            elif candidates:
                idle = -1
                print(f"{len(candidates)} PR(s) pending:")
                for c in candidates:
                    print(f"  * {c.repo}#{c.pr}  {c.head_sha[:7]}"
                          f"  {c.title}")
            idle += 1
            time.sleep(watcher.next_interval(conf, idle))
    except KeyboardInterrupt:
        print("\nstopped")
        return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="pr-watch", description=__doc__.splitlines()[0])
    parser.add_argument("--config", type=Path, default=None,
                        help="config.yaml path "
                             f"(default {cfg.DEFAULT_CONFIG_PATH})")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="config summary + queue (FR-S4)")
    sub.add_parser("once", help="one poll+validation pass (FR-S3)")
    sub.add_parser("run", help="daemon loop (FR-S3)")
    dry = sub.add_parser("dry-run",
                         help="validate a PR without publishing (FR-S4)")
    dry.add_argument("pr", help="owner/repo#number")
    args = parser.parse_args(argv)

    try:
        conf = cfg.load(args.config)
    except cfg.ConfigError as exc:
        print(f"pr-watch: {exc}", file=sys.stderr)
        return 2

    env = cfg.runtime_env(conf.env_file)
    if args.command == "status":
        return _status(conf)
    state = State(conf.state_dir)
    if args.command == "once":
        return _poll_report(conf, env, state)
    if args.command == "run":
        return _run_loop(conf, env, state)
    print(f"pr-watch: '{args.command}' is not implemented yet",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
