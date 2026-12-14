"""Local editor observations must leave PM evidence and decisions intact."""

import hashlib
import json
import sys
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

import pytest

from xrefkit.dashboard_pm import attach_editor


START = 1_800_000_000_000


@pytest.fixture
def project(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    root = tmp_path / "計画"
    root.mkdir()
    task = dict(dispatch_id="dispatch-1", run_id="pm-1", log_available=True,
                state="running", label="実行中", related_runs=[], outputs=["report"])
    snapshot = dict(approved=True, plan_hash="a" * 64, stages=[[task]],
                    milestones=[{"state": "planned"}])
    payload = json.dumps([str(root.resolve()), snapshot["plan_hash"], "dispatch-1", "pm-1"],
                         ensure_ascii=False, separators=(",", ":"))
    code = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return root, snapshot, home / ".xrefkit-vscode" / code


def observation(directory, **changes):
    row = dict(code=directory.name, requestId=str(uuid4()), state="Completed",
               startedAt=START, updatedAt=START + 50, endedAt=START + 50,
               stopRequestedAt=START + 40, waits=[{"at": START + 10, "reason": "decision"}])
    return {**row, **changes}


def save(directory, row):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (row["requestId"] + ".json")
    path.write_text(json.dumps(row), encoding="utf-8")
    return path


def test_only_matching_task_gets_observation_and_pm_remains_authoritative(project):
    root, snapshot, directory = project
    task = snapshot["stages"][0][0]
    snapshot["stages"][0].append(dict(task, dispatch_id="dispatch-2"))
    snapshot["stages"].append([dict(task, run_id="pm-2")])
    expected = deepcopy(snapshot)
    history = root / "process-history.json"
    history.write_bytes(b"[]")
    assert attach_editor(root, deepcopy(snapshot))["stages"][0][0]["editor_runs"] == []
    row = observation(directory)
    save(directory, row)
    result = attach_editor(root, snapshot)
    (first, sibling), (retry,) = result["stages"]
    assert first["editor_code"] == directory.name
    assert first["editor_runs"] == [row]
    assert sibling["editor_runs"] == retry["editor_runs"] == []
    assert len({node["editor_code"] for node in (first, sibling, retry)}) == 3
    for view in (deepcopy(result), deepcopy(snapshot)):
        for stage in view["stages"]:
            for node in stage:
                node.pop("editor_code", None)
                node.pop("editor_runs", None)
        assert view == expected
    assert history.read_bytes() == b"[]"
    assert list(root.iterdir()) == [history]


def test_other_projects_and_plan_versions_cannot_reuse_a_link(project):
    root, snapshot, directory = project
    save(directory, observation(directory))
    other = root.parent / "other"
    other.mkdir()
    for location, plan in [(other, snapshot), (root, dict(snapshot, plan_hash="c" * 64))]:
        node = attach_editor(location, deepcopy(plan))["stages"][0][0]
        assert node["editor_code"] != directory.name
        assert node["editor_runs"] == []


def test_all_public_states_and_wait_reasons_round_trip(project):
    root, snapshot, directory = project
    waits = [dict(reason=reason, at=START + i) for i, reason in enumerate(
        ["share", "command", "edit", "test", "preview", "decision"])]
    rows = []
    for state in ["Pending", "Running", "Waiting", "AwaitingDecision", "Paused",
                  "Completed", "Failed", "Cancelled", "Unknown"]:
        terminal = state in {"Completed", "Failed", "Cancelled", "Unknown"}
        row = observation(directory, state=state, waits=[] if state == "Pending" else waits,
                          endedAt=START + 50 if terminal else None, stopRequestedAt=None)
        save(directory, row)
        rows.append(row)
    runs = attach_editor(root, snapshot)["stages"][0][0]["editor_runs"]
    assert len(runs) == len(rows)
    assert all(row in runs for row in rows)


@pytest.mark.parametrize("field,value", [
    ("approved", False), ("log_available", False),
    ("dispatch_id", ""), ("dispatch_id", None), ("run_id", ""), ("run_id", None),
])
def test_ineligible_task_has_no_link(project, field, value):
    root, snapshot, directory = project
    save(directory, observation(directory))
    target = snapshot if field == "approved" else snapshot["stages"][0][0]
    expected = deepcopy(snapshot)
    linked = attach_editor(root, snapshot)
    assert linked["stages"][0][0]["editor_runs"]
    target[field] = value
    (expected if field == "approved" else expected["stages"][0][0])[field] = value
    assert attach_editor(root, snapshot) == expected


def test_latest_ten_valid_requests_by_update_time(project):
    root, snapshot, directory = project
    rows = [observation(directory, updatedAt=START + 100 + i, state="AwaitingDecision",
                        endedAt=None, stopRequestedAt=None) for i in range(12)]
    for row in rows[::2] + rows[1::2]:
        save(directory, row)
    save(directory, observation(directory, updatedAt=START + 200, goal="private"))
    runs = attach_editor(root, snapshot)["stages"][0][0]["editor_runs"]
    assert runs == rows[-10:][::-1]


def test_invalid_files_do_not_leak_or_hide_valid_sibling(project):
    root, snapshot, directory = project
    valid = observation(directory, state="Cancelled")
    save(directory, valid)
    for changes in [
        dict(code="b" * 64), dict(requestId="aaaaaaaa-aaaa-1aaa-8aaa-aaaaaaaaaaaa"),
        dict(requestId="AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA"),
        dict(requestId="aaaaaaaa-aaaa-4aaa-0aaa-aaaaaaaaaaaa"),
        dict(state="done"), dict(startedAt=True), dict(updatedAt="private"),
        dict(state="Completed", endedAt=None), dict(state="Running", endedAt=START + 50),
        dict(waits=[dict(at=START + 49, reason="test")], endedAt=START + 45),
        dict(endedAt=1.5), dict(stopRequestedAt=False), dict(log="private"),
        dict(waits="private"), dict(waits=[dict(at=START, reason="private")]),
        dict(waits=[dict(at=START, reason="edit", path="private")]),
        dict(waits=[dict(at=True, reason="test")]),
        dict(waits=[dict(at=START + i, reason="command") for i in range(11)]),
    ]:
        save(directory, observation(directory, **changes))
    missing = observation(directory)
    del missing["stopRequestedAt"]
    save(directory, missing)
    save(directory, observation(directory)).rename(directory / f"{uuid4()}.json")
    (directory / f"{uuid4()}.json").write_bytes(b"{")
    (directory / f"{uuid4()}.json").write_bytes(b"\xff")
    result = attach_editor(root, snapshot)
    assert result["stages"][0][0]["editor_runs"] == [valid]
    assert "private" not in json.dumps(result)


@pytest.mark.parametrize("component", ["store", "code", "file"])
def test_does_not_follow_links(project, component):
    root, snapshot, directory = project
    file = save(directory, observation(directory))
    link = {"store": directory.parent, "code": directory, "file": file}[component]
    target = link.rename(root.parent / "elsewhere")
    try:
        link.symlink_to(target, target_is_directory=target.is_dir())
    except (OSError, NotImplementedError) as exc:
        if sys.platform != "win32" or not target.is_dir():
            pytest.skip(f"symlinks unavailable: {exc}")
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    assert attach_editor(root, snapshot)["stages"][0][0]["editor_runs"] == []
