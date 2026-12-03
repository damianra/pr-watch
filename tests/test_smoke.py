"""Seed test so CI has something real to run before modules land."""

import re

import pr_watch


def test_version_is_semver():
    assert re.fullmatch(r"\d+\.\d+\.\d+", pr_watch.__version__)
