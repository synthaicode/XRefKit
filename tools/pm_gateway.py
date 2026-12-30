"""Desktop parent intake. Use a private home and authenticated host metadata."""

from contextlib import closing, contextmanager
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import pm_chat, pm_chat_mcp, pm_skill_dispatch


PACK = ("packages/xrefkit-skills-project-management/src/"
        "xrefkit_skills_project_management/skills/packs/project-management/pack.md")
POLICY = """親のあなたが今回のユーザーの依頼を判断し、回答や作業の前に evaluate_pm を一度呼んでください。
別の AI に判断を委ねないでください。evaluation には classification と action、必要な場合だけ scope または case を文字列で指定します。
通常の質問や説明だけなら ANSWER_ONLY / none とし、新規案件を作らないでください。
意図や対象が不明なら CLARIFY / none とし、ユーザーに確認してください。
単一の案件の作業依頼は PM_REQUIRED です。MIXED は従来の判断との互換用です。
新規は new と scope（依頼の範囲）、継続は continue を使います。
親のあなたが定型文との一致に頼らず、依頼の意図で判断してください。
テストの収集漏れの確認には review_collection（test_flow/T10）を選びます。
設計の審査には review_design（design_flow/D）を選びます。
審査依頼では classification を PM_REQUIRED とし、classification と action のみを指定してください。
引用、否定、状況確認では ANSWER_ONLY / none を選び、実行しないでください。
曖昧な依頼や複合依頼では CLARIFY / none を選び、実行しないでください。
原文を改変せず、依頼の範囲を広げないでください。審査の受付は実行許可ではありません。
continue の case は今回指定された案件 UUID に限り、同じチャットの案件を暗黙に選ぶ場合は省略します。
案件の処理はツールに任せ、denied、hold、needs_choice では再実行せず、結果を伝えてください。"""


@contextmanager
def _transaction(home):
    pm_chat._directory(home, private=True)
    path = home / ".pm_gateway.sqlite3"
    for suffix in ("", "-journal", "-wal", "-shm"):
        candidate = path.with_name(path.name + suffix)
        try:
            pm_chat._file(candidate)
        except FileNotFoundError:
            pass  # SQLite sidecars may disappear while another writer commits.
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
        db.execute("""CREATE TABLE IF NOT EXISTS submissions (
            session TEXT, turn TEXT, digest TEXT NOT NULL, PRIMARY KEY(session, turn))""")
        db.execute("""CREATE TABLE IF NOT EXISTS case_receipts (
            session TEXT, turn TEXT, receipt TEXT NOT NULL, PRIMARY KEY(session, turn))""")
        db.execute("""CREATE TABLE IF NOT EXISTS events (
            session TEXT, turn TEXT, run TEXT UNIQUE NOT NULL, body TEXT NOT NULL,
            status TEXT NOT NULL, ticket TEXT, receipt TEXT NOT NULL, assignment TEXT,
            PRIMARY KEY(session, turn))""")
        yield db


def _digest(*parts):
    return sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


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
                snapshot = json.dumps(_snapshot(chat, turn, prompt, skill), ensure_ascii=False)
                db.execute("""INSERT INTO turns (session_id,turn_id,prompt,snapshot,skill)
                              VALUES (?,?,?,?,?)""",
                           (chat, turn, prompt, snapshot, skill))
                db.execute("INSERT INTO submissions VALUES (?,?,?)",
                           (chat, turn, _digest(chat, turn, prompt, snapshot, sha256(skill).hexdigest())))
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


_REVIEW_ROUTES = {
    "review_collection": ("test_flow", "T10"),
    "review_design": ("design_flow", "D"),
}


def _decision(prompt, evaluation):
    require = pm_chat._require
    require(type(evaluation) is dict and evaluation.keys() <= {"classification", "action", "case", "scope"})
    require(all(type(v) is str and "\x00" not in v for v in evaluation.values()))
    kind, action = evaluation["classification"], evaluation["action"]
    if action in _REVIEW_ROUTES or action in ("review", "t10"):
        require(evaluation.keys() == {"classification", "action"})
        legacy = pm_skill_dispatch.select(prompt)
        if action in _REVIEW_ROUTES:
            route = _REVIEW_ROUTES[action]
            require(kind == "PM_REQUIRED" and legacy in (None, route))
        else:
            # Only this historical spelling supported MIXED review receipts.
            require(kind == "PM_REQUIRED" or (kind == "MIXED" and prompt == "T10を実行してください。"))
            require(legacy and (action == "review" or legacy[1] == "T10"))
            route = legacy
        return dict(classification=kind, action=action), route

    case, scope = evaluation.get("case", ""), evaluation.get("scope", "")
    if kind in ("ANSWER_ONLY", "CLARIFY"):
        require(action == "none" and not case and not scope)
    else:
        require(kind in ("PM_REQUIRED", "MIXED") and pm_skill_dispatch.select(prompt) is None)
        if action == "new":
            require(not case and scope.strip())
        else:
            require(action == "continue" and not scope)
            ids = set(_CASE.findall(prompt))
            require(ids == ({pm_chat._uuid(case)} if case else set()))
    return dict(classification=kind, action=action, case=case, scope=scope), None


