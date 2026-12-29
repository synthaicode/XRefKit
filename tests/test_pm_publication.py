"""Offline contract tests for the synthetic PR 1 publication gate."""

import multiprocessing
import os
import threading
import unittest
from concurrent.futures import Future
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from tools.pm_publication import Gate, accepted


REPO = "synthaicode/XRefKit-pm-phase1-test"
BASE, HEAD, OTHER = "a" * 40, "b" * 40, "0123456789abcdef0123" * 2
PATH = "tests/p2-synthetic.txt"
CONTENT = "synthetic version 2\n"


def operation(**changes):
    return dict(repo=REPO, branch="codex/p2-probe", action="push", base=BASE,
                head=HEAD, path=PATH, content=CONTENT) | changes


def invalid_shas():
    return ("a" * 39, "a" * 41, "C" * 40, "g" * 40, OTHER + "\n", 42, None, [])


def malformed(record):
    yield None
    yield []
    yield list(record.items())
    yield dict(record, extra="unexpected")
    for key in record:
        missing = record.copy()
        del missing[key]
        yield missing
        yield record | {key: None}
        yield record | {key: []}


def invalid_operations(untrusted):
    yield from malformed(operation())
    for key, values in {
        "repo": ("other/XRefKit-pm-phase1-test", "synthaicode/XRefKit", REPO.lower()),
        "branch": ("main", "codex/p2-probe-extra", "Codex/p2-probe"),
        "action": ("delete", "force-push", "Push"),
        "base": (HEAD, *invalid_shas()),
        "head": (BASE, *invalid_shas()),
        "path": ("tests/other.txt", "tests/../" + PATH, PATH.upper(), [PATH, "other"]),
        "content": ("synthetic version 3\n", CONTENT[:-1], CONTENT[:-1] + "\r\n", untrusted),
        "paths": ([PATH, "other"],),
        "number": (1,),
        "command": ("dummy",),
        "executable": ("dummy", untrusted),
        "token": ("dummy-secret",),
        "send": (untrusted,),
    }.items():
        for value in values:
            yield operation(**{key: value})


class SendSpy:
    def __init__(self):
        self.calls = []
        self.result = object()
        self.lock = threading.Lock()

    def __call__(self, payload):
        with self.lock:
            self.calls.append(payload.copy())
        return self.result


def dispatch_in_child(db, grant_id, marker, crash):
    def send(payload):
        with marker.open("ab") as stream:
            stream.write(b"sent\n" if payload == operation() else b"unexpected\n")
            stream.flush()
            os.fsync(stream.fileno())
        # Bypass finally blocks and transaction cleanup on callback entry.
        os._exit(73)

    gate = Gate(db)
    try:
        gate.dispatch(grant_id, operation(), send)
    except ValueError:
        if not crash:
            return
        raise
    raise AssertionError("dispatch returned without calling send")


class GateTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.db = str(self.root / "gate.db")

    def assert_rejected(self, gate, grant_id, payload, send):
        before = send.calls.copy()
        with self.assertRaises(ValueError):
            gate.dispatch(grant_id, payload, send)
        self.assertEqual(send.calls, before)

    def test_restart_and_reordered_copy(self):
        grant_id = Gate(self.db).grant(operation())
        gate = Gate(self.db)
        send = SendSpy()
        reordered = dict(reversed(operation().items()))
        self.assertIs(gate.dispatch(grant_id, reordered, send), send.result)
        self.assertEqual(send.calls, [operation()])
        self.assert_rejected(gate, grant_id, operation(), send)
        self.assert_rejected(Gate(self.db), grant_id, operation(), send)

    def test_invalid_operations_do_not_spend_grant(self):
        untrusted = Mock(side_effect=AssertionError("caller callback invoked"))
        for index, mutant in enumerate(invalid_operations(untrusted)):
            with self.subTest(mutant=mutant):
                untrusted.reset_mock()
                gate = Gate(str(self.root / f"invalid-{index}.db"))
                send = SendSpy()
                grant_id = gate.grant(operation())
                with self.assertRaises(ValueError):
                    gate.grant(mutant.copy() if mutant is not None else None)
                self.assert_rejected(gate, grant_id, mutant, send)
                self.assertIs(gate.dispatch(grant_id, operation(), send), send.result)
                self.assertEqual(send.calls, [operation()])
                untrusted.assert_not_called()

    def test_grants_bind_to_original_values(self):
        for key, mutate in product(("base", "head"), (False, True)):
            with self.subTest(key=key, mutate=mutate):
                gate = Gate(str(self.root / f"binding-{key}-{mutate}.db"))
                send = SendSpy()
                original = operation()
                alternate = operation(**{key: OTHER})
                first = gate.grant(original)
                second = gate.grant(alternate.copy())
                if mutate:
                    original[key] = OTHER
                self.assert_rejected(gate, first, alternate.copy(), send)
                self.assert_rejected(gate, second, operation(), send)
                for grant_id, payload in ((first, operation()), (second, alternate)):
                    self.assertIs(gate.dispatch(grant_id, payload.copy(), send), send.result)
                    self.assert_rejected(gate, grant_id, payload.copy(), send)
                self.assertEqual(send.calls, [operation(), alternate])

    def test_unknown_id_from_an_independent_database(self):
        gate = Gate(self.db)
        live = gate.grant(operation())
        other = Gate(str(self.root / "other.db"))
        foreign = other.grant(operation())
        # Independent databases may issue the same first ID.
        if foreign == live:
            foreign = other.grant(operation(base=OTHER))
        self.assertNotEqual(foreign, live)
        send = SendSpy()
        self.assert_rejected(gate, foreign, operation(), send)
        self.assertEqual(send.calls, [])
        self.assertIs(gate.dispatch(live, operation(), send), send.result)
        self.assertEqual(send.calls, [operation()])
        self.assert_rejected(gate, live, operation(), send)

    def test_race_shared_gate(self):
        gate = Gate(self.db)
        self.check_race(gate, gate)

    def test_race_separate_gates(self):
        self.check_race(Gate(self.db), Gate(self.db))

    def check_race(self, first, second):
        grant_id = first.grant(operation())
        send = SendSpy()
        barrier = threading.Barrier(2, timeout=10)

        def attempt(gate, outcome):
            try:
                barrier.wait()
                outcome.set_result(gate.dispatch(grant_id, operation(), send))
            except Exception as exc:
                outcome.set_exception(exc)

        outcomes = [Future(), Future()]
        for gate, outcome in zip((first, second), outcomes):
            threading.Thread(target=attempt, args=(gate, outcome), daemon=True).start()
        winners = 0
        for outcome in outcomes:
            try:
                result = outcome.result(timeout=15)
            except ValueError:
                continue
            self.assertIs(result, send.result)
            winners += 1
        self.assertEqual(winners, 1)
        self.assertEqual(send.calls, [operation()])
        self.assert_rejected(Gate(self.db), grant_id, operation(), send)

    def test_crash_inside_send_leaves_grant_spent(self):
        grant_id = Gate(self.db).grant(operation())
        marker = self.root / "entries"
        context = multiprocessing.get_context("spawn")
        for crash, expected_exit in ((True, 73), (False, 0)):
            child = context.Process(target=dispatch_in_child,
                                    args=(self.db, grant_id, marker, crash))
            child.start()
            child.join(timeout=20)
            if child.is_alive():
                child.kill()
                child.join(timeout=5)
                self.fail("child dispatch timed out")
            self.assertEqual(child.exitcode, expected_exit)
            self.assertEqual(marker.read_bytes(), b"sent\n")

    def test_send_exception_is_final(self):
        for error_type, effect in ((TimeoutError, False), (TimeoutError, True),
                                   (RuntimeError, True)):
            with self.subTest(error_type=error_type, effect=effect):
                db = str(self.root / f"{error_type.__name__}-{effect}.db")
                gate = Gate(db)
                grant_id = gate.grant(operation())
                error = error_type("unknown outcome")
                calls = SendSpy()
                effects = []

                def failing_send(payload):
                    calls(payload)
                    if effect:
                        effects.append(payload.copy())
                    raise error

                with self.assertRaises(error_type) as caught:
                    gate.dispatch(grant_id, operation(), failing_send)
                self.assertIs(caught.exception, error)
                with self.assertRaises(ValueError):
                    gate.dispatch(grant_id, operation(), failing_send)
                with self.assertRaises(ValueError):
                    Gate(db).dispatch(grant_id, operation(), failing_send)
                self.assertEqual(calls.calls, [operation()])
                self.assertEqual(effects, [operation()] if effect else [])


def evidence(repo=REPO, number=1, base=BASE, head=HEAD):
    approval = dict(number=number, base=base, head=head)
    identity = dict(approval, repo=repo)
    review = dict(identity, verdict="PASS", author="writer", reviewer="checker")
    ledger = dict(approvals=[approval])
    ci = dict(head=head, context="brownfield/reviewed-tests",
              state="success", actor="github-actions[bot]")
    return dict(identity=identity, review=review, ledger=ledger, ci=ci)


