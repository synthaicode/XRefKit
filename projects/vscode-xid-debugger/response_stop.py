"""Keep an explicit VS Code Stop durable across all rounds of a request."""
from contextlib import closing
import sqlite3
from uuid import UUID

from xrefkit_openai_runtime.desktop_host import authenticated_owner


_TABLE = 'vscode_request_stop_v1'


def record_request_stop(journal, thread, turn):
    owner = authenticated_owner()
    if not owner or any(type(value) is not str or str(UUID(value)) != value for value in (thread, turn)):
        raise ValueError('runtime_stop_unconfirmed')
    with closing(sqlite3.connect(journal)) as db, db:
        db.execute(f"""
            CREATE TABLE IF NOT EXISTS {_TABLE} (
                owner TEXT NOT NULL, thread TEXT NOT NULL, turn TEXT NOT NULL,
                stopped_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (owner, thread, turn)
            )
        """)
        db.execute(f"INSERT OR IGNORE INTO {_TABLE}(owner, thread, turn) VALUES (?, ?, ?)",
                   (owner, thread, turn))


def request_stopped(journal, owner, thread, turn):
    if not journal.is_file():
        return False
    with closing(sqlite3.connect(journal.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        return bool(
            db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (_TABLE,)).fetchone()
            and db.execute(f"SELECT 1 FROM {_TABLE} WHERE owner=? AND thread=? AND turn=?",
                           (owner, thread, turn)).fetchone()
        )