def _turn(db, key):
    row = db.execute("""SELECT prompt,snapshot,skill,decision,result,digest FROM turns
                        LEFT JOIN submissions ON session=session_id AND turn=turn_id
                        WHERE session_id=? AND turn_id=? AND collision=0""", key).fetchone()
    pm_chat._require(row is not None)
    prompt, snapshot, skill, decision, result, digest = row
    pm_chat._require(type(prompt) is str and prompt.strip())
    # Older non-review turns predate submission digests.
    if digest is not None or decision is None:
        pm_chat._require(digest == _digest(*key, prompt, snapshot, sha256(skill).hexdigest()))
    assessment = json.loads(snapshot)["assessment"]
    hashes = [s["sha256"] for s in assessment["sources"] if s["kind"] == "instruction"]
    pm_chat._require(assessment["instruction"] == prompt and
                     hashes == [sha256(prompt.encode()).hexdigest()])
    return prompt, decision, result, digest


def _waiting(route, run):
    skill, view = route
    return dict(status="awaiting_authorization", run=pm_chat._uuid(run), skill=skill, view=view)


def _receipt(db, key, authorizing=False):
    """Verify both sides of the immutable turn/event binding in one transaction."""
    pm_chat._uuid(key[0])
    pm_chat._require(type(key[1]) is str and key[1].strip())
    prompt, decision, result, digest = _turn(db, key)
    event = db.execute("""SELECT run,body,status,ticket,receipt,assignment FROM events
                          WHERE session=? AND turn=?""", key).fetchone()
    pm_chat._require(event is not None)
    run, body, status, ticket, receipt, assignment = event
    pm_chat._require(digest is not None and body == prompt and receipt == _digest(digest, decision, result))
    validated, route = _decision(prompt, json.loads(decision))
    pm_chat._require(route and decision == json.dumps(validated))
    response = _waiting(route, run)
    pm_chat._require(result == json.dumps(response))
    if status == "awaiting_authorization":
        pm_chat._require(ticket is None and assignment is None)
    else:
        pm_chat._require(status in ("assigned", "running", "done", "held")
                         or (authorizing and status == "authorizing"))
        pm_chat._require(ticket and assignment == _digest(receipt, ticket))
    return response, status, ticket, receipt, body, validated["action"] in _REVIEW_ROUTES


def _case_receipt(db, key):
    """Only a committed worker result bound to this submission can select a case."""
    prompt, encoded, saved, digest = _turn(db, key)
    receipt = _digest(digest, encoded, saved)
    pm_chat._require(digest and db.execute(
        "SELECT receipt FROM case_receipts WHERE session=? AND turn=?", key
    ).fetchone() == (receipt,))
    decision, route = _decision(prompt, json.loads(encoded))
    pm_chat._require(not route and encoded == json.dumps(decision, ensure_ascii=False))
    action = decision["action"]
    result = json.loads(saved)
    pm_chat._require(type(result) is dict and action in ("new", "continue")
                     and result["status"] == "routed"
                     and result.pop("classification") == decision["classification"])
    pm_chat_mcp._validate_result(result, action, decision["case"], decision["scope"])
    return prompt, decision, result, receipt


def evaluate(home, meta, evaluation) -> dict:
    try:
        chat, turn = _binding(meta)
        key = (chat, turn)
        with _transaction(home) as db:
            prompt, previous, result, digest = _turn(db, key)
            decision, route = _decision(prompt, evaluation)
            encoded = json.dumps(decision, ensure_ascii=False)
            if previous is not None:
                if previous != encoded:
                    return dict(status="denied")
                if route:
                    return _receipt(db, key)[0]
                if db.execute("SELECT 1 FROM case_receipts WHERE session=? AND turn=?",
                              key).fetchone():
                    _case_receipt(db, key)
                return json.loads(result) if result else dict(
                    status="hold", classification=decision["classification"])

            kind, action = decision["classification"], decision["action"]
            if route:
                pm_chat._require(result is None and digest is not None)
                response = _waiting(route, str(uuid4()))
                saved = json.dumps(response)
                db.execute("""UPDATE turns SET decision=?,result=?
                              WHERE session_id=? AND turn_id=?""", (encoded, saved, *key))
                db.execute("""INSERT INTO events(session,turn,run,body,status,receipt)
                              VALUES (?,?,?,?,?,?)""",
                           (*key, response["run"], prompt, response["status"],
                            _digest(digest, encoded, saved)))
                return response
            response = None
            if action == "none":
                response = dict(classification=kind,
                                status="answered" if kind == "ANSWER_ONLY" else "clarify")
            db.execute("UPDATE turns SET decision=?, result=? WHERE session_id=? AND turn_id=?",
                       (encoded, json.dumps(response) if response else None, *key))
    except (KeyError, TypeError, ValueError, OSError, sqlite3.Error, RecursionError):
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
            if _turn(db, key) != (prompt, encoded, None, digest):
                return dict(status="hold")
            saved = json.dumps(response, ensure_ascii=False)
            db.execute("UPDATE turns SET result=? WHERE session_id=? AND turn_id=?", (saved, *key))
            if response["status"] == "routed":
                db.execute("INSERT INTO case_receipts VALUES (?,?,?)",
                           (*key, _digest(digest, encoded, saved)))
        return response
    except (KeyError, TypeError, ValueError, OSError, sqlite3.Error):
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
