"""pr-watch entrypoint — run|once|status|dry-run (SPEC.md FR-S3/S4).

Only ``status`` is wired so far; the remaining commands land as their
FR sections are implemented.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import config as cfg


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
    print("queue: state tracking not implemented yet (FR-S1)")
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

    if args.command == "status":
        return _status(conf)
    print(f"pr-watch: '{args.command}' is not implemented yet",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
