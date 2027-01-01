"""Shared fixtures and simulated role, approval and resource observations."""
from datetime import datetime, timezone
import json

from xrefkit.four_role_unit import (
    Artifact,
    Assignment,
    Axis,
    Classification,
    Control,
    Decision,
    Environment,
    Evaluation,
    Finding,
    Plan,
    Receipt,
    Start,
    Submission,
    SubmissionItem,
    Target,
    Unit,
    fingerprint,
)


def assignment(actor, read=(), write=(), ai=False):
    env = Environment(mode="workspace", image="fixture@1", network="none",
                      permissions="least", isolation="fresh")
    return Assignment(actor=actor, skill="skill." + actor, version="1", implementation=fingerprint(actor),
                      engine="stub-ai@1" if ai else "inventory@1", method="ai" if ai else "deterministic",
                      read=read, write=write, instruction="only " + actor,
                      required_evidence=("trace",), environment=env)


def approved():
    target = Target(project="lab", plan="P", revision="1", unit="capture",
                    contract="0.2+0.3-boundary", approval="review-1", interface="1.0")
    axes = {
        key: Axis(criterion=body, revision="axis-" + key, timing="after submission",
                  scope=(name,), checker=assignment("check-" + key, (name,)),
                  reviewer=assignment("review-" + key, (name,), ai=True))
        for key, body, name in [("A", "Executed every target", "log"),
                                ("B", "List matches the approved format", "list")]
    }
    source = Artifact(id="spec", version="1", ref="in:spec", format="text", digest=fingerprint("inputs"))
    return Plan.model_validate_json(json.dumps(dict(
        target=target.model_dump(), purpose="Capture original results",
        inputs={"spec": source.model_dump()},
        outputs={name: dict(format="text", origins=["generated"], axes=[axis])
                 for name, axis in (("log", "A"), ("list", "B"))},
        executor=assignment("author", ("spec",), ("log", "list")).model_dump(),
        axes={key: axis.model_dump() for key, axis in axes.items()},
        independent=assignment("independent", ai=True).model_dump(),
        policy={"F1": "Record every result", "X1": "Only correct the list"},
        supplement_limit=1, repair_limit=1, repair_scope={"list": "transcription only"},
        prohibited=["alter originals", "change expected values"],
        allow_partial=False, completion="all mandatory tasks", public_results=["all mismatched"],
    )))


def finding(name="f1", target="list"):
    return Finding(id=name, artifact=target, action="transcription only",
                   location="row 1", detail="missing field",
                   basis="rule 2", acceptance="restore column")


class Registry:
    def __init__(self):
        self.plan = approved()
        self.allowed = True

    def resolve(self, target):
        return self.plan

    def permits(self, req):
        if isinstance(req, Start):
            return self.allowed and req.start_proof == "start:valid"
        return req.authority == "authorized:" + req.action + ":" + req.subject


class Lab:
    def __init__(self, path):
        self.registry = Registry()
        self.path = path
        self.unit = Unit(path, self.registry, self)
        self.calls = []
        self.observed = {}
        self.absent = {}
        self.problems = {}
        self.failures = set()
        self.on_reply = lambda task, receipt: receipt
        self.need = {}
        self.values = {}
        self.context = None
        self.preflight = lambda task: task.assignment

    @property
    def start(self):
        p = self.registry.plan
        return Start(target=p.target, plan_digest=fingerprint(p), launch="run", operation="first",
                     inputs=p.inputs, resource="fixture", start_proof="start:valid")

    def command(self, action, reply, op="op"):
        return Control(target=reply.target, launch=reply.launch, operation=op,
                       subject=reply.reference, action=action,
                       authority="authorized:" + action + ":" + reply.reference)

    def run(self):
        return self.unit.start(self.start)

    def restart(self):
        self.unit = Unit(self.path, self.registry, self)
        return self.run()

    def history(self):
        return self.unit.history(self.start.target)

    def count(self, role):
        return sum(t.role == role for t in self.calls)

    def prepare(self, task):
        return self.preflight(task)

    def lookup(self, task_id):
        return self.observed.get(task_id)

    def inspect(self, task_id, artifacts):
        return artifacts

    def allowed_delta(self, task_id, order, submitted):
        return True

    def execute(self, task):
        self.calls.append(task)
        version = task.submission
        if task.role == "Executor":
            order = task.payload["order"]
            outputs = {}
            for name in task.payload["outputs"]:
                if name in self.absent.get(version, []):
                    continue
                value = self.values.get((name, version), "initial")
                outputs[name] = SubmissionItem(
                    id=name, version=version, digest=fingerprint([name, value]),
                    format="text", ref=name + ":" + version,
                    source="spec", provenance=task.id, origin="generated")
            edits = {f["id"]: "restored field" for f in order["findings"]} if order else {}
            result = Submission(outputs=outputs, changes=edits, business_result="all mismatched")
        elif task.role == "Independent":
            result = Classification(decisions=tuple(Decision(
                finding_id=k, policy_need=self.need.get(k, "unnecessary"),
                reason="matches policy", references=("F1", "X1")) for k in task.payload["findings"]))
        else:
            point = (version, task.role, task.axis)
            issues = self.problems.get(point, ())
            result = Evaluation(passed=not issues and point not in self.failures,
                                basis="observed", counterevidence="none", uncovered=(), findings=issues)
        receipt = Receipt(task_id=task.id, delivered_digest=fingerprint(task), actual=task.assignment,
                          context=self.context or task.id, started=datetime.now(timezone.utc),
                          ended=datetime.now(timezone.utc),
                          evidence={"trace": "event:" + task.id}, result=result)
        observed = self.on_reply(task, receipt)
        self.observed[task.id] = observed
        return observed


def issue(lab, version="1", ids=("f1",), role="Reviewer", axis="B"):
    lab.problems[version, role, axis] = tuple(finding(k, "list" if axis == "B" else "log") for k in ids)


def intervene(lab, role, axis, transform):
    lab.on_reply = lambda t, r: transform(t, r) if (t.role, t.axis) == (role, axis) else r
