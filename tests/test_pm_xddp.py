"""Offline XDDP contracts over a published Brownfield quality plan."""

import json
from copy import deepcopy
from unittest.mock import Mock

import pytest
from test_pm_quality_plan import case, inputs, publication, repo, startup

from integration.brownfield_project_management.quality_plan import build
from tools import pm_reason_check, pm_xddp as xd
from tools.pm_document_plan import _seal


def quality(b, extra=""):
    return build(b.root, b.domain, b.plan["revision"], b.need, b.snapshot, b.materials + extra)


@pytest.fixture
def spec(inputs):
    q = quality(inputs)
    rules = []
    for i, node in enumerate(q["plan"]["outputs"]):
        output = node["id"]
        xids = sorted(k.removeprefix("requirement.") for k in q["goals"][output]
                      if k.startswith("requirement."))
        assert len(xids) == 2
        for j, group in enumerate([[x] for x in xids] if i == 1 else [xids]):
            rules.append(dict(id=f"r{i}{j}", output=output, requirements=group,
                              source="before", target="after", relation="exact_equal",
                              goal="report" if j else "match"))
    return q, rules


def roundtrip(value):
    return json.loads(json.dumps(value))


def test_plan_binding(inputs, spec):
    q, rules = spec
    rules[-1]["keyed"] = True
    plan = xd.brownfield(q, rules)
    assert plan == roundtrip(plan) == xd.brownfield(quality(inputs), roundtrip(rules))
    assert plan["quality_digest"] == q["digest"]
    assert (plan["domain"], plan["revision"]) == (inputs.domain, inputs.plan["revision"])
    assert plan["depends"] == {n["id"]: n["depends"] for n in q["plan"]["outputs"]}
    assert sorted(plan["rules"], key=lambda r: r["id"]) == rules
    assert plan["digest"] != xd.brownfield(quality(inputs, " R3"), rules)["digest"]
    for change in (dict(goal="report"), dict(keyed=True)):
        changed = [dict(rules[0], **change), *rules[1:]]
        assert plan["digest"] != xd.brownfield(q, changed)["digest"]


def reseal(obj):
    obj.pop("digest")
    return _seal(**obj)


def test_invalid_quality(spec):
    q, rules = spec
    for defect in ("missing", "stale", "duplicate", "dangling", "cycle", "goals"):
        bad = deepcopy(q)
        nodes = bad["plan"]["outputs"]
        first = nodes[0]["id"]
        if defect == "missing":
            del bad["digest"]
        elif defect == "stale":
            bad["stages"][first]["background"] += "!"
        else:
            if defect == "duplicate":
                nodes.append(deepcopy(nodes[0]))
            elif defect == "goals":
                del bad["goals"][first]
            else:
                dep = nodes[-1]["id"] if defect == "cycle" else "absent"
                nodes[0]["depends"] = bad["stages"][first]["depends"] = [dep]
            bad["plan"] = reseal(bad["plan"])
            bad = reseal(bad)
        with pytest.raises(ValueError):
            xd.brownfield(bad, rules)


def test_rule_contract(spec):
    q, rules = spec
    first, *rest = rules
    x, y = first["requirements"]
    for invalid in ([], tuple(rules), rest, [first, *rest[1:]], [None, *rest]):
        with pytest.raises(ValueError):
            xd.brownfield(q, invalid)
    for key in first:
        with pytest.raises(ValueError):
            xd.brownfield(q, [{k: v for k, v in first.items() if k != key}, *rest])
    for change in (dict(id=" "), dict(id=rest[0]["id"]), dict(output="absent"),
                   dict(source=" "), dict(target=""), dict(goal="approve"), dict(extra=1),
                   dict(keyed=1), dict(keyed="true"), dict(relation="contains"),
                   dict(requirements=x), dict(requirements=[x]), dict(requirements=[]),
                   dict(requirements=[x, y, "requirement." + x]),
                   dict(requirements=[x, y, "C12345678903"])):
        with pytest.raises(ValueError):
            xd.brownfield(q, [dict(first, **change), *rest])
    for change in (dict(output="absent"), dict(requirements=[])):
        with pytest.raises(ValueError):
            xd.brownfield(q, [*rules, dict(first, id="extra", **change)])


@pytest.fixture
def data():
    return ({"before": {"A": "赤", "B": "青"}}, {"after": {"X": "青", "Y": "赤"}},
            [["r00", "A", "Y"], ["r00", "B", "X"]])


