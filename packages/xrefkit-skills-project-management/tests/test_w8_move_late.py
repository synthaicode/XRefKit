"""Service.retire_unsent(executionID, **args) requires final witness history
to equal prior history plus the exact authorized record at the old generation.
On mismatch, raise PermissionError and roll back before checkpoint("before_anchor_commit").
"""

from contextlib import closing
import sqlite3

import pytest

from .test_w8_move_ledger import denied, enrolled, offline as offline, retirement


@pytest.mark.parametrize("fault", [
    "DELETE FROM audit",
    "UPDATE audit SET record=json_set(record, '$.reason', 'changed')",
])
def test_late_audit_loss(tmp_path, fault):
    job = enrolled(tmp_path)
    write, _ = retirement(job)
    with closing(sqlite3.connect(job.witness.path)) as db, db:
        db.execute(f"""
            CREATE TRIGGER lose_append AFTER UPDATE OF generation ON witness
            BEGIN
                {fault} WHERE generation = OLD.generation;
            END
        """)

    hits = []
    job.checkpoint = hits.append
    denied(job, write)
    assert "after_audit_insert" in hits
    assert "before_anchor_commit" not in hits
