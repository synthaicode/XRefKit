import unittest

from tools.pm_candidate_controls import evaluate


BASE_NORMAL, BASE_FAULT, CAND_NORMAL, CAND_FAULT = range(4)


def t08_rows():
    return [
        dict(fault=False, extra=False, ids=["a", "b"], injected=[], failures=[],
             errors=0, skipped=0),
        dict(fault=True, extra=False, ids=["b", "a"], injected=[], failures=[],
             errors=0, skipped=0),
        dict(fault=False, extra=True, ids=["a", "b", "c"], injected=[], failures=[],
             errors=0, skipped=0),
        dict(fault=True, extra=True, ids=["c", "b", "a"], injected=["c"],
             failures=["c"], errors=0, skipped=0),
    ]


def t06_rows():
    rows = t08_rows()
    rows[BASE_FAULT]["injected"] = ["a"]
    rows[CAND_NORMAL]["ids"] = ["a", "b"]
    rows[CAND_FAULT].update(ids=["b", "a"], injected=["a"], failures=["a"])
    return rows


class CandidateControlsTests(unittest.TestCase):
    def assertRejectedChange(self, index, **changes):
        rows = t08_rows()
        rows[index].update(changes)
        self.assertIs(evaluate("T08", rows), False)

    def test_valid_controls_in_either_order(self):
        for view, fixture in (("T06", t06_rows), ("T08", t08_rows)):
            for reverse in (False, True):
                with self.subTest(view=view, reverse=reverse):
                    rows = fixture()
                    if reverse:
                        rows.reverse()
                    self.assertIs(evaluate(view, rows), True)

    def test_only_one_of_multiple_injected_tests_fails(self):
        rows = t08_rows()
        rows[CAND_FAULT]["injected"] = ["a", "c"]
        self.assertIs(evaluate("T08", rows), True)

    def test_error_invalidates_run_with_or_without_assertion_failure(self):
        for failures in ([], ["c"]):
            with self.subTest(failures=failures):
                self.assertRejectedChange(CAND_FAULT, errors=1, failures=failures)

    def test_injection_requires_fault_and_known_ids(self):
        for index, injected in (
            (CAND_FAULT, []),
            (BASE_NORMAL, ["a"]),
            (CAND_NORMAL, ["a"]),
            (CAND_FAULT, ["c", "x"]),
            (BASE_FAULT, ["c"]),
        ):
            with self.subTest(index=index, injected=injected):
                self.assertRejectedChange(index, injected=injected)

    def test_candidate_failure_must_identify_an_injected_test(self):
        self.assertRejectedChange(CAND_FAULT, failures=["a"])
        self.assertRejectedChange(CAND_FAULT, injected=["x"], failures=["x"])

    def test_exactly_one_candidate_fault_failure(self):
        self.assertRejectedChange(CAND_FAULT, failures=[])
        self.assertRejectedChange(CAND_FAULT, failures=["c", "c"])
        self.assertRejectedChange(CAND_FAULT, injected=["a", "c"], failures=["a", "c"])

    def test_no_other_failures(self):
        for index in (BASE_NORMAL, BASE_FAULT, CAND_NORMAL):
            with self.subTest(index=index):
                self.assertRejectedChange(index, failures=["a"])

    def test_id_drift_despite_matching_counts(self):
        for indices in ((BASE_FAULT,), (CAND_FAULT,), (CAND_NORMAL, CAND_FAULT)):
            with self.subTest(indices=indices):
                rows = t08_rows()
                for index in indices:
                    ids = rows[index]["ids"]
                    ids[ids.index("b")] = "x"
                self.assertIs(evaluate("T08", rows), False)

    def test_duplicate_candidate_ids(self):
        rows = t08_rows()
        for index in (CAND_NORMAL, CAND_FAULT):
            rows[index]["ids"].append("a")
        self.assertIs(evaluate("T08", rows), False)

    def test_empty_baseline_ids(self):
        rows = t08_rows()
        for index in (BASE_NORMAL, BASE_FAULT):
            rows[index]["ids"] = []
        self.assertIs(evaluate("T08", rows), False)

    def test_ids_must_be_nonblank_strings(self):
        for invalid in ("", " \t", 1, ["a"]):
            with self.subTest(invalid=invalid):
                rows = t08_rows()
                for row in rows:
                    ids = row["ids"]
                    ids[ids.index("a")] = invalid
                self.assertIs(evaluate("T08", rows), False)

    def test_invalid_view(self):
        for view in ("T07", "t06", None, []):
            with self.subTest(view=view):
                self.assertIs(evaluate(view, t08_rows()), False)

    def test_requires_list_of_four_rows(self):
        for rows in (None, tuple(t08_rows()), t08_rows()[:3], t08_rows() + t08_rows()[:1]):
            with self.subTest(rows=rows):
                self.assertIs(evaluate("T08", rows), False)

    def test_duplicate_combination(self):
        rows = t08_rows()
        rows[BASE_FAULT] = rows[BASE_NORMAL].copy()
        self.assertIs(evaluate("T08", rows), False)

    def test_row_shape(self):
        rows = t08_rows()
        rows[BASE_NORMAL] = None
        self.assertIs(evaluate("T08", rows), False)
        self.assertRejectedChange(BASE_NORMAL, tests=2)
        for key in t08_rows()[BASE_NORMAL]:
            with self.subTest(missing=key):
                rows = t08_rows()
                del rows[BASE_NORMAL][key]
                self.assertIs(evaluate("T08", rows), False)

    def test_integer_flags(self):
        for index, row in enumerate(t08_rows()):
            for key in ("fault", "extra"):
                with self.subTest(index=index, key=key):
                    self.assertRejectedChange(index, **{key: int(row[key])})

    def test_list_fields(self):
        for key in ("ids", "injected", "failures"):
            values = t08_rows()[CAND_FAULT][key]
            for invalid in (None, tuple(values), "".join(values)):
                with self.subTest(key=key, invalid=invalid):
                    self.assertRejectedChange(CAND_FAULT, **{key: invalid})

    def test_unhashable_injection_or_failure(self):
        for key in ("injected", "failures"):
            with self.subTest(key=key):
                self.assertRejectedChange(CAND_FAULT, **{key: [["c"]]})

    def test_counts_must_be_integer_zero(self):
        for index in range(4):
            for key in ("errors", "skipped"):
                for invalid in (1, -1, False, 0.0, "0", None):
                    with self.subTest(index=index, key=key, invalid=invalid):
                        self.assertRejectedChange(index, **{key: invalid})