def run(spec, data, index=0, **changes):
    q, rules = spec
    rules = deepcopy(rules)
    rules[index].update(changes)
    plan = xd.brownfield(q, rules)
    return xd.run(plan, plan["digest"], rules[index]["output"], *data)


def held(report):
    assert report["status"] == "hold" and report["gaps"]


def rejected(fn, *args):
    try:
        report = fn(*args)
    except ValueError:
        return
    held(report)


def test_trusted_pin_and_stage(inputs, spec, data):
    q, rules = spec
    plan = xd.brownfield(q, rules)
    pin, output = plan["digest"], rules[0]["output"]
    args = (plan, pin, output, *data)
    assert xd.run_stage(q, *args) == xd.run(*args)
    stale = deepcopy(q)
    stale["stages"][output]["background"] += "!"
    other = quality(inputs, " R3")
    for bad in (stale, other):
        rejected(xd.run_stage, bad, *args)
    rejected(xd.run, plan, "0" * 64, output, *data)
    rejected(xd.run, plan, pin, "absent", *data)
    altered = deepcopy(plan)
    next(r for r in altered["rules"] if r["id"] == "r00")["goal"] = "report"
    deps = deepcopy(plan)
    deps["depends"][rules[-1]["output"]] = []
    for bad in (altered, deps, xd.brownfield(other, rules)):
        rejected(xd.run, bad, pin, output, *data)


def check_rows(report, data, rules, result, status):
    sources, targets, links = data
    rows = report["rows"]
    assert report["status"] == status
    assert bool(report["gaps"]) == (status == "hold")
    assert len(rows) == len(links) == len({r["claim_id"] for r in rows})
    assert sorted([r["rule_id"], r["input_id"], r["output_id"]] for r in rows) == sorted(links)
    by_id = {r["id"]: r for r in rules}
    for row in rows:
        rule = by_id[row["rule_id"]]
        expected = result[rule["id"]] if isinstance(result, dict) else result
        assert isinstance(row["claim_id"], str) and row["claim_id"]
        assert row["result"] is expected
        text = row["text"]
        assert ("一致" if expected else "相違") in text
        assert all(x in text for x in rule["requirements"])
        left = sources[rule["source"]][row["input_id"]]
        right = targets[rule["target"]][row["output_id"]]
        assert left in text and right in text and (left != right or text.count(left) >= 2)


def test_explicit_edges_and_literal(spec, data, monkeypatch):
    literal = pm_reason_check.literal
    spy = Mock(wraps=literal)
    for module in (pm_reason_check, xd):
        for name, value in list(vars(module).items()):
            if value is literal:
                monkeypatch.setattr(module, name, spy)
    report = run(spec, data)
    check_rows(report, data, spec[1], True, "checked")
    spy.assert_any_call("赤", "赤")
    assert report == run(spec, roundtrip(data))
    data[2][:] = [["r00", "A", "X"], ["r00", "B", "Y"]]
    check_rows(run(spec, data), data, spec[1], False, "fail")
    check_rows(run(spec, data, goal="report"), data, spec[1], False, "checked")


def test_keyed_and_many_to_many(spec):
    records = dict(A="赤", B="赤")
    fields = ({"before": records}, {"after": records.copy()})
    same = [["r00", "A", "A"], ["r00", "B", "B"]]
    cross = [["r00", "A", "B"], ["r00", "B", "A"]]
    identity = (*fields, same)
    check_rows(run(spec, identity, keyed=True), identity, spec[1], True, "checked")
    held(run(spec, (*fields, cross), keyed=True))
    full = (*fields, same + cross)
    check_rows(run(spec, full), full, spec[1], True, "checked")


def test_runtime_expansion_and_defects(spec, data):
    src, dst, links = data
    records = {"input_101": "赤", "input_202": "青"}
    missing = run(spec, ({"before": records}, dst, []))
    held(missing)
    assert not missing["rows"]
    for key in records:
        assert key in json.dumps(missing["gaps"])
    for bad in (({}, dst), (src, {}), ({"before": {}}, dst), (src, {"after": {}}),
                ({"before": dict(src["before"], C="緑")}, dst),
                (src, {"after": dict(dst["after"], Z="緑")})):
        held(run(spec, (*bad, links)))
    for extra in (links[0], ["unknown", "A", "Y"], ["r10", "A", "Y"],
                  ["r00", "C", "Y"], ["r00", "A", "Z"]):
        held(run(spec, (src, dst, links + [extra])))


