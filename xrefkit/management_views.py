"""Local management pages with optional host-mediated replies.

A trusted host (or offline fixture) can supply read_inputs(root, project_key):
trace is trace_history.rebuild kwargs without authorized_workspaces, versions
are request_ledger.Version objects, roles are request_id/request_revision rows
with reports, decision and optional decision_request, process and permission.
The adapter is responsible for authenticating these observations.

Disk convention for a trusted PM project: native histories and receipts,
optional .pm-trace.json (v1 trace kwargs, sources contain kind/path without
content, scoped rows, no authorization), request-ledger.sqlite3 (project-local
closed ledger, repo = trace scope.repository). workspace and project are
root-relative POSIX keys. Native role snapshots are project evidence only:
their object scope and string revision are not ledger request references.

Optional .pm-relations.json contains issues, knowledge, lineage and roles arrays.
The host must authenticate the project, trace scope, closed ledger and
sidecar together and authorize all disclosed IDs and evidence. Scope,
source_ref and verified flags alone cannot authenticate repository files.
"""
from collections import defaultdict
from contextlib import closing
from hashlib import sha256
from html import escape
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from typing import NamedTuple
from urllib.parse import urlencode

from .dashboard_pm import pm_project_scopes, _plain_stat, _unique_object

_INVALID = (ValueError, TypeError, LookupError, AttributeError, OSError, RuntimeError,
            OverflowError, sqlite3.Error)
_MODES = {"repository": "リポジトリ全体", "request": "要求別", "execution": "実行一覧"}
_FIELDS = ("repository", "workspace", "copy", "project")


class Project(NamedTuple):
    versions: dict
    roles: dict
    runs: dict
    links: dict
    plans: dict
    journal: dict | None
    receipts: dict
    scope: dict
    issues: frozenset = frozenset()
    knowledge: frozenset = frozenset()
    lineage: frozenset = frozenset()
    history_messages: tuple[str, ...] = ()


def _file(base, name):
    from xrefkit_skills_project_management import trace_history
    if not trace_history._safe(name):
        raise ValueError
    path = base
    for part in name.split("/"):
        path /= part
        info = _plain_stat(path)
    if path.resolve() != path or not path.is_file() or info.st_nlink != 1:
        raise ValueError
    return path


def _journal(base, events):
    from xrefkit_skills_project_management import process, role_process as rp, role_registry
    _file(base, ".role-process.json")
    data = rp._read(base)
    snap, issue = data["snapshot"], rp._issue(data)
    plans, current, _, executions = process._replay(events)
    proposals = [e for e in events if e["operation"] == "propose"]
    if (len(events) < data["count"] or rp._hash(events[:data["count"]]) != data["history"]
            or len(proposals) != data["version"]
            or proposals[-1].get("source_ref") != "pm-role:" + issue.issue_id
            or rp._hash(proposals[-1]["value"]) != issue.plan_hash
            or issue.issue_id != rp._hash([str(base), issue.digest, issue.plan_hash])
            or current != (issue.plan_hash if data["approval"] else data["previous"])
            or snap["decision"]["reports"] != snap["reports"]
            or snap["decision"]["revision"] != snap["revision"]
            or snap["decision"]["scope"] != snap["scope"]):
        raise ValueError
    rp._match(snap, plans[issue.plan_hash])
    expected = {name for name, role in snap["roles"].items()
                if set(snap["scope"]).intersection(role["applicability"])}
    for report in snap["reports"]:
        if report["role"] not in expected or report.get("revision", snap["revision"]) != snap["revision"]:
            raise ValueError
        expected.remove(report["role"])
        role = snap["roles"][report["role"]]
        role_registry._report(report, role, set(snap["scope"]).intersection(role["applicability"]))
    if expected:
        raise ValueError
    if data["approval"]:
        receipts = [e["value"] for e in events if e["operation"] == "approve"
                    and e["value"]["plan_hash"] == issue.plan_hash]
        if receipts != [rp._receipt(data["approval"])]:
            raise ValueError
    claims = [(v["task"], k) for k, v in executions.items() if v["plan_hash"] == issue.plan_hash]
    if sorted(claims) != sorted((k, v["dispatch"]) for k, v in data["claims"].items()):
        raise ValueError
    return dict(reports=snap["reports"], decision=snap["decision"], revision=snap["revision"])


def _visible(row, scope):
    return all(row.get(k) == scope[k] for k in _FIELDS)


def _closed_ledger(path):
    # Immutable SQLite connections ignore pending transactions and recovery.
    for suffix in ("-wal", "-journal", "-shm"):
        try:
            path.with_name(path.name + suffix).lstat()
        except FileNotFoundError:
            continue
        raise ValueError("closed request ledger required")


