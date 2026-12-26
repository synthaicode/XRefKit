"""Offline contracts for learning and proposing work from repository documents."""

import json
from hashlib import sha256
from pathlib import Path

import pytest
from xrefkit_skills_project_management import process, schedule

from tools.pm_document_plan import import_plan, learn, plan, ready


ROOT = Path(__file__).resolve().parents[1]
GUIDE = "docs/guides/091_brownfield_workflow_usage_for_humans.md"
TABLE = "docs/designs/pm-runtime-v9.10/04-plan.md"
FLOW = "docs/designs/pm-runtime-v9.10/README.md"
DESIGN = "設計差分を作成"
REGISTER = "P6a 能力登録"
DAY = "2026-12-03"


def read(path):
    return (ROOT / path).read_text(encoding="utf-8")


def digest(value):
    body = {k: v for k, v in value.items() if k != "digest"}
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return sha256(raw.encode()).hexdigest()


def index(nodes):
    result = {node["id"]: node for node in nodes}
    assert len(result) == len(nodes)
    return result


def request(source=GUIDE, text=DESIGN):
    return dict(project="migration", version="v7", source=source, text=text)


@pytest.fixture
def profile():
    return learn({path: read(path) for path in (GUIDE, TABLE, FLOW)})


def receipt(profile, key):
    return dict(id=key, project="migration", version="v7", profile=profile["digest"],
                approval=f"decisions/{key}", evidence=f"checks/{key}")


def test_document_index():
    files = {path: read(path) for path in (GUIDE, TABLE)}
    result = learn(files)
    assert result == learn(dict(reversed(files.items())))
    assert result == json.loads(json.dumps(result))
    assert result["digest"] == digest(result)
    for path, content in files.items():
        assert result["files"][path]["sha256"] == sha256(content.encode()).hexdigest()
    sections = result["files"][GUIDE]["sections"]
    phases, = [s for s in sections if s["heading"] == "フェーズ別の使い方"]
    assert phases["level"] == 2 and phases["lines"] == [50, 60]
    assert phases["table_rows"] == 6 and phases["numbered_steps"] == 0
    assert any(s["heading"] == "作業" and s["level"] == 3 and
               s["numbered_steps"] == 5 and s["table_rows"] == 0 for s in sections)
    assert result["patterns"]["目的"] == 1
    assert learn({**files, "notes.md": "## 目的\n"})["patterns"]["目的"] == 2