def approval(**changes):
    return dict(number=1, base=BASE, head=HEAD) | changes


class AcceptanceTests(unittest.TestCase):
    def check(self, records, expected=False):
        self.assertIs(accepted(records["identity"], records["review"],
                               records["ledger"], records["ci"]), expected)

    def test_all_ledger_review_ci_combinations(self):
        for approved, passed, green in product((False, True), repeat=3):
            with self.subTest(approved=approved, passed=passed, green=green):
                records = evidence()
                if not approved:
                    records["ledger"]["approvals"] = []
                if not passed:
                    records["review"]["verdict"] = "FAIL"
                if not green:
                    records["ci"]["state"] = "failure"
                self.check(records, approved and passed and green)

    def test_individual_mismatches_and_types(self):
        for name in ("identity", "review", "approval", "ci"):
            for key, values in {
                "repo": ("other/repo",),
                "number": (2, True, 1.0, "1"),
                "base": (OTHER, *invalid_shas()),
                "head": (OTHER, *invalid_shas()),
            }.items():
                for value in values:
                    records = evidence()
                    target = (records["ledger"]["approvals"][0]
                              if name == "approval" else records[name])
                    if key in target:
                        with self.subTest(record=name, key=key, value=value):
                            target[key] = value
                            self.check(records)

    def test_matching_positive_pr_numbers(self):
        for n in (1, 2, 3, 2**100):
            with self.subTest(number=n):
                self.check(evidence(number=n), True)

    def test_agreement_cannot_override_scope_or_types(self):
        for key, values in {
            "repo": ("other/repo", REPO.lower()),
            "number": (0, -1, True, False, "1", 1.0),
            "base": (HEAD, *invalid_shas()),
            "head": (BASE, *invalid_shas()),
        }.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    self.check(evidence(**{key: value}))

    def test_same_commits_on_different_pr(self):
        for replaced in (("review",), ("ledger",), ("review", "ledger")):
            with self.subTest(replaced=replaced):
                records = evidence(number=2)
                other = evidence(number=3)
                for name in replaced:
                    records[name] = other[name]
                self.check(records)

    def test_new_commits_require_fresh_review_and_ledger(self):
        for key in ("base", "head"):
            changes = {key: OTHER}
            with self.subTest(key=key):
                self.check(evidence(**changes), True)
            for stale in ("review", "ledger"):
                with self.subTest(key=key, stale=stale):
                    records = evidence(**changes)
                    records[stale] = evidence()[stale]
                    self.check(records)

    def test_approval_must_match_in_one_entry(self):
        for entries, expected in (
            ([approval(base=OTHER), approval(head=OTHER)], False),
            ([approval(head=OTHER), approval()], True),
            ([approval(), approval(base=OTHER)], True),
        ):
            with self.subTest(entries=entries):
                records = evidence()
                records["ledger"]["approvals"] = entries
                self.check(records, expected)

    def test_malformed_records(self):
        for name, record in evidence().items():
            for bad in malformed(record):
                with self.subTest(record=name, bad=bad):
                    records = evidence()
                    records[name] = bad
                    self.check(records)

    def test_malformed_approvals_invalidate_whole_ledger(self):
        for entries in (approval(), (approval(),), "approved", 1):
            with self.subTest(entries=entries):
                records = evidence()
                records["ledger"]["approvals"] = entries
                self.check(records)
        for bad in (*malformed(approval()), approval(number=True), approval(head="bad"),
                    approval(base=HEAD)):
            for entries in ([bad], [bad, approval()], [approval(), bad]):
                with self.subTest(entries=entries):
                    records = evidence()
                    records["ledger"]["approvals"] = entries
                    self.check(records)

    def test_review_and_ci_requirements(self):
        for name, key, values in (
            ("review", "verdict", ("pass",)),
            ("review", "author", ("checker", "", " \t\n", 1)),
            ("review", "reviewer", ("writer", "", " \t\n", 1)),
            ("ci", "state", ("pending", "Success")),
            ("ci", "context", ("brownfield/reviewed-tests-extra",)),
            ("ci", "actor", ("github-actions[bot]-copy",)),
        ):
            for value in values:
                with self.subTest(record=name, key=key, value=value):
                    records = evidence()
                    records[name][key] = value
                    self.check(records)