def read_inputs(root, project_key):
    from xrefkit_skills_project_management import process, request_ledger
    base, workspace = pm_project_scopes(root)[project_key]
    scope = dict(repository=root.resolve().as_posix(), workspace=workspace,
                 copy=base.as_posix(), project=project_key)
    trace = dict(version=1, scope=scope, generation={}, steps=[], mappings=[], withdrawals=[])
    if (base / ".pm-trace.json").exists():
        trace = json.loads(_file(base, ".pm-trace.json").read_text("utf-8"),
                           object_pairs_hook=_unique_object)
        scope = trace["scope"]
        if scope["workspace"] != workspace or scope["project"] != project_key:
            raise ValueError

    paths = {"process-history.json": "process", "gantt-history.json": "schedule"}
    events = process._events(base)
    _, current, _, executions = process._replay(events)
    receipts = {}
    for dispatch, result in executions.items():
        if result.get("skill_run"):
            receipt = result["skill_run"]
            paths[receipt["path"]] = "skill_run"
            if result["plan_hash"] == current:
                receipts[receipt["path"]] = (current, dispatch, receipt["sha256"])
        for product in (result.get("products") or {}).values():
            paths[product["path"]] = "product"
    if (base / "gantt-history.json").exists():
        for entry in process._read(_file(base, "gantt-history.json"))["entries"]:
            paths[entry["source"]] = "detail"
            paths[entry["chart"]] = "chart"
    for source in trace.get("sources", []):
        if _visible(source, scope):
            name = source["path"]
            if name in paths and paths[name] != source["kind"]:
                raise ValueError
            paths[name] = source["kind"]
    sources = trace["sources"] = []
    for name, kind in paths.items():
        try:
            content = _file(base, name).read_bytes()
        except FileNotFoundError:
            continue
        sources.append(dict(scope, path=name, kind=kind, content=content))

    versions = []
    if (base / "request-ledger.sqlite3").exists():
        path = _file(base, "request-ledger.sqlite3")
        _closed_ledger(path)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            repo = scope["repository"]
            for ref in db.execute("SELECT request_id, revision FROM pm_request_versions WHERE repo=?", (repo,)):
                versions.append(request_ledger.get(db, repo, ref))
        _closed_ledger(path)
    try:
        journal = _journal(base, events)
    except _INVALID:
        journal = None
    data = dict(trace=trace, versions=versions, roles=[], journal=journal, receipts=receipts)
    try:
        path = _file(base, ".pm-relations.json")
        extra = json.loads(path.read_text("utf-8"), object_pairs_hook=_unique_object)
    except _INVALID:
        return data
    for kind in ("roles", "issues", "knowledge", "lineage"):
        rows = extra.get(kind) if isinstance(extra, dict) else None
        if isinstance(rows, list):
            data[kind] = [r for r in rows if isinstance(r, dict) and _visible(r, scope)
                          and isinstance(r.get("source_ref"), str) and r["source_ref"].strip()]
    return data


def _ref(row):
    return row["request_id"], row["request_revision"]


def _relations(data, scope, versions, runs):
    from xrefkit_skills_project_management.trace_index import _text

    def verified(kind):
        for row in data.get(kind, ()):
            if (isinstance(row, dict) and _visible(row, scope)
                    and row.get("verified") is True and _text(row.get("source_ref"))):
                yield row

    issues, knowledge = set(), set()
    for row in verified("issues"):
        if (_text(row.get("issue_id")) and _text(row.get("request_id"))
                and type(row.get("request_revision")) is int and _ref(row) in versions):
            issues.add((row["issue_id"], _ref(row)))
    for row in verified("knowledge"):
        if all(_text(row.get(k)) for k in ("xid", "path", "run_id", "sha256")):
            pair = row["path"], row["run_id"]
            if pair in runs and runs[pair]["sha256"] == row["sha256"]:
                knowledge.add((row["xid"], pair))
    lineage = set()
    for row in verified("lineage"):
        parent = row.get("parent_id"), row.get("parent_revision")
        child = row.get("child_id"), row.get("child_revision")
        if (row.get("kind") in ("split", "merge") and parent != child
                and all(_text(rid) and type(rev) is int and (rid, rev) in versions
                        for rid, rev in (parent, child))):
            lineage.add((row["kind"], parent, child))
    return frozenset(issues), frozenset(knowledge), frozenset(lineage)


