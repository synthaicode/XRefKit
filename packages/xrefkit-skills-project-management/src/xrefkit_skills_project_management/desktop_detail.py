"""Parse native Desktop detail replies before generic project selection.

Hosts call receive() with their authenticated user turn before classifying
new work. The existing pending receipt, owner and plan gates stay authoritative.
"""

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from datetime import date, datetime

from .chat_intake import stages

_UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
_REPLY = re.compile(
    rf"(?:受付ID|案件ID)\s*[:：]\s*({_UUID})\s+この詳細日程を承認(?:します)?[。]?"
    r"(?:(?:(?:調査|検証|設計|作成|資料作成|文書作成|方針書の作成|対応方針書の作成|作業)と)*"
    r"(?:調査|検証|設計|作成|資料作成|文書作成|方針書の作成|対応方針書の作成|作業)を進めてください。)?"
)


def target(text):
    match = _REPLY.fullmatch(text.strip())
    return match[1] if match else None


def schedule_text(shown, project):
    if set(re.findall(_UUID, shown, re.I)) != {project}:
        return
    rows = re.findall(
        r"^\s*\|\s*([①-⑳])\s*(?:\|\s*)?([^|\n]+?)\s*\|\s*([^|\n]+?)\s*\|\s*$",
        shown, re.M,
    )
    if rows:
        labels = [label.strip() for _, label, _ in rows]
        if [mark for mark, _, _ in rows] != re.findall("[①-⑳]", shown):
            return
        order = "、".join(mark + label for (mark, _, _), label in zip(rows, labels))
        question = f"本日の詳細日程 {project} {order}の順で進める。\n{shown}"
        if stages(question) != labels:
            return
    elif re.search(r"\|\s*[①-⑳]", shown):
        return
    else:
        question = shown
    labels = stages(question)
    if labels and len(labels) == len(set(labels)) and all(labels):
        return question


def evidence(host, actor, project, prompt):
    path = host.STORE / (host.key(project) + ".pending.json")
    if not path.is_file() or datetime.fromtimestamp(path.stat().st_mtime).date() != date.today():
        return
    data = host.pm._read(path)
    if (data["sid"] != actor or data["route"]["actor"] != actor or data["route"]["source"]
            or data["ref"]["run"] != project or data["prompt"] != prompt):
        return
    shown = accepted = None
    for turn, role, text in host._chat_messages(actor):
        if role == "assistant":
            if turn == data["turn"] and project in text and "本日" in text and "詳細日程" in text:
                if shown is not None:
                    return
                shown = text
            elif shown and not accepted and project in text and "詳細日程" in text:
                return
            continue
        if shown is None:
            continue
        if accepted:
            if re.search("保留(?!(?:になる|される|となる)(?:原因|理由))|中止|撤回|取消|取り消|不承認|却下|延期|日程変更|日程を変更", text):
                return
            continue
        if turn == data["turn"] or target(text) != project or host.origin(actor, turn) != actor:
            return
        accepted = f"desktop/{actor}/chat/{turn}/" + hashlib.sha256(shown.encode()).hexdigest()
    if accepted:
        question = schedule_text(shown, project)
        if question:
            return accepted, question


def receive(host, sid, turn, text):
    project = target(text)
    if not project:
        return
    hold = dict(status="hold", reason="受付元、承認対象、提示日程を確認してください")
    path = host.STORE / (project + ".pending.json")
    if host.STOP.exists() or host.origin(sid, turn) != sid or not path.is_file():
        return hold
    data = host.pm._read(path)
    if (data["sid"] != sid or data["route"] != dict(actor=sid, source="")
            or data["ref"]["run"] != project):
        return hold
    if not any(t == turn and role == "user" and body == text for t, role, body in host._chat_messages(sid)):
        return hold
    item = host.case(project)
    if item["owner"] != sid or item["authority"] != sid or item["source"]:
        return hold
    if item["detail"]:
        return dict(project=project, status="detail_already_recorded")
    proof = evidence(host, sid, project, data["prompt"])
    if not proof or host.review_detail(sid, "", project, data["prompt"]) != proof:
        return hold
    problem = host.saved_hold(item)
    if problem:
        return problem
    token = host.digest(json.dumps([sid, data["turn"], data["prompt"]], ensure_ascii=False).encode())
    host.check_receipt(sid, data["turn"], token, data["ref"])
    try:
        result = host.handle(data["route"], sid, data["turn"], data["prompt"], project,
                             data["ref"], confirmed=True)
    except sqlite3.IntegrityError:
        # The asynchronous watcher may win the unique used_details claim.
        if host.case(project)["detail"] != proof[0]:
            raise
        with closing(host.db()) as db:
            if not db.execute("SELECT 1 FROM used_details WHERE ref=? AND project=?",
                              (proof[0], project)).fetchone():
                raise
        return dict(project=project, status="detail_already_recorded")
    # Only retire earlier misclassified copies of this exact approval.
    if host.case(project)["detail"] == proof[0]:
        with closing(host.db()) as db, db:
            for old, role, body in host._chat_messages(sid):
                if role == "user" and target(body) == project and host.origin(sid, old) == sid:
                    db.execute("UPDATE inputs SET stage='resolved' WHERE turn=? AND sid=? "
                               "AND project=? AND stage='clarification'", (old, sid, project))
    return result
