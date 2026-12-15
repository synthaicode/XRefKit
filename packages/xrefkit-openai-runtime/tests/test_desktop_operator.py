"""Operator controls only change the current profile's admission record."""

from contextlib import closing
import json
import sqlite3

import pytest

from xrefkit_openai_runtime import desktop_launcher


def test_operator_controls_preserve_saved_work(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    monkeypatch.setattr(desktop_launcher.host, "_background_request",
                        lambda *a, **kw: pytest.fail("operator action contacted provider"))
    profile = tmp_path / "XRefKit"
    profile.mkdir()
    journal = profile / "desktop-runtime.sqlite"
    with closing(sqlite3.connect(journal)) as db, db:
        db.execute("CREATE TABLE saved(result TEXT)")
        db.execute("INSERT INTO saved VALUES ('keep')")
    before = journal.read_bytes()
    for flag, expected, enabled in [("--rollback", "rolled_back", 0), ("--rollback", "rolled_back", 0),
                                    ("--enable", "enabled", 1), ("--enable", "enabled", 1)]:
        assert desktop_launcher.main([flag]) == 0
        assert json.loads(capsys.readouterr().out) == {"status": expected}
        with closing(sqlite3.connect(profile / "desktop-api-host.sqlite")) as db:
            assert db.execute("SELECT id, enabled FROM desktop_admission_v1").fetchall() == [(1, enabled)]
        assert journal.read_bytes() == before


@pytest.mark.parametrize("args", [
    ["--rollback", "--enable"], ["--enable", "--turn-id", "unused"], ["--enable", "--wait-seconds", "5"],
    ["--rollback", "--journal", "elsewhere.sqlite"], ["--rollback", "--rollback"], ["--en"],
])
def test_operator_rejects_mixed_or_abbreviated_arguments(tmp_path, monkeypatch, args):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    with pytest.raises(SystemExit) as rejected:
        desktop_launcher.main(args)
    assert rejected.value.code == 2
    assert list(tmp_path.iterdir()) == []