def _plans(trace, events):
    """Check approved steps independently of run coverage (including future work)."""
    from xrefkit_skills_project_management import process, trace_history, trace_index
    reasons = set()
    files = trace_history._manifest(trace["sources"], reasons)
    if reasons:
        return {}
    plans = process._replay(events)[0]
    approved = {e["value"]["plan_hash"] for e in events if e["operation"] == "approve"}
    with TemporaryDirectory() as directory:
        base = Path(directory).resolve()
        for name, (kind, content) in files.items():
            if kind in ("detail", "chart", "schedule"):
                target = base / name
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as stream:
                    stream.write(content)
        entries = trace_history._schedule(base, files)
        for digest in approved:
            process._check_details(base, plans[digest])
    found = defaultdict(set)
    for row in trace["steps"]:
        if not trace_index._key(row, trace_index._STEP) or row["plan_hash"] not in approved:
            continue
        plan = plans[row["plan_hash"]]
        for detail in plan["detail_plans"]:
            if detail["id"] != row["detail_plan"] or detail["source"] != row["revision_source"]:
                continue
            if any(e["type"] == "revision" and e["approval"]["status"] == "approved"
                   and e["plan_hash"] == detail["plan_hash"] and e["source"] == detail["source"]
                   and e["plan"] == row["plan"] and e["revision"] == row["revision"] for e in entries
                   ) and any(t["id"] == row["task"] and t.get("detail_plan", g.get("detail_plan")) == detail["id"]
                             for g in plan["work_groups"] for t in g["tasks"]):
                found[_ref(row)].add(row["plan_hash"])
    return found


_HISTORY_MESSAGES = {
    "missing_run_log": "実行ログが見つかりません。",
    "missing_run_id": "実行ログに実行識別子がありません。",
    "duplicate_run_log": "実行ログが重複しています。",
    "conflicting_run_logs": "実行ログの内容が一致しません。",
    "contradictory_run_log": "実行ログと実行記録が矛盾しています。",
    "unmatched_run_log": "実行ログと実行記録を照合できません。",
    "unsupported_run_format": "実行ログの形式に対応していません。",
    "missing_process_history": "工程履歴が見つかりません。",
    "invalid_process_history": "工程履歴を検証できません。",
    "missing_schedule_history": "日程履歴が見つかりません。",
    "invalid_schedule_history": "日程履歴を検証できません。",
    "missing_task_result": "作業結果が見つかりません。",
    "incomplete_task_result": "作業結果から完了を確認できません。",
    "missing_approval": "計画の承認を確認できません。",
    "unapproved_revision": "計画の改訂版の承認を確認できません。",
    "missing_expected_step": "予定された手順を確認できません。",
    "missing_evidence": "実行の根拠がありません。",
    "missing_source": "根拠の出所がありません。",
    "invalid_source": "根拠の出所を検証できません。",
    "unsafe_path": "参照先の安全性を確認できません。",
    "invalid_receipt": "実行の証明を検証できません。",
    "withdrawn_evidence": "根拠が取り下げられました。",
    "revoked_evidence": "根拠が失効しました。",
    "invalid_withdrawal": "根拠の取り下げを確認できません。",
    "run_id_mismatch": "実行記録とログの識別子が一致しません。",
    "dispatch_id_mismatch": "実行指示と記録が一致しません。",
    "plan_hash_mismatch": "計画と承認記録が一致しません。",
    "detail_plan_mismatch": "詳細計画が一致しません。",
    "revision_source_mismatch": "改訂版の出所が一致しません。",
    "task_mismatch": "作業内容が一致しません。",
    "unmatched_product": "成果物を照合できません。",
    "invalid_mapping": "実行との対応を検証できません。",
    "duplicate_mapping": "実行との対応が重複しています。",
}


def _history_messages(reasons):
    # Project only fixed text. Never interpolate diagnostic data or its size.
    visible = set(reasons) - {"inaccessible_workspace", "scope_mismatch"}
    messages = [text for code, text in _HISTORY_MESSAGES.items() if code in visible]
    if visible.difference(_HISTORY_MESSAGES):
        messages.append("履歴の一部を検証できません。")
    return tuple(messages)


def _project(root, key, base, workspace):
    from xrefkit_skills_project_management import trace_history, trace_index
    data = read_inputs(root, key)
    trace = data["trace"]
    scope = trace["scope"]
    if (scope["workspace"] != workspace or scope["project"] != key
            or not trace_index._key(scope, _FIELDS) or type(trace["version"]) is not int
            or trace["version"] != 1):
        raise ValueError
    # The outer project key selects a directory. W6b instead checks the
    # native master name. Bind the two only through this exact history.
    fields = ("sources", "steps", "mappings", "withdrawals")
    trace = dict(trace)
    for field in fields:
        trace[field] = [r for r in trace[field] if _visible(r, scope)]
    events = []
    histories = [r for r in trace["sources"] if r["kind"] == "process"]
    if histories:
        history, = histories
        if (history["path"] != "process-history.json"
                or history["content"] != _file(base, history["path"]).read_bytes()):
            raise ValueError
        events = json.loads(history["content"], object_pairs_hook=_unique_object)["events"]
        names = {e["value"]["project"] for e in events if e["operation"] == "propose"}
        if names:
            name, = names
            trace["scope"] = dict(scope, project=name)
            for field in fields:
                trace[field] = [dict(r, project=name) for r in trace[field]]
    snapshot = trace_history.rebuild(**trace, authorized_workspaces={workspace})
    versions = {}
    for v in data["versions"]:
        rid, rev = v.ref
        if (rid != v.request.id or not trace_index._text(rid) or type(rev) is not int
                or rev < 1 or v.ref in versions):
            raise ValueError
        versions[v.ref] = v.request
    roles = {}
    for row in data["roles"]:
        if (not isinstance(row, dict) or not trace_index._text(row.get("request_id"))
                or type(row.get("request_revision")) is not int
                or (any(k in row for k in _FIELDS) and not _visible(row, scope))):
            continue
        ref = _ref(row)
        if ref in versions:
            if ref in roles:
                raise ValueError
            roles[ref] = row
    runs = {(r["path"], r["run_id"]): r for r in snapshot.records.values()}
    links = defaultdict(list)
    for row in snapshot.links.values():
        if row["relationship"] == "repository_common" or _ref(row) in versions:
            links[row["run_id"]].append(row)
    plans = {}
    if events and trace["steps"]:
        try:
            plans = _plans(trace, events)
        except (trace_history._Rejected, *_INVALID):
            pass
    receipts = {}
    for pair, log in runs.items():
        receipt = data.get("receipts", {}).get(pair[0])
        if receipt and receipt[1:] == (log["work_item_id"], log["sha256"]):
            receipts[pair] = receipt[:2]
    return Project(versions, roles, runs, links, plans, data.get("journal"), receipts, scope,
                   *_relations(data, scope, versions, runs),
                   history_messages=_history_messages(snapshot.reasons))


