"""Opt-in Desktop host bridge. Inputs are authorized excerpts, never paths to open."""
from datetime import date
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from . import process as pm, process_blocks, project_brief
from .desktop_continuity import _directory, _ensure_bindings, _require
from .desktop_permissions import check_assignment
from .schedule import _bytes, _hash, _lock

from . import pm_incidents as incidents

FILE = "desktop-intake.json"


def read(root):
    path = root / FILE
    _require(path.resolve() == path, "redirected desktop record")
    import time
    for attempt in range(7):
        try:
            return pm._read(path)
        except FileNotFoundError:
            return None
        except PermissionError as exc:
            if (getattr(exc, "winerror", None) not in (5,32,33) and
                    not (sys.platform=="win32" and exc.errno==13)) or attempt==6:
                raise
            time.sleep(0.005*(2**attempt))


def saved_problem(root):
    """A broken control record cannot prove that the preceding save completed."""
    if not (root / FILE).exists():
        return None
    try:
        state = read(root)
        _require(isinstance(state, dict) and isinstance(state["project"], str)
                 and isinstance(state["title"], str) and isinstance(state["stop"], str)
                 and isinstance(state["pending"], list) and isinstance(state["results"], dict)
                 and isinstance(state["sources"], list), "invalid intake state")
        events = pm._events(root)
        plans, current, _, _ = pm._replay(events)
        _require(not state.get("proposal") or state["proposal"] in plans, "missing proposal")
        _require(not state.get("decisions") or current or not any(
            row["intent"] == "approve" for row in state["decisions"]), "missing approved history")
        if (root / "gantt-history.json").exists() or plans:
            pm.read_history(root)
            if current:
                pm._check_details(root, plans[current])
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError):
        return "直前の保存作業は未完了です。受付・計画・日程の保存ファイルを復旧して照合してください。"
    return None


def incomplete(project, reason):
    return dict(project=project, stop="incomplete_save", proposal=None, current=None,
                questions=[reason], dispatches={}, revisions=[], sources=[], results=[])


def candidates(repo, db, session, access):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='desktop_bindings'").fetchone():
        return []
    result = []
    for project, in db.execute("SELECT DISTINCT project FROM desktop_bindings WHERE session=?", (session,)):
        if access(session, project, "status") is True:
            root = _directory(repo, project)
            state = read(root)
            result.append(dict(project=project, title=state["title"] if state else project,
                               reason="同一会話の受付", legacy=not state))
    return result


def status(root, project):
    state = read(root)
    _require(state and state["project"] == project, "unknown document project")
    events = pm._events(root)
    plans, current, _, runs = pm._replay(events)
    if state.get("proposal") and state.get("basis") != _hash(_bytes(events)):
        state["stop"] = "replanning"
    if current:
        active = pm._current(root, events)["executions"]
        runs.update(active)
        exhausted = [r for r in active.values() if r["status"] == "blocked"
                     and r.get("reason", "").startswith("未完了・差し戻し上限")]
        if exhausted and not state.get("proposal"):
            state.update(stop="return_limit", questions=[r["reason"] for r in exhausted])
        damaged = [r for r in active.values() if r.get("incomplete_save")]
        if damaged:
            state.update(stop="incomplete_save", proposal=None,
                         questions=[r["task"] + "：" + r["reason"] for r in damaged])
    from .progress_screen import project_snapshot
    snapshot = project_snapshot(root)
    _require(pm._events(root) == events and snapshot["proposal"] == state.get("proposal"),
             "project updated during status inquiry")
    if snapshot["handoff"].get("technical") and not state.get("proposal") and not any(r.get("incomplete_save") for r in runs.values()):
        state["stop"] = "technical_hold"
    return dict(project=project, current=current, proposal=state.get("proposal"),
                snapshot_id=snapshot["snapshot_id"], handoff=snapshot["handoff"], progress=snapshot["desktop_status"],
                stages=[[{k:n[k] for k in ("task","title","state","label")} for n in batch] for batch in snapshot["stages"]],
                stop=state["stop"], questions=snapshot["questions"],
                revisions=list(plans), dispatches=runs, sources=state["sources"])


def source(document):
    raw = document["content"]
    sections = document["sections"]
    text = raw.decode("utf-8-sig")
    _require(isinstance(sections, (tuple, list)) and sections and
             all(isinstance(s, str) and s.strip() and s in text for s in sections), "missing quoted section")
    return dict(name=Path(document["name"]).name, sha256=_hash(raw),
                repository=document["repository"], branch=document["branch"],
                headings=[s.splitlines()[0] for s in sections], sections=list(sections))


