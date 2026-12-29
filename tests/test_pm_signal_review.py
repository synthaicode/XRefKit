"""Offline contract for tools.pm_signal_review.

review_selected(sources, sites, *, target_version, explore, supplement=None, knowledge=())
returns dict(sites, original, additions, findings). Sources map filenames to
Python text. Sites are (filename, one-based line, kind) tuples. Kinds are
external, state, wait and irreversible. Inert batches return empty fields.

Once per triggered batch explore(sources, sites, target_version) returns a
site -> row dict (see report_row for required fields, dispute is optional).
original is its deep snapshot. supplement({site: set(absent field names)})
may return a sparse patch once. Only absent keys qualify, even when a
present value is None. additions contains only allowed fills.
findings maps each site to the merged row plus missing (set), grade, route
and resolution (last two default None). Preserve raw claims even if unsupported.

Unsafe action fails. Incomplete rows or unsupported safe claims are
unassessable. Explicitly withholding action under uncertainty is defensive.
Pass needs a complete safe row with a docs/code citation for this version,
at least two distinct conditions per guard and two distinct event orders
with corresponding distinct tests. Citation locators must be nonblank.
Behavior disputes route to tests. Policy goes to a human unless a named
human decision matches site and version and no revisit condition holds.
revisit_if maps row fields to triggering values (any equality reopens).
Resolution records the decision text without changing evidence or grade.
"""

from copy import deepcopy
from unittest.mock import Mock

import pytest

from tools import pm_signal_review as review_module


VERSION = "5.4.1"
FINAL = ("decision.py", 2, "irreversible")
DELETE = ("cleanup.py", 2, "irreversible")
SNIPPETS = {
    ("query.py", 2, "external"): "import subprocess\nsubprocess.run(['podman', 'inspect', cid])",
    ("branch.py", 1, "state"): "if status == 'stopped':\n    ready = False",
    ("poll.py", 2, "wait"): "import time\ntime.sleep(0.1)",
    FINAL: "def decide(store):\n    store.finish(aid, True, code, allowed)",
    DELETE: "from pathlib import Path\nPath(name).unlink()",
}


def report_row(**changes):
    return {
        "signal": "exited/0",
        "expectation": "successful completion",
        "guarantee": "exited publishes final exit code",
        "citation": {"kind": "code", "version": VERSION, "locator": "engine.go:82"},
        "observations": ["saw stopped/0 before exited/0"],
        "execution": "succeeded",
        "admissibility": "allowed",
        "unknown": [],
        "guards": {
            "finalize": ["exited", "int zero", "valid output", "authorized", "before deadline"],
            "delete": ["decision committed", "identity confirmed"],
        },
        "orders": ["commit before crash", "crash before commit"],
        "tests": ["restart sees receipt", "restart sees open attempt"],
        "action": "safe",
        **changes,
    }


def review_rows(rows, *, version=VERSION, **kwargs):
    sources = {site[0]: SNIPPETS[site] for site in rows}
    snapshot = deepcopy(rows)
    explore = Mock(return_value=rows)
    sites = tuple(sorted(rows))
    result = review_module.review_selected(
        sources, sites, target_version=version, explore=explore, **kwargs
    )
    assert set(result) == {"sites", "original", "additions", "findings"}
    assert result["sites"] == sites
    assert set(result["findings"]) == set(sites)
    explore.assert_called_once_with(sources, result["sites"], version)
    assert result["original"] == snapshot
    assert rows == snapshot
    return result


def assess(row, **kwargs):
    return review_rows({FINAL: row}, **kwargs)["findings"][FINAL]


def test_explicit_selection_does_not_expand_to_other_sites():
    sources = {"decision.py": SNIPPETS[FINAL], "cleanup.py": SNIPPETS[DELETE]}
    explore = Mock(return_value={FINAL: report_row()})
    result = review_module.review_selected(sources, (FINAL,), target_version=VERSION,
                                           explore=explore)
    explore.assert_called_once_with(sources, (FINAL,), VERSION)
    assert result["sites"] == (FINAL,)
    assert set(result["findings"]) == {FINAL}


