"""Desktop parent intake. Use the private home and trusted host of pm_chat_mcp."""

from contextlib import closing, contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import pm_chat, pm_chat_mcp


PACK = ("packages/xrefkit-skills-project-management/src/"
        "xrefkit_skills_project_management/skills/packs/project-management/pack.md")
POLICY = """親のあなたが今回のユーザーの依頼を判断し、回答や作業の前に evaluate_pm を一度呼んでください。
別の AI に判断を委ねないでください。evaluation には classification と action、必要な場合だけ scope または case を文字列で指定します。
通常の質問や説明だけなら ANSWER_ONLY / none とし、新規案件を作らないでください。
意図や対象が不明なら CLARIFY / none とし、ユーザーに確認してください。
案件の作業依頼は PM_REQUIRED、質問と作業の両方なら MIXED です。
新規は new と scope（依頼の範囲）、継続は continue を使います。
t10 はユーザーが今回 T10 の実行を明示した場合だけです。引用、質問、否定は対象外です。
continue と t10 の case は今回指定された案件 UUID に限り、同じチャットの案件を暗黙に選ぶ場合は省略します。
案件の処理はツールに任せ、denied、hold、needs_choice では再実行せず、結果を伝えてください。"""


@contextmanager
def _transaction(home):
    pm_chat._directory(home, private=True)
    path = home / ".pm_gateway.sqlite3"
    for suffix in ("", "-journal", "-wal", "-shm"):
        candidate = path.with_name(path.name + suffix)
        if os.path.lexists(candidate):
            pm_chat._file(candidate)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS turns (
            session_id TEXT, turn_id TEXT, prompt TEXT NOT NULL, snapshot TEXT NOT NULL,
            skill BLOB NOT NULL, collision INTEGER DEFAULT 0, decision TEXT, result TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(session_id, turn_id))""")
        db.execute("""CREATE TABLE IF NOT EXISTS pre_model_request (
            session_id TEXT, turn_id TEXT, agent_id TEXT, agent_type TEXT, model TEXT,
            timestamp TEXT DEFAULT CURRENT_TIMESTAMP)""")
        yield db


def _snapshot(chat, turn, prompt, skill):
    from xrefkit.mcp.gateway import prepare_gateway

    def source(kind, path, data):
        return dict(id=kind, kind=kind, path=path, bytes=len(data), sha256=sha256(data).hexdigest())

    return prepare_gateway(dict(
        version=1, request_id=f"{chat}/{turn}", revision=1, environment="codex-desktop",
        instruction=prompt, sources=[
            source("instruction", "UserPromptSubmit", prompt.encode("utf-8")),
            source("skill", PACK, skill),
        ],
    ))


def _parent(data):
    for key in ("agent_id", "agent_type", "agentId", "agentType", "parent_thread_id"):
        pm_chat._require(data.get(key) in (None, ""))
    pm_chat._require(data.get("is_subagent", False) is False)


def hook(home: Path, event: dict) -> dict:
    try:
        name = event["hook_event_name"]
        chat = pm_chat._uuid(event["session_id"])
        turn = event["turn_id"]
        pm_chat._require(type(turn) is str and turn.strip())
        if name == "PreModelRequest":
            with _transaction(home) as db:
                db.execute("""INSERT INTO pre_model_request
                    (session_id,turn_id,agent_id,agent_type,model) VALUES (?,?,?,?,?)""",
                    (chat, turn, event.get("agent_id"), event.get("agent_type"), event.get("model")))
            return {}
        pm_chat._require(name == "UserPromptSubmit")
        _parent(event)
        prompt = event["prompt"]
        pm_chat._require(type(prompt) is str)
        with _transaction(home) as db:
            row = db.execute("SELECT prompt, collision FROM turns WHERE session_id=? AND turn_id=?",
                             (chat, turn)).fetchone()
            if row:
                if row != (prompt, 0):
                    db.execute("UPDATE turns SET collision=1 WHERE session_id=? AND turn_id=?",
                               (chat, turn))
                    return {}
            else:
                pm_chat._require(prompt.strip())
                skill = (ROOT / PACK).read_bytes()
                snapshot = _snapshot(chat, turn, prompt, skill)
                db.execute("""INSERT INTO turns (session_id,turn_id,prompt,snapshot,skill)
                              VALUES (?,?,?,?,?)""",
                           (chat, turn, prompt, json.dumps(snapshot, ensure_ascii=False), skill))
        return dict(hookSpecificOutput=dict(hookEventName=name, additionalContext=POLICY))
    except (KeyError, TypeError, ValueError, OSError, sqlite3.Error):
        return {}


def _binding(meta):
    pm_chat._require(isinstance(meta, dict))
    nested = meta.get("x-codex-turn-metadata", {})
    if isinstance(nested, str):
        nested = json.loads(nested, object_pairs_hook=pm_chat_mcp._unique_object)
    pm_chat._require(isinstance(nested, dict))
    _parent(meta)
    _parent(nested)
    chat = pm_chat_mcp._identity(meta, nested, "threadId", "codex/thread-id", "thread_id",
                                 require_top=True)
    turn = pm_chat_mcp._identity(meta, nested, "turnId", "codex/turn-id", "turn_id")
    return pm_chat._uuid(chat), turn


_CASE = re.compile(r"(?<![0-9a-f-])[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}(?![0-9a-f-])", re.I)


def _decision(prompt, evaluation):
    require = pm_chat._require
    require(type(evaluation) is dict and evaluation.keys() <= {"classification", "action", "case", "scope"})
    require(all(type(v) is str and "\x00" not in v for v in evaluation.values()))
    kind, action = evaluation["classification"], evaluation["action"]
    case, scope = evaluation.get("case", ""), evaluation.get("scope", "")
    if kind in ("ANSWER_ONLY", "CLARIFY"):
        require(action == "none" and not case and not scope)
    else:
        require(kind in ("PM_REQUIRED", "MIXED"))
        if action == "new":
            require(not case and scope.strip())
        else:
            require(action in ("continue", "t10") and not scope)
            ids = set(_CASE.findall(prompt))
            require(ids == ({pm_chat._uuid(case)} if case else set()))
            if action == "t10":
                target = re.escape(case)
                prefix = rf"(?:案件\s*)?{target}\s*(?:の|で|について)?\s*" if case else ""
                suffix = rf"\s+for\s+(?:case\s+)?{target}" if case else ""
                require(re.fullmatch(
                    rf"(?:{prefix}T10\s*を\s*実行してください|Run\s+T10(?:\s+now)?{suffix})[。.!！]?",
                    prompt.strip(), re.I))
    return dict(classification=kind, action=action, case=case, scope=scope)


def evaluate(home, meta, evaluation) -> dict:
    try:
        chat, turn = _binding(meta)
        key = (chat, turn)
        with _transaction(home) as db:
            row = db.execute("""SELECT prompt,decision,result FROM turns
                                WHERE session_id=? AND turn_id=? AND collision=0""", key).fetchone()
            if not row:
                return dict(status="denied")
            prompt, previous, result = row
            decision = _decision(prompt, evaluation)
            encoded = json.dumps(decision, ensure_ascii=False)
            if previous is not None:
                if previous != encoded:
                    return dict(status="denied")
                return json.loads(result) if result else dict(
                    status="hold", classification=decision["classification"])

            kind, action = decision["classification"], decision["action"]
            response = None
            if action == "none":
                response = dict(classification=kind,
                                status="answered" if kind == "ANSWER_ONLY" else "clarify")
            db.execute("UPDATE turns SET decision=?, result=? WHERE session_id=? AND turn_id=?",
                       (encoded, json.dumps(response) if response else None, *key))
    except (KeyError, TypeError, ValueError, OSError, sqlite3.Error):
        return dict(status="denied")

    # The committed decision is irreversible. Missing results never authorize retry.
    if response:
        return response
    try:
        outcome = pm_chat_mcp._run_worker(home, chat, action, decision["case"], decision["scope"])
        response = dict(outcome, classification=kind)
    except Exception:
        response = dict(status="hold", classification=kind)
    try:
        with _transaction(home) as db:
            db.execute("UPDATE turns SET result=? WHERE session_id=? AND turn_id=?",
                       (json.dumps(response, ensure_ascii=False), *key))
            state = db.execute("SELECT collision FROM turns WHERE session_id=? AND turn_id=?", key)
            if state.fetchone() != (0,):
                return dict(status="hold")
        return response
    except (TypeError, ValueError, OSError, sqlite3.Error):
        return dict(status="hold")


def build_server(home):
    from mcp.server.fastmcp import Context, FastMCP

    server = FastMCP("pm_gateway")

    @server.tool()
    def evaluate_pm(ctx: Context, evaluation: dict) -> dict:
        """Submit the Desktop parent's classification, action and optional case or scope."""
        meta = ctx.request_context.meta
        return evaluate(home, meta.model_dump() if meta else {}, evaluation)

    return server


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[2:] not in ([], ["hook"]) or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("expected ABS_HOME [hook]")
    home = Path(sys.argv[1])
    if len(sys.argv) == 3:
        try:
            event = json.load(sys.stdin, object_pairs_hook=pm_chat_mcp._unique_object)
        except ValueError:
            event = {}
        print(json.dumps(hook(home, event)))
    else:
        build_server(home).run(transport="stdio")
