"""PM coordination remains available with the learning provider absent."""
import json
import sys
from unittest.mock import patch

import pytest


class MissingBrownfield:
    def __init__(self):
        self.attempts = []

    def find_spec(self, fullname, path, target=None):
        if fullname == "xrefkit_skills_brownfield":
            self.attempts.append(fullname)
            raise ModuleNotFoundError(f"No module named {fullname!r}", name=fullname)


def test_only_delegation_requires_brownfield(tmp_path, capsys, monkeypatch):
    blocker = MissingBrownfield()
    monkeypatch.setattr(sys, "meta_path", [blocker, *sys.meta_path])
    # Other collected PM suites can have imported both entry points already.
    with patch.dict(sys.modules):
        for name in tuple(sys.modules):
            if name.partition(".")[0] in {"xrefkit_skills_project_management", "xrefkit_skills_brownfield"}:
                del sys.modules[name]
        from xrefkit_skills_project_management import agreement_handoff, process

        root = str(tmp_path)
        assert process.main(["history", root]) == 0
        assert json.loads(capsys.readouterr().out) == []
        with pytest.raises(SystemExit) as error:
            process.main(["current", root])
        assert error.value.code == 2
        assert "no approved process master" in capsys.readouterr().err
        assert blocker.attempts == []

        policy = tmp_path / "policy.md"
        policy.write_text("Keep the approved baseline.")
        record = tmp_path / "sources.json"
        record.write_text('{"sources": []}')
        ref = {"xid": "123456789ABC", "content_hash": "a" * 64}
        provider = "xrefkit-skills-brownfield"
        with pytest.raises(ValueError, match=provider):
            agreement_handoff.prepare(tmp_path, "schedule", [ref])
        for argv in (
            ["inspect-artifacts", "--rule", str(policy)],
            ["extract-agreements", root, str(record), "--domain", "schedule", "--host", "offline"],
            ["list-agreements", root, "--domain", "schedule"],
            ["show-agreement", root, ref["xid"], ref["content_hash"], "--domain", "schedule"],
        ):
            with pytest.raises(SystemExit) as error:
                process.main(argv)
            assert error.value.code == 2
            output = capsys.readouterr()
            assert provider in output.err and not output.out
        assert process.main(["history", root]) == 0
        assert json.loads(capsys.readouterr().out) == []