def test_distinct_rule_fields(spec):
    _, rules = spec
    rules[2].update(source="old_size", target="new_size")
    src = {"before": {"A": "赤"}, "old_size": {"A": "小"}}
    dst = {"after": {"Y": "赤"}, "new_size": {"Y": "大"}}
    data = (src, dst, [["r10", "A", "Y"], ["r11", "A", "Y"]])
    check_rows(run(spec, data, 1), data, rules, {"r10": True, "r11": False}, "checked")
    del dst["new_size"]
    held(run(spec, data, 1))


def test_shared_fields_per_rule_and_precedence(spec, data):
    def claims(report):
        return {(r["rule_id"], r["input_id"], r["output_id"]): r["claim_id"]
                for r in report["rows"]}

    src, dst, links = data
    first, second = [[[rid, a, b] for _, a, b in links] for rid in ("r10", "r11")]
    for partial in ([], [["r11", "A", "Y"], ["r11", "A", "X"]],
                    [["r11", "A", "Y"], ["r11", "B", "Y"]]):
        held(run(spec, (src, dst, first + partial), 1))
    both = (src, dst, first + second)
    report = run(spec, both, 1)
    check_rows(report, both, spec[1], True, "checked")
    assert report == run(spec, both, 1)
    assert claims(report) == claims(run(spec, (src, dst, both[2][::-1]), 1))
    mixed = run(spec, (src, dst, first + [["r11", "A", "X"], ["r11", "B", "Y"]]), 1)
    assert mixed["status"] == "checked" and not mixed["gaps"]
    assert len(mixed["rows"]) == 4
    for row in mixed["rows"]:
        assert row["result"] is (row["rule_id"] == "r10")
    dst["after"].update(X="赤", Y="青")
    check_rows(run(spec, both, 1), both, spec[1], False, "fail")
    dst["after"]["Z"] = "緑"
    check_rows(run(spec, both, 1), both, spec[1], False, "hold")


def test_value_contract(spec):
    def compare(left, right, relation):
        return run(spec, ({"before": {"A": left}}, {"after": {"X": right}},
                          [["r00", "A", "X"]]), relation=relation)

    for left, right, expected in (("赤", "赤 ", False), ("é", "e\u0301", False),
                                  (["赤", "青"], ["青", "赤"], True),
                                  (["赤"], ["青"], False), (["赤 "], ["赤"], False)):
        relation = "exact_equal" if isinstance(left, str) else "set_equal"
        report = compare(left, right, relation)
        assert report["status"] == ("checked" if expected else "fail")
        row, = report["rows"]
        assert row["result"] is expected
    for relation, valid, invalid in (
        ("exact_equal", "赤", ["", 1, None, ["赤"]]),
        ("set_equal", ["赤"], ["赤", [], [""], [1], ["赤", "赤"]]),
    ):
        for bad in invalid:
            held(compare(bad, valid, relation))
            held(compare(valid, bad, relation))


def test_render(spec, data):
    report = run(spec, data)
    rows = report["rows"][::-1]
    a, b = ["{{" + row["claim_id"] + "}}" for row in rows]
    template = "記録\n" + a + "\n" + b
    assert xd.render(report, template) == "記録\n" + "\n".join(r["text"] for r in rows)
    for invalid in (a, template + b, template + "{{unknown}}",
                    *(template + word for word in ("一致する", "異なる", "相違"))):
        with pytest.raises(ValueError):
            xd.render(report, invalid)
    data[1]["after"]["Z"] = "緑"
    with pytest.raises(ValueError):
        xd.render(run(spec, data), template)


def test_current_evidence(spec, data):
    src, dst, _ = data
    src["before"]["B"] = dst["after"]["X"] = "赤"
    report = roundtrip(run(spec, data))
    assert xd.verify_current(report, *roundtrip(data)) is True
    for index, key, field in ((0, "before", "source_hash"), (1, "after", "target_hash")):
        changed = deepcopy(data)
        changed[index][key][next(iter(changed[index][key]))] = "緑"
        assert report[field] and report[field] != run(spec, changed)[field]
        assert xd.verify_current(report, *changed) is False
    swapped = [["r00", "A", "X"], ["r00", "B", "Y"]]
    assert xd.verify_current(report, src, dst, swapped) is False
    assert report["method_version"]
    for key, value in (("text", "変更"), ("result", False), ("claim_id", "other"),
                       ("status", "fail"), ("gaps", ["gap"]), ("source_hash", "bad"),
                       ("target_hash", "bad"), ("method_version", "other")):
        bad = deepcopy(report)
        owner = bad["rows"][0] if key in ("text", "result", "claim_id") else bad
        owner[key] = value
        assert xd.verify_current(bad, *data) is False