def _url(**params):
    return "/?" + escape(urlencode({"area": "runtime", **params}))


def _link(label, **params):
    return f'<a href="{_url(**params)}">{escape(str(label))}</a>'


def _row(label, body):
    return f'<article><strong>{escape(str(label))}</strong><div>{body}</div></article>'


def _section(title, body, attrs=""):
    return f'<section {attrs}><h3>{escape(title)}</h3>{body}</section>'


def _fields(row, **labels):
    return "　".join(escape(f"{label}　{row[k]}") for k, label in labels.items() if row.get(k))


def _reports(role, *, inquiry_log=False):
    items = []
    for r in role.get("reports", []):
        status = {"answered": "回答済み", "unanswered": "未回答"}.get(r.get("status"), "未確認")
        text = _fields(r, recipient="宛先", question="質問", impact="影響", consequence="対応",
                       uncertainty="不確実な点", dissent="異論")
        evidence = "、".join(escape(e["ref"]) for e in r.get("evidence", []))
        items.append(_row(f'{r["role"]}　{status}', text + (f"　根拠　{evidence}" if evidence else "")))
    if isinstance(role.get("answer"), str):
        items.append(_row("登録済みの回答", "<pre>" + escape(role["answer"]) + "</pre>"))
    body = _section("第一報（担当者の報告）", "".join(items) or "報告を確認できません。", "data-first-reports")
    decision = role.get("decision") or {}
    policy = _fields(decision, policy="方針", actor="決定者", id="記録")
    status = "recorded" if decision.get("policy") else "unknown"
    info = _row("方針", f'<span data-policy="{status}">{policy or "不明"}</span>')
    ask = role.get("decision_request") or {}
    if ask.get("status") == "pending" and ask.get("recipient") == "human":
        info += _row("判断", '<span data-state="human_pending">人の判断待ち</span>　' +
                     _fields(ask, actor="判断者", question="論点", source_ref="根拠"))
    conflict = role.get("conflict") or {}
    if conflict.get("status") == "open":
        info += _row("要求の対立", '<span data-state="conflict_open">未解決</span>　' +
                     _fields(conflict, reason="理由", source_ref="根拠"))
    process = role.get("process") or {}
    state = process.get("status")
    if state:
        label = {"halted": "停止", "failed": "失敗", "investigation_complete": "調査完了"}.get(state, state)
        if state == "halted" and not inquiry_log:
            label += "（ログ未照合）"
        info += _row("工程の報告", f'<span data-state="{escape(state)}">{escape(label)}</span>　' +
                     _fields(process, reason="理由", source_ref="根拠", next_action="次の対応"))
        if state == "investigation_complete":
            info += _row("要求", '<span data-state="request_incomplete">要求の完了は未確認です。</span>')
    grant = role.get("permission") or {}
    permission = escape(grant.get("status", "unknown"))
    info += _row("操作許可", f'<span data-permission="{permission}">{permission}</span>　' +
                 _fields(grant, source_ref="根拠"))
    return body + _section("判断と工程", info)


_ROUTES = {
    "計画・実行状況": ("Plans", "Overview", "Attention", "Missing Information"),
    "品質改善": ("Quality Issues", "Quality Evaluation", "Analysis"),
    "知識・ルール・判断履歴": ("XID Usage", "Governance", "Decision Trace"),
    "実行詳細": ("Prompt Flows", "Evidence", "Closure", "Handoff", "Recovery"),
}
_AREAS = {"Quality Issues": "quality", "Quality Evaluation": "evaluation", "Governance": "governance"}
_PANELS = {"XID Usage": "xids", "Prompt Flows": "flows"}