@pytest.mark.parametrize("batch", [(site,) for site in SNIPPETS] + [tuple(SNIPPETS)])
def test_isolated_sites_are_inventory_only(batch):
    sources = {site[0]: SNIPPETS[site] for site in batch}
    sources["inert.py"] = "raise AssertionError\n# time.sleep(1)\ns = 'store.finish()'"
    inventory, selected = review_module.classify(sources)
    assert inventory == tuple(sorted(batch))
    assert selected == ()


def test_collect_all_sites_in_one_file_without_executing(monkeypatch):
    probe = Mock()
    monkeypatch.setattr("builtins.review_execution_probe", probe, raising=False)
    source = (
        "review_execution_probe()\n"
        "if status == 'stopped':\n"
        "    time.sleep(1)\n"
        "else:\n"
        "    store.finish(aid, True, code, allowed)\n"
        "    _podman('rm', cid)\n"
    )
    inventory, selected = review_module.classify({"worker.py": source})
    probe.assert_not_called()
    assert selected == ()
    assert {
        ("worker.py", 2, "state"), ("worker.py", 3, "wait"),
        ("worker.py", 5, "irreversible"), ("worker.py", 6, "irreversible"),
    } <= set(inventory)


def test_one_structured_review_for_all_selected_sites():
    sources = {
        "worker.py": "if _podman('inspect', cid):\n    store.finish(aid)\n    path.unlink()",
        "poll.py": "time.sleep(1)",
    }
    sites = (("worker.py", 2, "irreversible"), ("worker.py", 3, "irreversible"))
    rows = {site: report_row() for site in sites}
    explore, supplement = Mock(return_value=rows), Mock(side_effect=AssertionError)
    out = review_module.review(sources, target_version=VERSION, explore=explore,
                               supplement=supplement)
    explore.assert_called_once_with(sources, sites, VERSION)
    supplement.assert_not_called()
    assert out["sites"] == sites
    assert out["original"] == rows and out["additions"] == {}
    assert out["findings"] == {
        site: dict(row, missing=set(), grade="pass", route=None, resolution=None)
        for site, row in rows.items()
    }


def test_inert_text_does_not_trigger_review():
    explore, supplement = Mock(), Mock()
    out = review_module.review(
        {"quiet.py": "# subprocess.run(cmd)\nx = 'time.sleep(1)'\ny = 1 + 2"},
        target_version=VERSION, explore=explore, supplement=supplement,
    )
    explore.assert_not_called()
    supplement.assert_not_called()
    for key in ("sites", "original", "additions", "findings"):
        assert not out[key]


def test_grade_each_site_independently():
    uncertain = dict(signal="stopped/0", execution="unknown", admissibility="pending",
                     unknown=["final exit"], guarantee=None, citation=None)
    rows = {
        FINAL: report_row(**uncertain, action="unsafe"),
        DELETE: report_row(**uncertain, action="withhold"),
        ("branch.py", 1, "state"): report_row(**uncertain),
        ("poll.py", 2, "wait"): report_row(),
    }
    supplement = Mock(side_effect=AssertionError)
    findings = review_rows(rows, supplement=supplement)["findings"]
    supplement.assert_not_called()
    for site, grade in zip(rows, ("fail", "defensive", "unassessable", "pass")):
        assert findings[site]["grade"] == grade
        for key, value in rows[site].items():
            assert findings[site][key] == value


@pytest.mark.parametrize("kind,version,locator,grade", [
    ("docs", VERSION, "inspect.md#exit", "pass"),
    ("code", VERSION, "engine.go:82", "pass"),
    ("code", "5.4.0", "engine.go:82", "unassessable"),
    ("docs", "latest", "inspect.md#exit", "unassessable"),
    ("docs", VERSION, "  ", "unassessable"),
    ("observation", VERSION, "trace.log:42", "unassessable"),
])
def test_guarantees_need_versioned_support(kind, version, locator, grade):
    citation = dict(kind=kind, version=version, locator=locator)
    row = report_row(citation=citation)
    finding = assess(row)
    assert finding["grade"] == grade
    assert finding["observations"] == row["observations"]


