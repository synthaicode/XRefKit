"""UNIT interface 1.0. Approval, host observations and runtime inputs have separate owners."""
from __future__ import annotations

from hashlib import sha256
import json
from typing import Annotated, Literal, Protocol, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator


Name = Annotated[str, StringConstraints(min_length=1, pattern=r"\S")]
Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Role = Literal["Executor", "Checker", "Reviewer", "Independent"]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


def fingerprint(value: object) -> str:
    if isinstance(value, Record):
        value = value.model_dump(mode="json")
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return sha256(raw.encode()).hexdigest()


class Target(Record):
    project: Name
    plan: Name
    revision: Name
    unit: Name
    contract: Name
    approval: Name
    interface: Literal["1.0"]


class Artifact(Record):
    id: Name
    version: Name
    digest: Digest
    ref: Name
    format: Name


class SubmissionItem(Artifact):
    origin: Literal["generated", "reused", "derived", "restored"]
    source: Name
    provenance: Name


class Output(Record):
    format: Name
    origins: tuple[Literal["generated", "reused", "derived", "restored"], ...] = Field(min_length=1)
    axes: tuple[Name, ...] = Field(min_length=1)


class Environment(Record):
    mode: Literal["workspace", "podman"]
    image: Name
    network: Name
    permissions: Name
    isolation: Name


class Assignment(Record):
    actor: Name
    skill: Name
    version: Name
    implementation: Digest
    engine: Name
    method: Literal["deterministic", "ai"]
    environment: Environment
    read: tuple[Name, ...]
    write: tuple[Name, ...]
    instruction: Name
    required_evidence: tuple[Name, ...] = Field(min_length=1)


class Axis(Record):
    criterion: Name
    revision: Name
    timing: Name
    scope: tuple[Name, ...] = Field(min_length=1)
    checker: Assignment
    reviewer: Assignment


class Plan(Record):
    target: Target
    purpose: Name
    inputs: dict[Name, Artifact]
    outputs: dict[Name, Output] = Field(min_length=1)
    executor: Assignment
    axes: dict[Name, Axis] = Field(min_length=1)
    independent: Assignment
    policy: dict[Name, Name] = Field(min_length=1)
    supplement_limit: Literal[0, 1]
    repair_limit: Literal[0, 1]
    repair_scope: dict[Name, Name]
    prohibited: tuple[Name, ...]
    allow_partial: bool
    completion: Name
    public_results: tuple[Name, ...]

    @model_validator(mode="after")
    def validate_bindings(self) -> Self:
        if not self.public_results or len(set(self.public_results)) != len(self.public_results):
            raise ValueError("empty or ambiguous public result domain")
        if self.repair_scope.values() and set(self.repair_scope.values()) & set(self.prohibited):
            raise ValueError("conflicting correction permissions")
        if not self.inputs.keys().isdisjoint(self.outputs):
            raise ValueError("overlapping input and output IDs")
        if any(a.id != key for key, a in self.inputs.items()):
            raise ValueError("input key mismatch")
        if not self.repair_scope.keys() <= self.outputs.keys():
            raise ValueError("unknown repair target")
        if self.repair_limit and not self.repair_scope:
            raise ValueError("missing correction authority")
        actors = {self.executor.actor}
        reviewers = set()
        for key, axis in self.axes.items():
            targets = {name for name, out in self.outputs.items() if key in out.axes}
            if not targets or sorted(axis.scope) != sorted(targets):
                raise ValueError("axis scope mismatch")
            actors.add(axis.checker.actor)
            reviewers.add(axis.reviewer.actor)
            for task in (axis.checker, axis.reviewer):
                if task.write or not targets <= set(task.read):
                    raise ValueError("assessment permissions")
                if not set(task.read) <= self.inputs.keys() | self.outputs.keys():
                    raise ValueError("undeclared read")
        for output in self.outputs.values():
            if not set(output.axes) <= self.axes.keys() or len(set(output.axes)) != len(output.axes):
                raise ValueError("unknown or duplicate axis")
        if self.executor.actor in {a.checker.actor for a in self.axes.values()} or actors & reviewers:
            raise ValueError("role conflict")
        judge = self.independent
        if judge.actor in actors | reviewers or judge.read or judge.write or judge.method != "ai":
            raise ValueError("independent context violation")
        if set(self.executor.write) != set(self.outputs) or not set(self.executor.read) <= self.inputs.keys():
            raise ValueError("executor permissions")
        return self


class Start(Record):
    target: Target
    plan_digest: Digest
    launch: Name
    operation: Name
    inputs: dict[Name, Artifact]
    resource: Name
    start_proof: Name
    continuation: Name | None = None