def _routes(origin):
    def route(label):
        if label in _AREAS:
            return _link(label, area=_AREAS[label], **origin)
        title = "Analysis（Skillと知識の分担）" if label == "Analysis" else label
        return _link(title, panel=_PANELS.get(label, label.lower().replace(" ", "-")), **origin)
    return _section("既存の機能", "".join(_row(group, "　".join(map(route, labels)))
                                      for group, labels in _ROUTES.items()))


def _request_link(key, ref):
    return _link(f"{ref[0]}　第{ref[1]}版", pm_project=key, scope="request",
                 request_id=ref[0], revision=ref[1])


def _run_link(key, pair):
    path, rid = pair
    return _link(f"{rid}　{path}", pm_project=key, scope="execution", run_id=rid, source=path)


def legacy_links(root, query):
    """Rebuild the selected project's evidence on each local console visit."""
    if any(len(values) != 1 or not values[0] for values in query.values()):
        return ""
    params = {k: v[0] for k, v in query.items()}
    quality = params.get("area") == "quality" and "issue_id" in params
    usage = params.get("area") == "runtime" and params.get("panel") == "xids" and "xid" in params
    if not (quality or usage) or "pm_project" not in params:
        return ""
    key = params["pm_project"]
    try:
        projects = pm_project_scopes(root)
        project = _project(root, key, *projects[key])
        if pm_project_scopes(root) != projects:
            return ""
        if quality:
            value, edges, link, label = params["issue_id"], project.issues, _request_link, "関連する要求"
        else:
            value, edges, link, label = params["xid"], project.knowledge, _run_link, "関連する実行"
        links = [link(key, target) for name, target in sorted(edges) if name == value]
        if links:
            return _section(f"{key}　{value}　{label}", "<br>".join(links), 'id="management-links"')
    except (ImportError, *_INVALID):
        pass
    return ""


def _content(key, mode, detail, project, answer_token=""):
    versions, roles, runs, links = project.versions, project.roles, project.runs, project.links
    plans, journal, receipts = project.plans, project.journal, project.receipts
    context = dict(pm_project=key)
    origin = dict(context, from_scope=mode, **{"from_" + k: v for k, v in detail.items()})

    def request(ref):
        return _request_link(key, ref)

    inquiries = {(_ref(r), rid) for _, rid in runs for r in links[rid]
                 if r["relationship"] == "inquiry"}

    def reports(ref):
        role = roles.get(ref, {})
        run_id = (role.get("process") or {}).get("run_id")
        return _reports(role, inquiry_log=isinstance(run_id, str) and (ref, run_id) in inquiries)

    def run(identity):
        return _run_link(key, identity)

    def plan(digest):
        return _link("Plans　" + digest, panel="plans", plan_hash=digest, **origin)

    def parents(rid):
        refs = sorted({_ref(r) for r in links[rid] if r["relationship"] != "repository_common"})
        if refs:
            if mode == "repository":
                return "　".join(f"{escape(rid)}　第{rev}版" for rid, rev in refs)
            return "　".join(map(request, refs))
        if links[rid]:
            return '<span data-state="repository_common">リポジトリ共通。親要求はありません。</span>'
        return '<span data-state="unlinked">ログ未照合</span>'

    if mode == "request" and detail:
        ref = detail["request_id"], int(detail["revision"])
        if str(ref[1]) != detail["revision"]:
            raise ValueError
        req = versions[ref]
        body = _link("要求を選び直す", scope="request", **context)
        body += _section(f"{req.id}　第{ref[1]}版", _row("担当", escape(req.owner)) +
                         _row("受入条件", "<br>".join(map(escape, req.criteria))) +
                         (_row("不足情報", "<br>".join(map(escape, req.missing))) if req.missing else ""))
        body += reports(ref)
        if answer_token:
            from .management_answers import editor
            body += editor(project, ref, answer_token)
        for kind, parent, child in sorted(project.lineage):
            if ref in (parent, child):
                label = "分割" if kind == "split" else "統合"
                body += _row(label + ("先" if ref == parent else "元"),
                             request(child if ref == parent else parent))
        for issue, target in sorted(project.issues):
            if target == ref:
                body += _row("Quality Issues", _link(issue, area="quality", issue_id=issue, **context))
        body += _section("計画", "<br>".join(map(plan, sorted(plans.get(ref, ())))) or
                         "この版に対応する計画を確認できません。", "data-plans")
        related = [run(pair) for pair in runs if any(
            r["relationship"] != "repository_common" and _ref(r) == ref for r in links[pair[1]])]
        body += _section("関連する実行", ("<br>".join(related) or "照合済みの実行はありません。")
                         + "<br>" + _link("実行一覧へ", scope="execution", **context))
        body += _section("下書き", '<label>このタブ内のメモ（送信されません）'
                         '<textarea autocomplete="off" rows="3" id="draft"></textarea></label>')
    elif mode == "execution" and detail:
        pair = detail["source"], detail["run_id"]
        log = runs[pair]
        body = _link("実行一覧へ", scope="execution", **context)
        body += _section(pair[1], _row("出所", escape(pair[0])) + _row("Skill", escape(log["skill_id"])) +
                         _row("ログの完了判定", escape(log["closure"])) + _row("SHA-256", escape(log["sha256"])))
        body += _section("関連する要求", parents(pair[1]))
        for xid, target in sorted(project.knowledge):
            if target == pair:
                body += _row("XID Usage", _link(xid, panel="xids", xid=xid, **context))
        records = {(r["plan_hash"], r["dispatch_id"]) for r in links[pair[1]]
                   if r["relationship"] == "execution"}
        if pair in receipts:
            records.add(receipts[pair])
        for digest, dispatch in sorted(records):
            url = escape(urlencode(dict(project=key, plan_hash=digest, dispatch_id=dispatch, run_id=pair[1])))
            body += _row("実行記録", plan(digest) + f'　<a href="/api/pm-run?{url}">ログ原本</a>')
    else:
        body = ""
        if mode != "execution":
            if journal:
                body += _section(f'案件の記録　{journal["revision"]}', _reports(journal))
            rows = []
            for ref in sorted(versions):
                summary = escape("、".join(versions[ref].criteria))
                if ref in roles:
                    report_id = escape(json.dumps([key, *ref]))
                    summary += (f'<details data-report="{report_id}"><summary>第一報・判断を開く</summary>'
                                f'{reports(ref)}</details>')
                rows.append(f'<div data-item>{_row(ref[0], request(ref) + "　" + summary)}</div>')
            count = len({ref[0] for ref in versions})
            heads = {}
            for rid, rev in sorted(versions):
                heads[rid] = rev
            pending = [roles.get(ref, {}).get("decision_request") or {} for ref in heads.items()]
            waits = sum(r.get("status") == "pending" and r.get("recipient") == "human" for r in pending)
            body += _section(f"要求 {count}件（履歴を含む）　現行版の人の判断待ち {waits}件",
                             "".join(rows) or "要求を確認できません。")
        if mode != "request":
            rows = [f'<div data-item>{_row(log["skill_id"], run(pair) + "　" + parents(pair[1]))}</div>'
                    for pair, log in sorted(runs.items())]
            body += _section(f"実行 {len(runs)}件", "".join(rows) or "実行を確認できません。")
    if project.history_messages:
        body += _section("案件の実行履歴の不足・不整合",
                         "<br>".join(map(escape, project.history_messages)))
    return body


