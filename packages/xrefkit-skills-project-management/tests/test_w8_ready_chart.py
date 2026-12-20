"""Offline schedule recovery on either side of the history index commit."""

import hashlib
import os
from pathlib import Path

import pytest

from xrefkit_skills_project_management import schedule

from .test_schedule import metadata, plan


@pytest.fixture
def revision(tmp_path):
    root = tmp_path / "history"
    reference = tmp_path / "uninterrupted"
    original = plan()
    for directory in (root, reference):
        schedule.save(directory, original, metadata())
    updated = plan()
    updated["tasks"][0]["duration"] += 1
    second = schedule.save(reference, updated, metadata())
    return root, updated, schedule.read_history(reference), (reference / second["source"]).read_bytes()


def assert_committed(root, expected):
    history = schedule.read_history(root)
    assert history == expected
    for entry in history["entries"]:
        for relative, digest in entry["files"].items():
            artifact = root / relative
            assert artifact.is_file()
            assert hashlib.sha256(artifact.read_bytes()).hexdigest() == digest


def stage_orphan(path, body):
    with path.open("xb") as stream:
        stream.write(body)
        stream.flush()
        os.fsync(stream.fileno())
    # Make a rewrite observable even on filesystems with coarse timestamps.
    os.utime(path, (1_600_000_000, 1_600_000_000))
    return path.stat()


def assert_untouched(path, before, body):
    after = path.stat()
    assert os.path.samestat(before, after)
    assert after.st_mtime_ns == before.st_mtime_ns
    assert path.read_bytes() == body


def test_retry_reuses_synced_plan_in_place(revision):
    root, updated, expected, body = revision
    first, second = expected["entries"]
    orphan = root / second["source"]
    before = stage_orphan(orphan, body)
    assert not (root / second["chart"]).exists()
    assert schedule.read_history(root)["entries"] == [first]

    assert schedule.save(root, updated, metadata()) == second
    assert_untouched(orphan, before, body)
    assert_committed(root, expected)


@pytest.mark.parametrize("conflict", ["source", "chart"])
def test_retry_preserves_conflicting_orphan_and_prior_history(revision, conflict):
    root, updated, expected, body = revision
    prior = schedule.read_history(root)
    index = root / "gantt-history.json"
    original_index = index.read_bytes()
    second = expected["entries"][1]
    source = root / second["source"]
    chart = root / second["chart"]
    if conflict == "source":
        body += b" "  # Same JSON value, different bytes.
    before = stage_orphan(source, body)
    if conflict == "chart":
        chart_before = stage_orphan(chart, b"existing chart")

    with pytest.raises(FileExistsError):
        schedule.save(root, updated, metadata())

    assert_untouched(source, before, body)
    if conflict == "chart":
        assert_untouched(chart, chart_before, b"existing chart")
    else:
        assert not chart.exists()
    assert index.read_bytes() == original_index
    assert_committed(root, prior)


def test_interrupt_after_index_replacement_preserves_committed_files(revision, monkeypatch):
    root, updated, expected, _ = revision
    replace = os.replace

    def replace_then_interrupt(src, dst):
        replace(src, dst)
        if Path(dst) == root.resolve() / "gantt-history.json":
            raise KeyboardInterrupt("index replaced")

    with monkeypatch.context() as patch:
        patch.setattr(schedule.os, "replace", replace_then_interrupt)
        with pytest.raises(KeyboardInterrupt, match="index replaced"):
            schedule.save(root, updated, metadata())

    assert_committed(root, expected)
