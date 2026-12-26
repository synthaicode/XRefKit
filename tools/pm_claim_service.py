"""Sentence review and one polling pass for an isolated, single-writer PM."""

import json
import os
import re
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

from xrefkit_skills_project_management import pm_incidents

from tools import pm_claim_judge as judge
from tools.pm_document_plan import _json


_SENTENCE = re.compile(r"[^。！？!?\r\n]+[。！？!?]*")
_COMPARISON = re.compile(
    r"同じ|同一|一致|相違|異な|違う|違い|差異|表記差|差[がは]|そろ|揃|"
    r"差分(?=\s*(?:[がはも]|あり|ある|なし|ない|有無|だ|です|である|[。！？!?]|$))|"
    r"原票(?:どおり|通り|から変更)|転記の誤り|等しい|不等|同等|食い違|ずれて|ズレ"
)
# Match the entire context. A partial predicate could omit scope, doubt or negation.
_PREFIX = re.compile(
    r"(?:(?:今回の)?(?:比較|照合|確認)(?:では|の結果)|"
    r"AI判定は(?:合格|不合格)(?:で|ですが|であり|だが))?、?"
)
_SUBJECT = re.compile(
    r"(?:(?:の|は、?)?(?:綴り|つづり|表記|転記)(?:は|が)|"
    r"(?:については|について|は|が|：|:))、?"
)
_DIFFERENCE = r"(?:表記差|差異|差分|相違|違い|差|転記の誤り)"
_ENDING = r"(?:だ|です|である)?"
_SAME = re.compile(
    rf"(?:同じ|同一|一致|原票(?:どおり|通り)){_ENDING}|"
    r"一致(?:する|します|している|しています)|"
    r"(?:表記上、?)?(?:そろ|揃)(?:う|います|っている|っています)|"
    rf"(?:転記に)?{_DIFFERENCE}(?:は|が)(?:ない|ありません)"
)
_DIFFERENT = re.compile(
    rf"不一致{_ENDING}|一致(?:しない|しません|していない|していません)|"
    r"異なる|異なります|違う|違います|原票から変更されて(?:いる|います)|"
    rf"(?:転記に)?{_DIFFERENCE}(?:は|が)(?:ある|あります)"
)


def _nonblank(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Expected nonblank string")
    return value


def _topics(aliases, report):
    if not isinstance(aliases, dict):
        raise ValueError("Expected topic map")
    topics = set()
    for cid, names in aliases.items():
        if not isinstance(names, list):
            raise ValueError("Expected topic list")
        topics.add((_nonblank(cid), cid))
        topics.update((_nonblank(name), cid) for name in names)
    # Literal IDs need no alias. The judge independently replays the report.
    rows = report.get("rows") if isinstance(report, dict) else None
    if isinstance(rows, list):
        for row in rows:
            cid = row.get("claim_id") if isinstance(row, dict) else None
            if isinstance(cid, str) and re.fullmatch("[0-9a-f]{64}", cid):
                topics.add((cid, cid))
    return topics


def _parse(span, topics):
    matches = [(name, cid) for name, cid in topics if name in span]
    if not matches:
        return (None, None) if _COMPARISON.search(span) else None
    name, cid = max(matches, key=lambda match: len(match[0]))
    before, _, after = span.partition(name)
    start = len(before)
    end = start + len(name)
    # Both extremes must fit, including occurrences overlapping either boundary.
    for alias, owner in matches:
        if owner != cid or span.find(alias) < start or span.rfind(alias) + len(alias) > end:
            return None, None
    if not _PREFIX.fullmatch(before.strip()):
        return cid, None
    tail = after.removesuffix("。").strip()
    subject = _SUBJECT.match(tail)
    if subject:
        tail = tail[subject.end():].strip()
    elif re.match(rf"(?:の|に|には)(?:転記に)?{_DIFFERENCE}", tail):
        tail = re.sub(r"^(?:の|には|に)", "", tail)
    if _SAME.fullmatch(tail):
        return cid, True
    if _DIFFERENT.fullmatch(tail):
        return cid, False
    return cid, None


def review(log_path, attempt, evidence, aliases, text):
    """Log each candidate in source order, including unresolved comparisons."""
    digest = sha256(_nonblank(text).encode()).hexdigest()
    plan, pin, report, inputs, targets, links = evidence
    topics = _topics(aliases, report)
    claims = []
    status = "clear"
    for index, match in enumerate(_SENTENCE.finditer(text)):
        span = match.group().strip()
        parsed = _parse(span, topics)
        if parsed is None:
            continue
        binding = dict(attempt=attempt, text_sha256=digest, index=index)
        decision = judge.decide(log_path, binding, plan, pin, report, inputs,
                                targets, links, *parsed)
        claims.append(dict(text=span, decision=decision))
        if decision["verdict"] == "contradicted":
            status = "contradicted"
        elif decision["verdict"] != "supported" and status == "clear":
            status = "hold"
    return dict(status=status, claims=claims)


def _unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return obj


def _publish(path, result):
    # A hard link publishes the complete file atomically and cannot replace a job.
    stream = NamedTemporaryFile(dir=path.parent, delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            stream.write(_json(result))
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temp, path)
    finally:
        temp.unlink()


def tick(root, registry):
    """Escalate first, then process immutable inbox jobs using resident evidence."""
    root = Path(root)
    pm_incidents.escalate_due(root)
    outbox = root / "outbox"
    outbox.mkdir(exist_ok=True)
    for path in sorted((root / "inbox").glob("*.json")):
        if (not re.fullmatch(r"[A-Za-z0-9_-]+\.json", path.name)
                or path.is_symlink() or not path.is_file()):
            raise ValueError("Invalid job path")
        raw = path.read_bytes()
        digest = sha256(raw).hexdigest()
        dest = outbox / path.name
        if dest.exists():
            prior = json.loads(dest.read_bytes(), object_pairs_hook=_unique_object)
            if not isinstance(prior, dict) or prior.get("request_hash") != digest:
                raise ValueError(f"Changed job {path.name}")
            continue
        job = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
        if not isinstance(job, dict) or job.keys() != {"output", "text"}:
            raise ValueError("Expected output and text only")
        output = _nonblank(job["output"])
        if output not in registry:
            raise ValueError("Unknown output")
        evidence, aliases = registry[output]
        attempt = dict(job=path.stem, output=output, request_hash=digest)
        result = review(root / "decisions.jsonl", attempt, evidence, aliases, job["text"])
        _publish(dest, dict(result, pid=os.getpid(), request_hash=digest))