_RESUME_REASONS = {
    "unavailable": "現在の質問を確認できません。",
    "repair_reports": "必要な報告と証拠を確認してください。",
    "obtain_decision": "判断を取得してください。",
    "renew_decision_after_reports": "報告の収集後に改めて判断を取得してください。",
    "approve_plan": "計画の承認を取得してください。",
    "assign_dispatch": "実行担当を割り当ててください。",
    "request_permission": "操作の許可を申請してください。",
    "verify_apply": "適用内容を検証してください。",
}


def _resume_reason(code):
    if code.startswith("collect_report:"):
        return f"{code.partition(':')[2]}の報告を収集してください。"
    return _RESUME_REASONS.get(code, "準備状況を確認できません。")


def _resume_form(key, rows, token):
    reasons, options = [], []
    for index, ((question, version), goal, readiness) in enumerate(rows, 1):
        label = goal or "目的未設定"
        message = "".join(map(_resume_reason, readiness.blockers)) or "実行の準備が整っています。"
        reasons.append(_row(f"{index}. {label}（{question} 第{version}版）", escape(message)))
        options.append(f'<option value="{index}" data-question="{escape(question)}" '
                       f'data-version="{escape(str(version))}">{escape(label)}</option>')
    if not options:
        return ""
    return _section("質問の再開", "".join(reasons) + f"""
      <form data-resume data-project="{escape(key)}" data-csrf="{escape(token)}"
            method="post" action="/api/management/resume">
        <p>質問を再開しても、作業は自動で実行されません。</p>
        <label>再開する質問<select required autocomplete="off">
          <option value="">質問を選択してください</option>{"".join(options)}
        </select></label>
        <p data-selection></p>
        <button type="submit">選択した質問を再開</button>
        <p role="status"></p>
      </form>""")