def receive(root, db, session, run, project, intent, fields):
    doc = fields.pop("document", None)
    analyzer = fields.pop("analyzer", None)
    authenticate = fields.pop("authenticate", None)
    authorize = fields.pop("authorize", None)
    day = fields.pop("as_of", date.today().isoformat())
    fingerprint = _hash(_bytes([session, project, intent, fields,
                                {**doc, "content": _hash(doc["content"])} if doc else None]))
    db.execute("BEGIN IMMEDIATE")
    try:
        db.execute("""CREATE TABLE IF NOT EXISTS project_turns(
            run TEXT PRIMARY KEY, session TEXT NOT NULL, project TEXT NOT NULL,
            action TEXT NOT NULL, revision TEXT NOT NULL)""")
        _ensure_bindings(db)
        db.execute("""CREATE TABLE IF NOT EXISTS document_receipts(
            run TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, project TEXT NOT NULL)""")
        prior = db.execute("SELECT fingerprint FROM document_receipts WHERE run=?", (run,)).fetchone()
        if prior:
            _require(prior[0] == fingerprint, "conflicting receipt")
        else:
            if intent == "new":
                _require(not root.exists(), "existing project requires selection")
                owner = session
            else:
                row = db.execute("""SELECT b.owner FROM desktop_bindings b JOIN project_turns t
                    ON t.run=b.run AND t.session=b.session AND t.project=b.project
                    WHERE b.project=? AND b.run=?""", (project, project)).fetchone()
                _require(row and read(root), "unbound or legacy project")
                owner = row[0]
            db.execute("INSERT INTO document_receipts VALUES(?,?,?)", (run, fingerprint, project))
            db.execute("INSERT INTO project_turns VALUES(?,?,?,?,?)", (run, session, project, intent, "pending"))
            db.execute("INSERT INTO desktop_bindings VALUES(?,?,?,?)", (run, session, project, owner))
        db.commit()
    except BaseException:
        db.rollback()
        raise
    # Serialize accepted turns per project, without holding the queue's writer
    # lock during analysis. SQLite releases the lease on process termination.
    root.mkdir(parents=True, exist_ok=True)
    lease = root / ".desktop-turns.sqlite"
    _require(lease.resolve() == lease, "redirected Desktop lease")
    with closing(sqlite3.connect(lease, timeout=60)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        state = read(root)
        if state is None:
            _require(intent == "new" and not pm._events(root), "missing project receipt")
            state = dict(project=project, title=fields["title"], sources=[], pending=[], results={}, stop="受付")
        _require(state["project"] == project, "project mismatch")
        previous = state["results"].get(run)
        if previous and retryable_history_conflict(root, state, run, intent):
            state.setdefault("recovery_history", []).append(previous)
            del state["results"][run]
            state.update(stop="replanning", questions=[])
        if run not in state["results"]:
            try:
                result = apply(root, state, run, intent, fields, doc, day, analyzer, authenticate, authorize)
            except PermissionError:
                raise
            except (OSError, sqlite3.Error, pm.HistoryFailure) as exc:
                if isinstance(exc, OSError) and any(e.get("source_ref")=="desktop/"+run for e in pm._events(root)):
                    # Let the host replay the same authenticated receipt; do not cache an
                    # interruption as a final answer after the PM event was committed.
                    raise
                result = technical_hold(root, state, run, exc)
            if result["stop"] == "awaiting_plan_approval" and not any(
                    e.get("source_ref") == "desktop/" + run and e["operation"] == "propose"
                    and _hash(_bytes(e["value"])) == result.get("plan_hash") for e in pm._events(root)):
                if not (intent == "replan" and result.get("plan_hash") in pm._replay(pm._events(root))[0]):
                    result = technical_hold(root, state, run, pm.HistoryFailure("proposal not persisted"))
            state["results"][run] = dict(result, project=project, receipt=run)
            project_brief._save(root / FILE, state)
            persisted = read(root)
            if not persisted or persisted.get("results", {}).get(run) != state["results"][run]:
                return technical_hold(root, state, run, pm.HistoryFailure("receipt projection missing"))
        result = state["results"][run]
        with db:
            db.execute("UPDATE project_turns SET revision=? WHERE run=?",
                       (result.get("plan_hash") or result["stop"], run))
        return result


def technical_hold(root, state, run, exc):
    current = pm._replay(pm._events(root))[1]
    key = incidents.report(root, "H06", dict(project=state["project"], plan=current, receipt=run),
                           type(exc).__name__, receipt=run, facts=[str(exc)[:400]],
                           missing=["保存済み範囲・履歴整合性"], evidence=[FILE, "process-history.json"])
    state.update(stop="technical_hold", questions=[], proposal=None, base=current)
    state.pop("inflight", None)
    state.pop("phase", None)
    return dict(stop="technical_hold", questions=[], incident=key)


def retryable_history_conflict(root, state, run, intent):
    """Retry only an authenticated, pending change with the original receipt."""
    previous = state["results"].get(run, {})
    error = ["history locked; inspect owner before recovering a stale lock"]
    if not (intent == "change" and state["pending"] == [run] and not state.get("proposal")
            and previous.get("receipt") == run and previous.get("stop") == state["stop"] == "needs_clarification"
            and previous.get("questions") == state.get("questions") == error
            and not state.get("inflight") and not (root / ".schedule.lock").exists()):
        return False
    events = pm._events(root)
    _, current, _, runs = pm._replay(events)
    return bool(current and current == state.get("base")
                and not any(r["status"] == "running" for r in runs.values())
                and not any(e.get("source_ref") == "desktop/" + run for e in events))


def apply(root, state, run, intent, fields, doc, day, analyzer, authenticate, authorize):
    ref = "desktop/" + run
    events = pm._events(root)
    plans, current, _, runs = pm._replay(events)
    saved = next((e for e in events if e.get("source_ref") == ref), None)
    _require(state.get("inflight", run) == run, "reconcile incomplete receipt first")
    if intent == "note":
        state.setdefault("notes", []).append(dict(ref=ref, text=fields["text"]))
        return dict(stop="recorded", plan_hash=current)
    if intent in ("approve", "reject"):
        digest = fields["decision"]["plan_hash"]
        _require(digest and digest == state.get("proposal"), "stale proposal")
        if not saved:
            _require(authenticate(state["project"], intent, fields["decision"]) is True, "unauthorized decision")
            _require(current == state.get("base") and _hash(_bytes(events)) == state["basis"],
                     "history changed; replan against current results")
            if intent == "approve":
                _require(not any(row["status"] == "running" for row in runs.values()),
                         "reconcile outstanding dispatch before approval")
                _require(fields["decision"].get("previous") == current, "stale decision")
                pm._approval(plans[digest], fields["decision"])
                for task in process_blocks._tasks(plans[digest]).values():
                    try:
                        check_assignment(authorize, state["project"], digest, task)
                    except PermissionError as exc:
                        state["question_role"] = "H05"
                        state["questions"] = [str(exc) + "。担当と権限の確認後に同じ承認記録で再開してください。"]
                        project_brief._save(root / FILE, state)
                        raise
                active = pm._current(root, events)["executions"] if current else {}
                _require(not any(r.get("incomplete_save") for r in active.values()),
                         "保存ファイルを復旧して未完了工程を照合してください")
                carry = reusable(plans.get(current), plans[digest], active)
                for key in carry:
                    process_blocks._verify_files(root, runs[key]["products"])
                _require(fields["decision"].get("reuse_dispatches", []) == carry, "review reusable results")
                state["inflight"] = run
                project_brief._save(root / FILE, state)
                try:
                    pm.record(root, "approve", fields["decision"], analysis_basis=state["basis"], source_ref=ref)
                except ValueError:
                    if not any(e.get("source_ref") == ref for e in pm._events(root)):
                        state.pop("inflight")
                        project_brief._save(root / FILE, state)
                    raise
        else:
            _require(saved["operation"] == "approve" and saved["value"] == fields["decision"], "decision conflict")
        state.pop("inflight", None)
        state["proposal"] = None
        state["questions"] = []
        state.setdefault("decisions", []).append(dict(ref=ref, intent=intent, decision=fields["decision"],
                                                       requests=state["pending"]))
        if intent == "reject":
            state["requests"] = [r for r in state["requests"] if r["receipt"] not in state["pending"]]
        state["pending"] = []
        state.pop("question_role", None)
        state["stop"] = "approved" if intent == "approve" else "rejected"
        return dict(stop=state["stop"], plan_hash=digest if intent == "approve" else current)
    prior_proposal = state.get("proposal")
    if intent == "replan" and not saved and state.get("inflight") != run:
        _require(state.get("proposal") and state["pending"] and current == state["base"]
                 and state["basis"] != _hash(_bytes(events)), "no stale proposal to refresh")
    if not saved:
        if run not in state["pending"]:
            state["pending"].append(run)
            if intent != "replan":
                state.setdefault("requests", []).append(dict(receipt=run, text=fields["text"]))
            state["proposal"] = None
            state["stop"] = "requirements_analysis"
            state["questions"] = []
            if doc:
                state["sources"].append(source(doc))
        state["inflight"] = run
        with _lock(root):
            project_brief._save(root / FILE, state)
        from .delivery import assess
        state["approach"]=assess(" ".join(r["text"] for r in state["requests"]), bool(state["sources"]))
        def phase(label):
            state["phase"]=label
            project_brief._save(root/FILE,state)
        phase("資料確認中" if doc else "依頼受付中")
        if fields.get("document_error"):
            result = dict(stop="needs_clarification", questions=[fields["document_error"]])
        elif fields.get("awaiting_detail"):
            state["request_summary"] = state["requests"][0]["text"]
            result = dict(stop="needs_clarification", questions=["詳細日程と担当の確認待ち。承認前の作業は未着手です。"])
        elif not state["sources"] and not any(
            s.get("kind") == "interview" and s.get("source_ref") == "desktop/" + state["project"]
            for s in fields.get("analysis_sources", [])
        ):
            result = dict(stop="needs_clarification", questions=["資料確認待ち。参照できる資料を指定してください。"])
        elif not fields.get("analysis_sources") or not fields.get("quality_model"):
            result = dict(stop="needs_clarification", questions=["分析根拠と品質モデルを確認してください。"])
        else:
            if analyzer is None:
                from .confirmation_interpreter import analyze_project
                analyzer = analyze_project
            submission = dict(source_ref=ref, trigger="request",
                              text=_bytes(dict(requests=state["requests"], evidence=state["sources"],
                                               notes=state.get("notes", []))).decode(),
                              analysis_sources=fields["analysis_sources"], quality_model=fields["quality_model"])

            def analyze(task):
                phase({"requirements_analysis":"要求分析中","planning":"計画立案中","replanning":"変更影響分析中"}.get(task["stage"],"進め方の検討中"))
                response = analyzer({**task, "desktop_project": state["title"],
                                     "pending_receipts": list(state["pending"]),
                                     "approved_details": pm.read_history(root)["approved"]})
                if task["stage"] in ("planning", "replanning") and response.get("status") == "ready":
                    phase("計画評価中")
                    plan = response["record"]
                    _require(plan["schema_version"] == 2 and plan["project"] == state["title"],
                             "expected schema 2 for selected project")
                    _require(plan["analysis_sources"] == submission["analysis_sources"]
                             and plan["quality_model"] == submission["quality_model"], "analysis basis mismatch")
                    if current:
                        _require(plan["goal"] == plans[current]["goal"] and plan.get("change_reason"),
                                 "revision must preserve goal and explain the change")
                    pm._check_details(root, plan)
                    if current:
                        # Bind the proposal to the exact accepted work considered
                        # during planning, even when the requested delta is unchanged.
                        carry = reusable(plans[current], plan, pm._current(root, events)["executions"])
                        tasks = process_blocks._tasks(plan)
                        plan = dict(plan, reuse=[r for r in plan["reuse"] if not r["id"].startswith("desktop-dispatch-")])
                        for dispatch in carry:
                            row = runs[dispatch]
                            task = tasks[row["detail_plan"], row["task"]]
                            plan["reuse"].append(dict(id="desktop-dispatch-" + dispatch,
                                                      version_ref=row["plan_hash"],
                                                      evidence_ref=row["evidence_refs"][0],
                                                      assessment="usable", action="再利用候補",
                                                      requirements=task["requirement_ids"]))
                        response = dict(response, record=plan)
                return response

            # A returning worker may update the basis during analysis. Retry
            # only this pending receipt, never a proposal already persisted.
            for attempt in range(3):
                before = pm._events(root)
                try:
                    result = pm.intake(root, submission, day, analyze, None)
                    break
                except (ValueError, KeyError, TypeError) as error:
                    after = pm._events(root)
                    if any(e.get("source_ref") == ref for e in after):
                        raise
                    delta = after[len(before):]
                    if (attempt < 2 and after[:len(before)] == before and delta
                            and all(e["operation"] == "task_result" for e in delta)
                            and str(error) == "project records changed during requirements analysis; analyze the input again"):
                        continue
                    return technical_hold(root, state, run, error)
                    break
    else:
        _require(saved["operation"] == "propose", "unexpected receipt event")
        result = dict(stop="awaiting_plan_approval", plan_hash=_hash(_bytes(saved["value"])), results=[])
    state.pop("inflight", None)
    state.pop("question_role", None)
    if result["stop"] == "needs_clarification":
        state["question_role"] = ("H04" if fields.get("document_error") or not state["sources"] and
                                  not fields.get("analysis_sources") else
                                  "H03" if fields.get("awaiting_detail") else "H02")
    history = pm._events(root)
    if result.get("plan_hash"):
        position = next((i for i, e in enumerate(history)
                         if e.get("source_ref") == ref and e["operation"] == "propose"), None)
        if position is None:
            # A result for the changed task is ineligible for carry-over.
            # The recomputed proposal can therefore be byte-identical.
            _require(intent == "replan" and prior_proposal == result["plan_hash"]
                     and prior_proposal in plans and history == events,
                     "missing or conflicting proposal receipt")
        else:
            history = history[:position + 1]
    state.pop("phase",None)
    state.update(stop=result["stop"], questions=result.get("questions", []),
                 proposal=result.get("plan_hash"), base=current, basis=_hash(_bytes(history)))
    if state["proposal"]:
        versions, _, _, _ = pm._replay(history)
        selected = versions[state["proposal"]]
        from .delivery import assessment
        state.setdefault("assessments",{})[state["proposal"]] = assessment(selected,state)
        state["reuse"] = reusable(versions.get(current), selected,
                                  pm._current(root, history)["executions"] if current else {})
        result["reuse_dispatches"] = state["reuse"]
    return result


def _order_only(previous, proposal):
    """Only compare the membership of a native linear schedule, never ignore policy changes."""
    if "承認日程の組替え" not in proposal.get("change_reason",""):
        return False
    def common(plan):
        groups = plan["work_groups"]
        rules = plan["policies"]
        gates = plan["milestones"]
        details = plan["detail_plans"]
        if not len(groups)==len(rules)==len(gates)==len(details)==1:
            return None
        tasks = groups[0]["tasks"]
        ids = [t["id"] for t in tasks]
        if (rules[0]["requirements"]!=ids or gates[0]["requirements"]!=ids
                or gates[0]["artifacts"]!=ids or gates[0]["criteria"] != [t["purpose"]+"を受領" for t in tasks]
                or plan["execution_order"] != [[dict(detail_plan=t["detail_plan"],task=t["id"])] for t in tasks]
                or any(t["inputs"]!=ids[max(i-1,0):i] for i,t in enumerate(tasks))):
            return None
        return dict(detail=details[0]["id"],group=dict(groups[0],tasks=[]),
                    rule=dict(rules[0],requirements=[]),
                    gate=dict(gates[0],requirements=[],artifacts=[],criteria=[]))
    meta = common(previous)
    return meta is not None and meta==common(proposal) and all(
        previous.get(k)==proposal.get(k) for k in ("goal","project","rules_ref","quality_model",
        "evaluation_criteria","stakeholders","evaluation_target","analysis_sources"))


def same_conditions(previous, proposal, old, new, reorder=None):
    before = process_blocks._requirement_context(previous,old)
    after = process_blocks._requirement_context(proposal,new)
    if reorder is None:
        reorder=_order_only(previous,proposal)
    if reorder:
        for context,task in ((before,old),(after,new)):
            context["policies"]=[dict(rule,requirements=task["requirement_ids"]) for rule in context["policies"]]
    return before==after


def reusable(previous, proposal, runs):
    """Conservatively retain only identical task contracts and their input chain."""
    reorder = previous and _order_only(previous,proposal)
    if not previous or not reorder and any(previous.get(k) != proposal.get(k) for k in (
        "rules_ref", "quality_model", "policies", "milestones", "detail_plans", "evaluation_criteria",
        "execution_order", "stakeholders", "evaluation_target"
    )):
        return []

    def groups(plan):
        return [{**group, "tasks": [(t["detail_plan"], t["id"]) for t in group["tasks"]]}
                for group in plan["work_groups"]]
    if not reorder and groups(previous) != groups(proposal):
        return []
    old = process_blocks._tasks(previous)
    new = process_blocks._tasks(proposal)
    accepted = []
    outputs = set()
    for dispatch, run in runs.items():
        key = run["detail_plan"], run["task"]
        task = new.get(key)
        if run["status"] != "done" or not task or task != old.get(key):
            continue
        if not set(task["inputs"]) <= outputs:
            continue
        if not same_conditions(previous,proposal,old[key],task,reorder):
            continue
        accepted.append(dispatch)
        outputs.update(task["outputs"])
    return accepted


class PendingInput(Exception):
    """An already registered input prevents a new dispatch, not a permission denial."""


class Assignment:
    """Native runner restricted to a single Desktop case and revision."""

    def __init__(self, project, revision, authorize, execute):
        self.project = project
        self.revision = revision
        self.authorize = authorize
        self.execute = execute

    def check(self, state, revision, task, dispatch=None):
        _require(self.project == state["project"] and self.revision == revision, "stale assignment")
        check_assignment(self.authorize, self.project, revision, task, dispatch)

    def __call__(self, request):
        self.check({"project": self.project}, request["plan_hash"], request["work"], request["dispatch_id"])
        return self.execute(dict(request, project_id=self.project))


def hold(root, runner, revision, stage):
    state = read(root)
    if not state:
        return None
    incidents.escalate_due(root)
    if incidents.outstanding(root):
        return "technical_hold"
    if state.get("inflight") or state["pending"]:
        return state["stop"]
    if not isinstance(runner, Assignment):
        return "desktop_assignment_required"
    from .response_checks import decision_mode
    from .delivery import admission
    master = pm.current(root)
    tasks = process_blocks._tasks(master["plan"])
    gated = {out for t in tasks.values() if decision_mode(t) == "successor" for out in t["outputs"]}
    if any(decision_mode(t) == "before" or gated.intersection(t["inputs"]) for _, t, _ in stage):
        state["question_role"] = "H02"
        state["questions"] = ["運用責任者の判断待ち。開始に必要な決定を記録してください。"]
        project_brief._save(root/FILE, state)
        return "decision_hold"
    retries = pm._replay(pm._events(root))[3]
    for _, task, _ in stage:
        extra = []
        for prior in retries.values():
            if (prior["status"]=="retry_authorized" and prior["plan_hash"]==revision and
                    (prior["detail_plan"],prior["task"])==(task["detail_plan"],task["id"])):
                stamp=prior["exception"]["evidence_digest"]
                path=root/("retry-"+stamp+".json")
                _require(path.resolve()==path,"invalid retry source")
                proof=pm._read(path)
                _require(_hash(_bytes(proof))==stamp,"invalid retry evidence")
                extra.extend(proof.get("sections",[]))
        issue = admission(state, revision, task, extra)
        if issue:
            state["question_role"] = "H04"
            state["questions"]=[issue]
            project_brief._save(root/FILE,state)
            return "needs_clarification"
        try:
            runner.check(state, revision, task)
        except PendingInput:
            state.update(phase="変更受付中", questions=[], stop="receiving_change")
            project_brief._save(root / FILE, state)
            return "receiving_change"
        except PermissionError as exc:
            state["question_role"] = "H05"
            state["questions"] = [str(exc) + "。担当と権限を確認してから再開してください。"]
            project_brief._save(root / FILE, state)
            return str(exc)
    if state.get("questions"):
        state["questions"] = []
        project_brief._save(root / FILE, state)
    return None


def authorize_retry(root,revision,prior,decision_ref,evidence,authenticate):
    """One evidence-backed exception. No approval mutation or counter reset."""
    digest=_hash(_bytes(evidence))
    with _lock(root):
        state=read(root)
        _require(state and not state.get("inflight") and not state["pending"] and evidence,
                 "unresolved instructions or missing evidence")
        history=pm._events(root)
        _require(authenticate(state["project"],revision,prior,decision_ref,digest) is True,
                 "unauthorized retry")
        row=dict(plan_hash=revision,prior=prior,decision_ref=decision_ref,evidence_digest=digest)
        events=history+[dict(operation="retry_authorized",value=row)]
        pm._replay(events)
        path=root/("retry-"+digest+".json")
        _require(path.resolve()==path,"unsafe evidence path")
        project_brief._save(path,evidence)
        pm._save_events(root,events)
        return row