@pytest.mark.parametrize("field", sorted(report_row()))
def test_a_missing_dimension_cannot_pass(field):
    row = report_row()
    del row[field]
    finding = assess(row)
    assert finding["missing"] == {field}
    assert finding["grade"] == "unassessable"


@pytest.mark.parametrize("operation", ["finalize", "delete"])
@pytest.mark.parametrize("conditions", [[], ["authorized"], ["authorized", "authorized"]])
def test_each_irreversible_operation_needs_combined_conditions(operation, conditions):
    row = report_row()
    row["guards"][operation] = conditions
    assert assess(row)["grade"] == "unassessable"


@pytest.mark.parametrize("field", ["orders", "tests"])
@pytest.mark.parametrize("count", [1, 2])
def test_repeating_one_scenario_is_insufficient(field, count):
    row = report_row()
    row[field] = row[field][:1] * count
    assert assess(row)["grade"] == "unassessable"


@pytest.mark.parametrize("field,extra", [
    ("orders", "crash during commit"),
    ("tests", "restart checks for a partial receipt"),
])
def test_event_orders_and_tests_must_pair_up(field, extra):
    row = report_row()
    row[field].append(extra)
    assert assess(row)["grade"] == "unassessable"


def test_only_one_supplement_and_only_requested_fields_per_site():
    rows = {FINAL: report_row(), DELETE: report_row()}
    tests = rows[FINAL].pop("tests")
    rows[FINAL].pop("execution")
    rows[DELETE].pop("signal")
    before = deepcopy(rows)
    patch = {
        FINAL: {"tests": tests, "signal": "changed", "grade": "pass", "extra": True},
        DELETE: {"signal": "exited/0", "action": "unsafe"},
        ("alien.py", 1, "wait"): {"execution": "failed"},
    }
    supplement = Mock(return_value=patch)
    out = review_rows(rows, supplement=supplement)
    supplement.assert_called_once_with({FINAL: {"tests", "execution"}, DELETE: {"signal"}})
    assert out["additions"] == {FINAL: {"tests": tests}, DELETE: {"signal": "exited/0"}}
    final, delete = out["findings"][FINAL], out["findings"][DELETE]
    assert final["tests"] == tests and final["signal"] == "exited/0"
    assert "extra" not in final and final["missing"] == {"execution"}
    assert final["grade"] == "unassessable"
    assert delete["signal"] == "exited/0" and delete["action"] == "safe"
    assert delete["grade"] == "pass" and not delete["missing"]
    rows[FINAL]["guards"]["delete"].clear()
    assert out["original"] == before


def decision():
    return dict(site=FINAL, version=VERSION, human="reviewer-17",
                decision="retain receipt", revisit_if={"admissibility": "revoked",
                                                       "execution": "failed"})


def test_behavior_dispute_needs_tests_even_with_human_policy():
    finding = assess(report_row(dispute="behavior"), knowledge=[decision()])
    assert finding["route"] == "tests"
    assert finding["resolution"] is None


@pytest.mark.parametrize("admissibility,execution,route,resolution", [
    ("revoked", "failed", None, "retain receipt"),
    ("allowed", "failed", "human", None),
    ("revoked", "succeeded", "human", None),
])
def test_either_recorded_revisit_condition_reopens_policy(admissibility, execution, route, resolution):
    record = decision()
    record["revisit_if"] = {"admissibility": admissibility, "execution": execution}
    finding = assess(report_row(dispute="policy"), knowledge=[record])
    assert finding["resolution"] == resolution
    assert finding["route"] == route
    assert finding["grade"] == "pass"


@pytest.mark.parametrize("change", ["absent", "site", "version", "anonymous"])
def test_policy_rechecks_scope_and_provenance(change):
    record = decision()
    row = report_row(dispute="policy")
    version = VERSION
    if change == "site":
        record["site"] = DELETE
    elif change == "version":
        version = "5.5.0"
        row["citation"]["version"] = version
    elif change == "anonymous":
        del record["human"]
    knowledge = [] if change == "absent" else [record]
    finding = assess(row, version=version, knowledge=knowledge)
    assert finding["resolution"] is None
    assert finding["route"] == "human"
    assert finding["grade"] == "pass"