def test_navigation_and_fenced_examples(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    guide = read(GUIDE).rstrip() + "\n\n[notes](../notes.md)\n"
    table = "\n".join(read(TABLE).splitlines()[8:15])
    notes = f"""# Notes
[back](guides/{Path(GUIDE).name})

```markdown
## Hidden
{table}
```
```sh
echo unexpected > marker
```
```mermaid
sequenceDiagram
    A->>B: hello
```
"""
    path = "docs/notes.md"
    result = learn({GUIDE: guide, path: notes})
    links = {(link["source"], link["target"], link["line"]) for link in result["links"]}
    assert {(GUIDE, path, len(guide.splitlines())), (path, GUIDE, 2)} <= links
    assert result["workflows"][GUIDE] == learn({GUIDE: read(GUIDE)})["workflows"][GUIDE]
    assert not result["workflows"].get(path)
    section, = result["files"][path]["sections"]
    assert section["heading"] == "Notes" and section["table_rows"] == 0
    assert not (tmp_path / "marker").exists()


def test_relocated_phase_chain():
    path = "archive/steps.md"
    body = read(GUIDE).replace("planning → design", "design → planning").replace(
        "設計差分", "変更仕様書")
    result = learn({path: body})
    nodes = index(result["workflows"][path])
    previous = []
    for key in "requirements design planning manufacturing testing closure".split():
        node = nodes[key]
        assert node["depends"] == previous
        previous = [key]
        line, = [i for i, row in enumerate(body.splitlines(), 1) if row.startswith(f"| `{key}`")]
        assert node["line"] == line
        cells = [cell.strip() for cell in body.splitlines()[line - 1].split("|")]
        assert node["work"] == cells[3]
        assert node["outputs"] == cells[4].split("、")
        assert node["completion"] == cells[5]
    assert set(index(plan(result, request(path, "変更仕様書を作成"), [])["outputs"])) == {
        "requirements", "design"}


def test_numbered_order_survives_row_shuffle():
    lines = read(TABLE).splitlines()
    lines[10:15] = reversed(lines[10:15])
    nodes = index(learn({TABLE: "\n".join(lines)})["workflows"][TABLE])
    assert set(nodes) == set("12345")
    for i in range(1, 6):
        node = nodes[str(i)]
        assert node["depends"] == ([str(i - 1)] if i > 1 else [])
        assert node["line"] == 16 - i
        _, key, owner, work, evidence, _ = lines[15 - i].split("|")
        assert key == node["id"] and owner == node["owner"]
        assert node["work"] == work
        assert node["outputs"] == [evidence] and node["completion"] == evidence
        # The evidence may be a column reference, the rank, or a quoted row.
        extra = {k: v for k, v in node.items() if k not in {
            "id", "line", "depends", "owner", "work", "outputs", "completion"}}
        evidence_text = json.dumps(extra, ensure_ascii=False)
        assert "順" in evidence_text or key in evidence_text or "order" in evidence_text


@pytest.mark.parametrize("path,old,new", [
    (TABLE, "|3|環境", "|6|環境"),
    (TABLE, "|3|環境", "|2|環境"),
    (GUIDE, "planning → design", "planning → missing"),
    (GUIDE, "planning → design", "planning → planning → design"),
    (GUIDE, "| `design` |", "| `planning` |"),
    (GUIDE, "、設計差分、", "、 、"),
    (TABLE, "|環境・停止担当、P3c|", "| |"),
    (FLOW, "  P4 --> R", "  P4 -->"),
    (FLOW, "  P4 --> R", "  P4 -.-> R"),
    (FLOW, "  P4 --> R", "  P4 --> R --> P0"),
])
def test_invalid_authority(path, old, new):
    body = read(path)
    assert old in body
    with pytest.raises(ValueError):
        learn({path: body.replace(old, new, 1)})


def test_conflicting_authorities():
    with pytest.raises(ValueError):
        learn({"combined.md": read(GUIDE) + "\n\n" + read(TABLE)})


@pytest.mark.parametrize("source,text,expected", [
    (GUIDE, DESIGN, {"requirements", "planning", "design"}),
    (TABLE, "試行台帳", set("123")),
    (TABLE, "3", set("123")),
])
def test_target_prefix(profile, source, text, expected):
    for selector in (source, "*"):
        req = request(selector, text)
        result = plan(profile, req, [])
        assert result == plan(profile, req, [])
        assert result["request"] == req and result["digest"] == digest(result)
        assert set(index(result["outputs"])) == expected
        for node in result["outputs"]:
            assert node["action"] == "create" and node["reason"]
            assert node["source"] == source
            assert node["sha256"] == sha256(read(source).encode()).hexdigest()


@pytest.mark.parametrize("req", [
    request(TABLE, "P3c"), request(GUIDE, "月面基地の建設"), request("*", "残余リスク"),
    request() | {"goal": "design"}, request() | {"version": " "},
    request() | {"project": 1}, request("missing.md"),
])
def test_invalid_request(profile, req):
    with pytest.raises(ValueError):
        plan(profile, req, [])


def test_ambiguous_source():
    profile = learn({GUIDE: read(GUIDE), "copy.md": read(GUIDE)})
    with pytest.raises(ValueError):
        plan(profile, request("*"), [])


@pytest.mark.parametrize("change", [
    {"version": "v6"}, {"profile": "0" * 64}, {"approval": None}, {"evidence": None},
])
def test_revision_propagates(profile, change):
    receipts = [receipt(profile, key) for key in "123"]
    receipts[1].update(change)
    result = plan(profile, request(TABLE, "3"), receipts)
    nodes = index(result["outputs"])
    assert {k: v["action"] for k, v in nodes.items()} == {
        "1": "reuse", "2": "revise", "3": "revise"}
    serialized = json.dumps(result)
    for field in ("approval", "evidence", "profile"):
        assert receipts[0][field] in serialized
    assert result["start"] == ready(result, []) == ["2"]
    assert ready(result, ["2"]) == ["3"]
    assert ready(result, ["2", "3"]) == []
    with pytest.raises(ValueError):
        ready(result, ["3"])


@pytest.mark.parametrize("change", [
    {"project": "foreign"}, {"id": "missing"}, {"extra": "unexpected"},
    {"approval": True}, {"evidence": []},
])
def test_invalid_receipt(profile, change):
    with pytest.raises(ValueError):
        plan(profile, request(), [receipt(profile, "requirements") | change])


def test_duplicate_receipt(profile):
    with pytest.raises(ValueError):
        plan(profile, request(), [receipt(profile, "requirements")] * 2)


def test_changed_mermaid_edge_and_label():
    body = read(FLOW).replace("P5 --> R", "P2 --> R").replace(REGISTER, "登録候補の確認")
    profile = learn({"moved.md": body})
    tasks = index(plan(profile, request("*", "登録候補の確認"), [])["outputs"])
    assert set(tasks["R"]["depends"]) == {"P1", "P2", "P4"}
    assert "P2" in tasks and "P5" not in tasks


def test_mermaid_joins(profile):
    nodes = index(profile["workflows"][FLOW])
    assert set(nodes["J"]["depends"]) == {"K", "I"}
    assert set(nodes["P7"]["depends"]) == {"J", "P2"}
    assert nodes["H"]["depends"] == ["P7"]
    assert nodes["M"]["depends"] == ["H"]
    assert nodes["R"]["line"] == 16
    assert nodes["R"]["outputs"] == [REGISTER]
    assert nodes["R"]["work"] == REGISTER
    assert REGISTER in nodes["R"]["completion"]
    assert nodes["R"]["completion"] != REGISTER
    result = plan(profile, request("*", REGISTER), [])
    tasks = index(result["outputs"])
    assert {key: sorted(row["depends"]) for key, row in tasks.items()} == {
        "P0": [], "A": ["P0"], "P1": ["P0"], "B": ["A"], "C": ["B"],
        "P4": ["C"], "P5": ["C"], "R": ["P1", "P4", "P5"]}
    assert result["start"] == ready(result, []) == ["P0"]
    assert ready(result, ["P0"]) == ["A", "P1"]

    partial = plan(profile, request(FLOW, REGISTER), [receipt(profile, "P0")])
    assert partial["start"] == ready(partial, []) == ["A", "P1"]
    done = []
    for task, expected in [
        ("A", ["B", "P1"]), ("B", ["C", "P1"]), ("C", ["P1", "P4", "P5"]),
        ("P4", ["P1", "P5"]), ("P5", ["P1"]), ("P1", ["R"]), ("R", []),
    ]:
        done.append(task)
        assert ready(partial, done) == expected
    for invalid in (["unknown"], ["B"], ["A", "B", "C", "P4", "P5", "R"]):
        with pytest.raises(ValueError):
            ready(partial, invalid)


def test_rehashed_profile(profile):
    index(profile["workflows"][GUIDE])["design"]["depends"] = []
    profile["digest"] = digest(profile)
    with pytest.raises(ValueError):
        plan(profile, request(), [])


@pytest.fixture
def metadata():
    return dict(created_at=f"{DAY}T10:00:00+09:00", reason="initial", judgment="reviewed",
                requirement_xids=[], evidence_refs=[], decision_refs=[],
                approval=dict(status="approved", actor="owner", record_ref="synthetic/detail"))


@pytest.mark.parametrize("fault", ["old_pin", "new_pin", "missing_approval"])
def test_validate_before_writes(tmp_path, profile, metadata, fault):
    result = plan(profile, request(), [])
    pin = result["digest"]
    if fault == "missing_approval":
        del metadata["approval"]
    else:
        index(result["outputs"])["design"]["work"] = "forged"
        result["digest"] = digest(result)
        if fault == "new_pin":
            pin = result["digest"]
    with pytest.raises(ValueError):
        import_plan(tmp_path, result, pin, metadata)
    assert not list(tmp_path.iterdir())


def test_fully_reused(tmp_path, profile, metadata):
    receipts = [receipt(profile, key) for key in ("requirements", "planning", "design")]
    result = plan(profile, request(), receipts)
    assert all(row["action"] == "reuse" for row in result["outputs"])
    assert result["start"] == ready(result, []) == []
    assert import_plan(tmp_path, result, result["digest"], metadata) is None
    assert not list(tmp_path.iterdir())


def proposal(root, result, metadata):
    imported = import_plan(root, result, result["digest"], metadata)
    event, = process._events(root)
    assert event["operation"] == "propose"
    master = event["value"]
    detail, = master["detail_plans"]
    saved = process._read(root / detail["source"])
    assert saved["record"]["approval"] == metadata["approval"]
    return imported["plan_hash"], master, saved["plan"]


def test_native_dispatch(tmp_path, profile, metadata):
    result = plan(profile, request(FLOW, REGISTER), [receipt(profile, "P0")])
    pin, master, detail = proposal(tmp_path, result, metadata)
    assert FLOW in json.dumps([master, detail])
    tasks = index(detail["tasks"])
    expected = set(index(result["outputs"])) - {"P0"}
    assert tasks.keys() == expected
    assert sorted(edge["task"] for edge in tasks["R"]["depends_on"]) == ["P1", "P4", "P5"]
    calls = []

    def runner(job):
        calls.append(job["task"])
        return dict(dispatch_id=job["dispatch_id"], status="done",
                    evidence_refs=[f"synthetic/{job['task']}"], finished_on=DAY)

    with pytest.raises(schedule.ScheduleError):
        process.advance(tmp_path, DAY, runner)
    assert not calls
    process.record(tmp_path, "approve", dict(
        plan_hash=pin, previous=None, reason="synthetic review",
        decisions=[dict(id="owner", record_ref="synthetic/process")]))
    process.advance(tmp_path, DAY, runner)
    assert calls == [step["task"] for step in master["execution_order"]]
    assert sorted(calls) == sorted(expected)
    assert calls[-1] == "R"


def test_human_judgment_is_only_proposed(tmp_path, profile, metadata):
    req = request(FLOW, "人が限定運用の可否を判断")
    receipts = [receipt(profile, key) for key in index(plan(profile, req, [])["outputs"])
                if key != "H"]
    result = plan(profile, req, receipts)
    assert index(result["outputs"])["H"]["action"] == "create"
    pin, master, _ = proposal(tmp_path, result, metadata)
    assert [step["task"] for step in master["execution_order"]] == ["H"]
    process.record(tmp_path, "approve", dict(
        plan_hash=pin, previous=None, reason="synthetic review",
        decisions=[dict(id="owner", record_ref="synthetic/process")]))

    def runner(job):
        pytest.fail(f"Master approval dispatched human judgment {job['task']}")

    process.advance(tmp_path, DAY, runner)
    judgment, = process.status(tmp_path, DAY)["tasks"]
    assert judgment["task"] == "H" and judgment["status"] != "done"


def test_native_dispatch_ordered_table(tmp_path, profile, metadata):
    result = plan(profile, request(TABLE, "試行台帳"), [receipt(profile, "1")])
    assert [row["id"] for row in profile["workflows"][TABLE][:3]] == ["1", "2", "3"]
    assert result["start"] == ["2"]
    pin, master, detail = proposal(tmp_path, result, metadata)
    assert [row["id"] for row in result["outputs"]] == ["1", "2", "3"]
    assert [row["depends"] for row in result["outputs"]] == [[], ["1"], ["2"]]

    reused, = master["reuse"]
    assert reused["id"] == "step_1" and reused["action"] == "reuse"
    assert reused["version_ref"] == "step_1@v7"
    assert reused["evidence_ref"] == "checks/1"

    tasks = index(detail["tasks"])
    group, = master["work_groups"]
    work = index(group["tasks"])
    expected = ["step_2", "step_3"]
    assert tasks.keys() == work.keys() == set(expected)
    assert tasks["step_2"]["depends_on"] == []
    assert "decisions/1" in tasks["step_2"]["decision_refs"]
    assert tasks["step_3"]["depends_on"] == [dict(task="step_2", type="FS", lag=0)]
    assert work["step_2"]["inputs"] == ["step_1@v7"]
    assert work["step_3"]["inputs"] == ["step_2"]
    assert [step["task"] for step in master["execution_order"]] == expected

    assert master["requirements"][0]["source_ref"] == f"{TABLE}#L13"
    checksum = profile["files"][TABLE]["sha256"]
    for key, line in (("step_2", 12), ("step_3", 13)):
        assert f"{TABLE}#L{line}@sha256:{checksum}" in tasks[key]["evidence_refs"]

    calls = []

    def runner(job):
        calls.append(job["task"])
        return dict(dispatch_id=job["dispatch_id"], status="done",
                    evidence_refs=[f"synthetic/{job['task']}"], finished_on=DAY)

    with pytest.raises(schedule.ScheduleError):
        process.advance(tmp_path, DAY, runner)
    assert not calls
    process.record(tmp_path, "approve", dict(
        plan_hash=pin, previous=None, reason="synthetic review",
        decisions=[dict(id="owner", record_ref="synthetic/process")]))
    process.advance(tmp_path, DAY, runner)
    assert calls == expected
