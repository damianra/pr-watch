"""FR-A/FR-D5 — config + env handling tests."""

from __future__ import annotations

import pytest

from pr_watch import config as cfg


@pytest.fixture
def env_file(tmp_path):
    p = tmp_path / ".env"
    p.write_text(
        "# comment line\n"
        "GH_TOKEN=ghp_secret_123\n"
        'QUOTED="has # hash inside"\n'
        "INLINE=value # trailing comment\n"
        "NOT_A_LINE\n"
        "9BAD=invalid key\n"
        "\n")
    return p


def test_parse_env_file(env_file):
    env = cfg.parse_env_file(env_file)
    assert env["GH_TOKEN"] == "ghp_secret_123"
    assert env["QUOTED"] == "has # hash inside"
    assert env["INLINE"] == "value"
    assert "9BAD" not in env and "NOT_A_LINE" not in env


def test_runtime_env_real_env_wins(env_file):
    env = cfg.runtime_env(env_file,
                          base={"GH_TOKEN": "from_env", "OTHER": "x"})
    assert env["GH_TOKEN"] == "from_env"   # base wins over file
    assert env["QUOTED"] == "has # hash inside"  # file fills gaps
    assert env["OTHER"] == "x"


def test_step_env_scrubs_secrets(env_file):
    runtime = cfg.runtime_env(env_file, base={"PATH": "/usr/bin",
                                              "HOME": "/root"})
    env = cfg.step_env(runtime, extra={"HOME": "/tmp/private"})
    assert env["PATH"] == "/usr/bin"
    assert env["HOME"] == "/tmp/private"     # sandbox-private override
    assert "GH_TOKEN" not in env             # FR-D5: no secrets in steps


def _write_config(tmp_path, body: str):
    p = tmp_path / "config.yaml"
    p.write_text(body)
    return p


def test_load_minimal_defaults(tmp_path):
    path = _write_config(tmp_path, "github_user: octocat\n")
    conf = cfg.load(path)
    assert conf.github_user == "octocat"
    assert conf.poll_interval == 120
    assert conf.agent.preset == "devin"
    assert conf.agent.skip_on_required_failure is True
    assert conf.resources.max_parallel == 1
    assert conf.watched_repos == ()


def test_load_full(tmp_path):
    path = _write_config(tmp_path, """
github_user: octocat
poll_interval: 60
agent:
  preset: custom
  argv: [my-llm, run, --prompt-file, "{prompt_file}"]
  prompt_via: file
resources:
  cache_dirs: [/cache/pnpm]
  container: {cpus: "1.5", memory: 2g, pids: 128}
watched_repos:
  - repo: acme/app
    auto_approve: true
    sandbox: none
    validate_command: [make, test]
""")
    conf = cfg.load(path)
    repo = conf.watched_repos[0]
    assert (repo.name, repo.auto_approve, repo.sandbox) == \
        ("acme/app", True, "none")
    assert repo.validate_command == ("make", "test")
    assert conf.agent.argv[0] == "my-llm"
    assert conf.resources.container.cpus == "1.5"
    assert conf.resources.cache_dirs == ("/cache/pnpm",)


def test_load_errors(tmp_path):
    with pytest.raises(cfg.ConfigError):
        cfg.load(tmp_path / "missing.yaml")
    with pytest.raises(cfg.ConfigError, match="github_user"):
        cfg.load(_write_config(tmp_path, "poll_interval: 60\n"))
    with pytest.raises(cfg.ConfigError, match=">= 30"):
        cfg.load(_write_config(tmp_path,
                               "github_user: x\npoll_interval: 5\n"))
    with pytest.raises(cfg.ConfigError, match="preset"):
        cfg.load(_write_config(
            tmp_path, "github_user: x\nagent: {preset: bogus}\n"))
    with pytest.raises(cfg.ConfigError, match="custom.*argv"):
        cfg.load(_write_config(
            tmp_path, "github_user: x\nagent: {preset: custom}\n"))
    with pytest.raises(cfg.ConfigError, match="sandbox"):
        cfg.load(_write_config(
            tmp_path,
            "github_user: x\nwatched_repos:\n"
            "  - {repo: a/b, sandbox: vms}\n"))
