import hashlib

import pytest

from xrefkit_skills_project_management.progress_screen import _log


@pytest.mark.parametrize("newline", [b"\n", b"\r\n"])
def test_received_log_parses_native_newlines_and_verifies_original_bytes(tmp_path, newline):
    lines = [b"# Skill Run Log", b"- run_id: `run-1`", b"- work_item_id: `dispatch-1`",
             b"- skill_id: `test_flow`", b"## Skill Load Gate", b"",
             b"- status: `opened_by_xrefkit_skill_run`"]
    data = newline.join(lines)
    path = tmp_path / "run.md"
    path.write_bytes(data)
    receipt = {"skill_run": {"path": path.name, "sha256": hashlib.sha256(data).hexdigest()}}
    assert _log(tmp_path, "dispatch-1", receipt, {"skill": "test_flow"})[1] == "run-1"
    other_newline = b"\n" if newline == b"\r\n" else b"\r\n"
    path.write_bytes(other_newline.join(lines))
    assert _log(tmp_path, "dispatch-1", receipt, {"skill": "test_flow"}) is None
