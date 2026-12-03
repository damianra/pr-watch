"""FR-S — state persistence, dedup, locking, pruning."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from pr_watch import state as st


@pytest.fixture
def s(tmp_path):
    return st.State(tmp_path)


def test_needs_validation_flow(s):
    assert s.needs_validation("a/b", 1, "sha1")           # never seen
    rec = s.start_run("a/b", 1, "sha1")
    assert s.needs_validation("a/b", 1, "sha1")            # in flight
    s.finish(rec, st.STATUS_APPROVE, {"verdict": "approve"})
    assert not s.needs_validation("a/b", 1, "sha1")        # terminal
    assert s.needs_validation("a/b", 1, "sha2")            # new head
    assert s.needs_validation("a/b", 2, "sha1")            # other PR


def test_error_is_terminal(s):
    rec = s.start_run("a/b", 1, "sha1")
    s.finish(rec, st.STATUS_ERROR, {})
    assert not s.needs_validation("a/b", 1, "sha1")        # FR-P3 final


def test_roundtrip(s, tmp_path):
    rec = s.start_run("a/b", 7, "abc123")
    s.finish(rec, st.STATUS_CHANGES,
             {"verdict": "changes_required", "findings_count": 2})
    s2 = st.State(tmp_path)
    rec2 = s2.record("a/b", 7)
    assert rec2.head_sha == "abc123"
    assert rec2.status == st.STATUS_CHANGES
    assert rec2.result["findings_count"] == 2
    assert not (tmp_path / "state.tmp").exists()           # atomic


def test_crash_recovery_reenqueues(s, tmp_path):
    s.start_run("a/b", 1, "sha1")                          # dies here
    s2 = st.State(tmp_path)                                # reload
    rec = s2.record("a/b", 1)
    assert rec.status == st.STATUS_INTERRUPTED
    assert s2.needs_validation("a/b", 1, "sha1")           # not terminal


def test_pending_and_records(s):
    s.start_run("a/b", 1, "sha1")
    s.finish(s.start_run("a/b", 2, "sha2"), st.STATUS_APPROVE, {})
    assert [r.pr for r in s.pending()] == [1]
    assert len(s.records()) == 2


def test_prune_drops_old_terminal(s):
    old = (datetime.now(timezone.utc) - timedelta(days=60)).isoformat()
    rec = s.start_run("a/b", 1, "sha1")
    s.finish(rec, st.STATUS_APPROVE, {})
    rec.run_at = old                                     # age it
    s.save()
    s.start_run("a/b", 2, "sha2")                          # fresh pending
    assert s.prune(ttl_days=30) == 1
    assert s.record("a/b", 1) is None
    assert s.record("a/b", 2) is not None                  # pending kept


def test_repo_lock_exclusive(s, tmp_path):
    with s.repo_lock("a/b"):
        with pytest.raises(st.RepoBusy):
            with s.repo_lock("a/b"):
                pass
    with s.repo_lock("a/b"):                             # released
        pass
    with s.repo_lock("other/repo"):                        # different repo ok
        pass