_SCRIPT = """
(() => {
  const main = document.querySelector('[data-management]');
  const original = main.innerHTML;
  const key = 'xrefkit.management.' + main.dataset.identity;
  const search = document.getElementById('search');
  const draft = document.getElementById('draft');
  const reports = [...main.querySelectorAll('details')];
  const selectors = [...main.querySelectorAll('.console-picker select')];
  const resume = main.querySelector('form[data-resume]');
  if (resume) {
    const select = resume.querySelector('select');
    const button = resume.querySelector('button');
    const status = resume.querySelector('[role="status"]');
    select.onchange = () => {
      const ref = select.selectedOptions[0]?.dataset;
      resume.querySelector('[data-selection]').textContent = select.value
        ? ref.question + ' 第' + ref.version + '版' : '';
    };
    resume.onsubmit = async event => {
      event.preventDefault();
      if (!select.value || button.disabled) return;
      const ref = select.selectedOptions[0].dataset;
      const payload = {pm_project:resume.dataset.project, question:ref.question, version:Number(ref.version)};
      button.disabled = select.disabled = true;
      status.textContent = '再開を確認しています。';
      try {
        const response = await fetch(resume.action, {
          method:'POST', mode:'same-origin', redirect:'error',
          headers:{'Content-Type':'application/json', 'X-XRefKit-CSRF':resume.dataset.csrf},
          body:JSON.stringify(payload)
        });
        if (!response.ok || (await response.json()).status !== 'resumed') throw Error();
        status.textContent = '質問を再開しました。';
      } catch {
        status.textContent = '再開を確認できません。ページを更新して最新の状態を確認してください。';
      }
    };
  }
  function filter() {
    if (!search) return;
    const query = search.value.trim().toLowerCase();
    for (const item of main.querySelectorAll('[data-item]'))
      item.hidden = !item.textContent.toLowerCase().includes(query);
  }
  function save() {
    const state = {search:search?.value,draft:draft?.value,
                   open:reports.filter(d=>d.open).map(d=>d.dataset.report)};
    try { sessionStorage.setItem(key, JSON.stringify(state)); }
    catch { document.getElementById('storage-warning').hidden = false; }
  }
  function restore() {
    try {
      const state = JSON.parse(sessionStorage.getItem(key) || '{}');
      if (search) search.value = state.search || '';
      if (draft) draft.value = state.draft || '';
      reports.forEach(d=>d.open = Boolean(state.open?.includes(d.dataset.report)));
    } catch { document.getElementById('storage-warning').hidden = false; }
    filter();
  }
  for (const select of selectors)
    select.onchange = () => { save(); location.assign(select.value); };
  search?.addEventListener('input',()=>{filter();save()});
  draft?.addEventListener('input',save);
  reports.forEach(d=>d.addEventListener('toggle',save));
  restore();
  const editor = document.getElementById('answer-editor');
  if (draft) {
    const storageKey = key + '.answer';
    const warning = document.getElementById('storage-warning');
    let saved;
    try { saved = JSON.parse(sessionStorage.getItem(storageKey)); }
    catch { warning.hidden = false; }
    if (editor) {
      const target = editor.dataset;
      const input = document.getElementById('answer');
      const changed = document.getElementById('changed');
      const send = document.getElementById('send-answer');
      const status = document.getElementById('answer-status');
      let digest = saved ? saved.digest : target.reportDigest;
      input.value = saved?.text || '';
      function update() {
        changed.hidden = digest === target.reportDigest;
        send.disabled = !changed.hidden || !input.value.trim() || input.readOnly;
      }
      function persist() {
        update();
        try {
          if (!input.value && changed.hidden) sessionStorage.removeItem(storageKey);
          else sessionStorage.setItem(storageKey, JSON.stringify({digest, text:input.value}));
        } catch { warning.hidden = false; }
      }
      update();
      input.oninput = persist;
      document.getElementById('review').onclick = () => {
        digest = target.reportDigest;
        status.textContent = '内容を再確認してから登録してください。';
        persist();
      };
      send.onclick = async () => {
        if (send.disabled || digest !== target.reportDigest) return;
        input.readOnly = true;
        persist();
        status.textContent = '登録中…';
        try {
          const result = await fetch('/api/management/answer', {
            method:'POST', mode:'same-origin', redirect:'error',
            headers:{'Content-Type':'application/json','X-XRefKit-CSRF':target.csrf},
            body:JSON.stringify({pm_project:target.project, request_id:target.request,
              revision:Number(target.revision), report_digest:digest, text:input.value})
          });
          if (!result.ok || !(await result.json()).saved) throw Error();
          if (main.hidden) return;
          sessionStorage.removeItem(storageKey);
          location.reload();
        } catch {
          status.textContent = '登録を確認できません。再読み込みして報告と登録内容を確認してください。';
          input.readOnly = false;
          update();
        }
      };
      // Refresh changed evidence only. Never discard input if storage failed.
      async function refresh() {
        try {
          if (document.hidden || main.hidden || input.readOnly || !warning.hidden) return;
          const response = await fetch(location.href, {cache:'no-store', mode:'same-origin', redirect:'error'});
          const page = new DOMParser().parseFromString(await response.text(), 'text/html');
          if ((response.status === 404 || response.status === 403 ||
              (response.ok && page.querySelector('[data-management]')?.innerHTML !== original))
              && warning.hidden && !input.readOnly && !main.hidden) location.reload();
        } catch { status.textContent = '自動更新できませんでした。'; }
        finally { setTimeout(refresh, 15000); }
      }
      setTimeout(refresh, 15000);
    } else if (saved?.text) {
      const note = document.createElement('p');
      note.textContent = 'この版の回答は登録できません。保存した下書き';
      const copy = document.createElement('pre');
      copy.textContent = saved.text;
      draft.closest('section').append(note, copy);
    }
  }
  window.addEventListener('pagehide',()=>{main.hidden=true});
  window.addEventListener('pageshow',e=>{
    if (e.persisted) location.reload();
    else {
      resume?.reset();
      selectors.forEach(s=>s.selectedIndex = [...s.options].findIndex(o=>o.defaultSelected));
      restore();
    }
  });
})();
"""