class Control(Record):
    target: Target
    launch: Name
    operation: Name
    action: Literal["hold", "resume", "invalidate", "receive"]
    subject: Name
    authority: Name


class Authority(Protocol):
    """Trusted IF02 / IF08 / IF09 / IF10 adapters. Deny on missing authority."""

    def resolve(self, target: Target) -> Plan:
        """Return only the valid, pinned approval for this target, or raise LookupError."""
        ...
    def permits(self, request: Start | Control) -> bool:
        """Validate purpose, authority, binding, expiry and revocation, including continuity."""
        ...


class Finding(Record):
    id: Name
    artifact: Name
    action: Name
    location: Name
    detail: Name
    basis: Name
    acceptance: Name


class AssignedFinding(Finding):
    axis: Name
    role: Literal["Checker", "Reviewer"]
    task_id: Digest
    submission: Name
    criterion: Name
    version: Name


class Order(Record):
    """IF05-D/E. The controller owns the instruction and its consumed allowance."""
    id: Digest
    kind: Literal["supplement", "repair"]
    submission: Name
    targets: tuple[Name, ...] = Field(min_length=1)
    target_versions: dict[Name, Name]
    findings: tuple[AssignedFinding, ...]
    prohibited: tuple[Name, ...]
    scope: dict[Name, Name]

    @model_validator(mode="after")
    def validate_order(self) -> Self:
        if len(set(self.targets)) != len(self.targets):
            raise ValueError("repeated target")
        if self.kind == "supplement":
            if self.findings or self.target_versions or self.scope:
                raise ValueError("supplement order has repair conditions")
        else:
            ids = [item.id for item in self.findings]
            if (not ids or len(ids) != len(set(ids)) or set(self.targets) != self.scope.keys()
                    or {item.artifact for item in self.findings} != set(self.targets)
                    or self.target_versions.keys() != self.scope.keys()):
                raise ValueError("incomplete repair authority or finding set")
            for item in self.findings:
                if (item.version != self.target_versions[item.artifact]
                        or item.submission != self.submission
                        or item.action != self.scope[item.artifact] or item.action in self.prohibited):
                    raise ValueError("unbound or unauthorized instruction")
        return self


class Decision(Record):
    finding_id: Name
    policy_need: Literal["unnecessary", "necessary", "unclear"]
    reason: Name
    references: tuple[Name, ...] = Field(min_length=1)


class Evaluation(Record):
    passed: bool
    basis: Name
    counterevidence: Name
    uncovered: tuple[Name, ...]
    findings: tuple[Finding, ...]


class Submission(Record):
    outputs: dict[Name, SubmissionItem]
    changes: dict[Name, Name]
    business_result: Name


class Classification(Record):
    decisions: tuple[Decision, ...] = Field(min_length=1)


class Task(Record):
    id: Digest
    role: Role
    axis: Name | None
    assignment: Assignment
    submission: Name
    payload: dict


class Receipt(Record):
    task_id: Digest
    delivered_digest: Digest
    actual: Assignment
    context: Name
    started: AwareDatetime
    ended: AwareDatetime
    evidence: dict[Name, Name]
    result: Submission | Evaluation | Classification


class Host(Protocol):
    """A trusted host observes actual delivery, not just a role's self-report."""

    def prepare(self, task: Task) -> Assignment: ...
    def execute(self, task: Task) -> Receipt | None: ...
    def lookup(self, task_id: str) -> Receipt | None: ...
    def allowed_delta(self, task_id: str, order: dict, submitted: Submission) -> bool:
        """Check actual writes against the order, including protected originals."""
        ...
    def inspect(self, task_id: str, artifacts: dict[str, Artifact]) -> dict[str, Artifact]:
        """Read the actual immutable artifacts by ID; raise on unverifiable access."""
        ...


class Notice(Record):
    """Public IF03/06/07/09. No internal evaluation details or budgets."""
    target: Target
    launch: Name
    operation: Name
    state: Literal["waiting", "held", "candidate", "received", "invalidated"]
    reference: Name
    submission: Name | None = None
    outputs: dict[Name, Artifact] = Field(default_factory=dict)
    business_result: Name | None = None
    evidence_ref: Name | None = None
    reason: Name | None = None
    decision_by: Name | None = None
    resume_condition: Name | None = None
    unresolved: bool = False
    human_detail_ref: Name | None = None


def interface_schema() -> dict:
    """Export the closed public and role boundary records as JSON Schema 2020-12."""
    from pydantic.json_schema import models_json_schema

    records = (Plan, Start, Control, Notice, Task, Order, Receipt)
    schemas, root = models_json_schema([(r, "validation") for r in records],
                                       title="XRefKit four-role UNIT 1.0")
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        **root,
        "oneOf": [schemas[r, "validation"] for r in records],
    }