def render(root, query, *, answer_token="", resume=None, resume_token=""):
    try:
        if any(len(v) != 1 or not v[0] for v in query.values()):
            return None
        detail = {k: v[0] for k, v in query.items()}
        if detail.pop("area", "runtime") != "runtime":
            return None
        mode = detail.pop("scope")
        key = detail.pop("pm_project", None)
        expected = {"repository": set(), "request": {"request_id", "revision"},
                    "execution": {"source", "run_id"}}[mode]
        if detail and set(detail) != expected:
            return None
        projects = pm_project_scopes(root)
        if key is None and len(projects) == 1:
            key = next(iter(projects))
        if (key is not None and key not in projects) or (detail and key is None):
            return None
        selected = [key] if key else projects
        context = dict(pm_project=key) if key else {}
        options = "".join(f'<option value="{_url(scope=m, **context)}"'
                          f'{" selected" if m == mode else ""}>{label}</option>'
                          for m, label in _MODES.items())
        picker = f'<label>管理単位<select id="mode" autocomplete="off">{options}</select></label>'
        if mode != "repository":
            picker += _link("リポジトリ全体へ", scope="repository", **context)
        if projects:
            options = "".join(f'<option value="{_url(scope=mode, pm_project=k)}"'
                              f'{" selected" if key == k else ""}>{escape(k)}</option>' for k in projects)
            picker += (f'<label>案件<select autocomplete="off"><option value="{_url(scope=mode)}"'
                       f'{" selected" if not key else ""}>'
                       f'全案件</option>{options}</select></label>')
        ids, parts, revisions = set(), [], []
        resume_form = ""
        for k in selected:
            try:
                project = _project(root, k, *projects[k])
                section = _content(k, mode, detail, project, answer_token)
                if mode == "request" and detail and resume is not None and resume_token:
                    try:
                        resume_form = _resume_form(k, resume.snapshot(k), resume_token)
                    except Exception:
                        section += _section("質問の再開", "再開候補を確認できません。")
                    section += resume_form
            except (ImportError, *_INVALID):
                if detail:
                    return None
                parts.append(_section(k, "記録を確認できません。"))
                continue
            ids.update((k, ref[0]) for ref in project.versions)
            revisions.append(([project.scope[name] for name in _FIELDS],
                              sorted(project.versions) if not detail and mode != "execution" else []))
            if mode == "request" and key:
                choices = [(dict(request_id=rid, revision=str(rev)), f"{rid}　第{rev}版")
                           for rid, rev in sorted(project.versions)]
                options = "".join(
                    f'<option value="{_url(scope=mode, **context, **ref)}"'
                    f'{" selected" if detail == ref else ""}>{escape(label)}</option>'
                    for ref, label in [({}, "要求を選択"), *choices])
                picker += f'<label>要求<select autocomplete="off">{options}</select></label>'
            parts.append(_section(k, section) if not key else section)
        if pm_project_scopes(root) != projects:
            return None
        identity = [str(root.resolve()), key, mode, sorted(detail.items()), revisions]
        token = sha256(json.dumps(identity).encode()).hexdigest()
        search = '' if detail else '<label>検索　<input id="search" type="search" autocomplete="off"></label>'
        origin = dict(context, from_scope=mode, **{"from_" + k: v for k, v in detail.items()})
        css = Path(__file__).with_name("dashboard.css").read_text("utf-8")
        return f"""<!doctype html><html lang="ja"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_MODES[mode]} | XRefKit Management Console</title><style>{css}</style></head>
<body class="management" data-console-area="runtime"><header><h1>XRefKit Management Console</h1>
<p class="sub">{"回答は任意です" if answer_token else "質問を再開できます" if resume_form else "閲覧専用"}</p></header>
<main class="console-area" data-management="{mode}" data-request-count="{len(ids)}" data-identity="{token}">
<nav class="console-picker">{picker}</nav>
<div class="console-hero"><div><small>{mode}</small><h2>{_MODES[mode]}</h2>
<p>{escape(key or "全案件")}</p></div></div>
<p hidden id="storage-warning">このタブでは入力を保存できません。</p>
{search}{"".join(parts) or "表示できる案件がありません。"}
{_routes(origin)}</main><script>{_SCRIPT}</script></body></html>"""
    except _INVALID:
        return None
