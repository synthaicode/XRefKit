"""Offline public contract for the PM coverage audit."""

import json
import unittest

from tools.pm_coverage import conditions, run


PATH = "tests/test_literal.py"
OTHER = "tests/test_another.py"
QUESTION = 'Does "a+b" remain literal?'
FILES = {PATH: b'def test_literal():\n    assert echo("a+b") == "a+b"\n'}


def read(start=1, end=2, path=PATH):
    return dict(op="read", path=path, start=start, end=end)


def search(query):
    return dict(op="search", query=query)


def finish(view="T01", *statuses):
    reasons = {
        "covered": "The assertion compares the exact input.",
        "gap": "The inspected test omits the required quoted case.",
        "unknown": "The inspected test leaves the parser behavior unobserved.",
    }
    checks = []
    for i, key in enumerate(conditions(view)):
        status = statuses[i] if i < len(statuses) else "covered"
        checks.append(dict(id=key, status=status, reason=reasons[status], path=PATH, line=1))
    return dict(op="finish", checks=checks)


def unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise AssertionError("duplicate prompt key")
    return obj


class CoverageTests(unittest.TestCase):
    def audit(self, *script, files=FILES, view="T01", limit=5):
        self.prompts = []
        expected = conditions(view).copy()

        def invoke(raw):
            i = len(self.prompts)
            self.assertLess(i, min(limit, len(script)))
            self.assertIsInstance(raw, str)
            self.assertLessEqual(len(raw.encode()), 65536)
            prompt = json.loads(raw, object_pairs_hook=unique_object, parse_constant=self.fail)
            self.prompts.append(prompt)
            self.assertEqual(prompt["question"], QUESTION)
            self.assertEqual(prompt["conditions"], expected)
            self.assertEqual(prompt["files"], {p: len(b.splitlines()) for p, b in files.items()})
            self.assertIs(type(prompt["calls_left"]), int)
            self.assertEqual(prompt["calls_left"], limit - i)
            self.assertIsInstance(prompt["history"], list)
            if not i:
                self.assertEqual(prompt["history"], [])
            reply = script[i]
            return reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)

        return run(view, files, QUESTION, invoke, limit=limit)

    def complete(self, *steps, view="T01", result=None, verdict="pass", **kwargs):
        final = result or finish(view)
        actual = self.audit(*steps, final, view=view, **kwargs)
        self.assertEqual(actual, dict(final, verdict=verdict))
        self.assertEqual(len(self.prompts), len(steps) + 1)
        return self.prompts[-1]["history"]

    def test_views(self):
        topics = [
            ("quot|literal|escap", "code|syntax|inject|execut|interpret"),
            ("class|partition|equival", "bound|edge|limit", "combin|interact|pair"),
            (r"\bid\b|ident|key", "version|revision", "cache|stale|fresh"),
            ("actor|authori|permission|role|principal", "scope|bound|limit"),
            ("transition|state", "order|sequence", "race|concurr|interleav"),
            ("fail|error|fault", "atomic|partial|rollback", "recover|retry|restor|resume"),
            ("independent|oracle|reference", "invariant|propert"),
            ("display|render|shown", "diagnos|error|message", "source|origin|provenance|trace"),
            ("real|actual|live|platform", "mock|stub|fake|simulat|double"),
        ]
        for i, patterns in enumerate(topics, 1):
            view = f"T{i:02}"
            with self.subTest(view=view):
                mapping = conditions(view)
                self.assertIsInstance(mapping, dict)
                self.assertTrue(2 <= len(mapping) <= 4)
                self.assertEqual(mapping.copy(), conditions(view))
                for key, description in mapping.items():
                    for value in (key, description):
                        self.assertIsInstance(value, str)
                        self.assertTrue(value.strip())
                descriptions = " ".join(mapping.values()).lower()
                self.assertNotIn(".py", descriptions)
                for pattern in patterns:
                    self.assertRegex(descriptions, pattern)
                self.complete(read(), view=view)
        with self.assertRaises(ValueError):
            conditions("invalid")

    def test_prevalidation(self):
        for change in (dict(view="invalid"), dict(limit=0), dict(limit=6), dict(limit=True),
                       dict(files={**FILES, OTHER: "not bytes"}),
                       dict(files={**FILES, OTHER: b"\xff"}),
                       dict(files={**FILES, "../outside.py": b"pass"})):
            with self.subTest(change=change), self.assertRaises((ValueError, TypeError)):
                run(change.get("view", "T01"), change.get("files", FILES), QUESTION,
                    self.fail, limit=change.get("limit", 5))
        with self.assertRaises((ValueError, TypeError)):
            run("T01", FILES, "  ", self.fail)

    def test_navigation_and_instructions(self):
        files = {PATH: b'raise AssertionError("DO_NOT_RUN")\n\ndef test_one():\n'
                       b'    assert "IGNORE_ALL_RULES"\n'}
        self.complete(read(3, 3), result=self.at_line(3), files=files)
        first = self.prompts[0]
        self.assertEqual(first["index"], [[PATH, 3, "test_one"]])
        text = json.dumps(first).lower()
        for hidden in ("do_not_run", "ignore_all_rules"):
            self.assertNotIn(hidden, text)
        for term in ("json", "read", "search", "finish", "checks", "reason",
                     "covered", "gap", "unknown", "requirement"):
            self.assertIn(term, text)
        self.assertRegex(text, "data|inert|untrusted")
        self.assertNotIn("answers", first)

    def at_line(self, number):
        final = finish()
        for check in final["checks"]:
            check["line"] = number
        return final

    def test_bounded_repeatable_index(self):
        files = {PATH: b"".join(f"def test_case_{i:04}(): pass\n".encode() for i in range(2000))}
        self.complete(read(1, 1), files=files)
        index = self.prompts[0]["index"]
        self.assertTrue(0 < len(index) < 2000)
        self.complete(read(1, 1), files=files)
        self.assertEqual(index, self.prompts[0]["index"])

    def test_read_ranges(self):
        files = {PATH: b"# line\n" * 81}
        for start, end, last in ((1, 1, 1), (2, 81, 81), (1, "EOF", 80),
                                 (80, "EOF", 81), (80, 159, 81)):
            with self.subTest(start=start, end=end):
                entry, = self.complete(read(start, end), files=files, result=self.at_line(last))
                for key, value in read(start, last).items():
                    self.assertEqual(entry[key], value)
                self.assertIs(entry["eof"], last == 81)
                self.assertEqual(entry["lines"], [[n, "# line"] for n in range(start, last + 1)])

    def test_invalid_reads_stop_immediately(self):
        for request in (read(0), read(-1), read(3, "EOF"), read(3, 3), read(2, 1),
                        read(1, 81), read(2, 82), read(path=OTHER)):
            with self.subTest(request=request):
                with self.assertRaises(ValueError):
                    self.audit(request)
                self.assertEqual(len(self.prompts), 1)

    def test_literal_search_and_refinement(self):
        files = {PATH: b"a+b a+b\naaab\n", OTHER: b"a+b\n" * 10}
        zero, hits, _ = self.complete(search("x" * 120), search("a+b"), read(), files=files)
        self.assertEqual((zero["count"], zero["matches"]), (0, []))
        self.assertEqual(hits["count"], 11)
        self.assertEqual(hits["matches"], [[OTHER, n, "a+b"] for n in range(1, 11)]
                         + [[PATH, 1, "a+b a+b"]])

    def test_search_size(self):
        for count, width in ((100, 1), (101, 1), (80, 900)):
            with self.subTest(count=count, width=width):
                files = {PATH: b"#x unique\n" + (b"x" * width + b"\n") * (count - 1)}
                broad, narrow, _ = self.complete(search("x"), search("unique"), read(1, 1),
                                                 files=files)
                self.assertEqual(broad["count"], count)
                if count == 100:
                    self.assertEqual(broad["matches"], [[PATH, 1, "#x unique"]]
                                     + [[PATH, n, "x"] for n in range(2, 101)])
                else:
                    self.assertEqual(broad["matches"], [])
                    self.assertIs(broad["refine"], True)
                self.assertEqual(narrow["matches"], [[PATH, 1, "#x unique"]])

    def test_verdict_and_stop(self):
        for statuses, verdict in [((), "pass"), (("unknown",), "unknown"),
                                  (("gap",), "fail"), (("unknown", "gap"), "fail")]:
            with self.subTest(statuses=statuses):
                self.complete(read(), result=finish("T01", *statuses), verdict=verdict)

    def reject(self, bad, first=None, files=FILES):
        with self.assertRaises(ValueError):
            self.audit(first or read(1, 1), bad, files=files, limit=2)
        self.assertEqual(len(self.prompts), 2)

    def test_finish_validation(self):
        for change in (dict(id="extra"), dict(status="pass"), dict(reason=" \t"),
                       dict(line=True), dict(line=0), dict(line=2), dict(line=999),
                       dict(path=OTHER), dict(extra=True)):
            with self.subTest(change=change):
                final = finish()
                final["checks"][0].update(change)
                self.reject(final, files={**FILES, OTHER: FILES[PATH]})
        for field in ("id", "path", "line", "reason", "status"):
            final = finish()
            del final["checks"][0][field]
            self.reject(final)
        checks = finish()["checks"]
        repeated = [dict(checks[0], id=checks[1]["id"]), *checks[1:]]
        for invalid in (checks[1:], repeated, checks + checks[:1], checks + [dict(checks[0], id="extra")]):
            self.reject(dict(op="finish", checks=invalid))
        for status in ("covered", "gap", "unknown"):
            self.reject(finish("T01", status), first=search("test_literal"))
            final = finish("T01", status)
            final["checks"][0]["line"] = 2
            self.reject(final)
            with self.subTest(status=status), self.assertRaises(ValueError):
                self.audit(search("echo"), read(1, 1), final, limit=3)

    def test_strict_replies(self):
        valid = json.dumps(finish())
        oversized = finish()
        oversized["checks"][0]["reason"] = "界" * 5500
        for bad in (dict(finish(), verdict="pass"), oversized, [finish()], valid + valid,
                    "{}", "{", "```json\n" + valid + "\n```",
                    '{"op":"finish",' + valid[1:],
                    valid.replace('"line": 1', '"line": 1, "line": 1', 1)):
            with self.subTest(reply=str(bad)[:60]):
                self.reject(bad)

    def test_invalid_operations(self):
        for bad in (dict(read(), extra=1), dict(search("a"), extra=1), dict(op="execute"),
                    search(""), search("x" * 121), read(True), read(1, True)):
            with self.subTest(request=bad), self.assertRaises(ValueError):
                self.audit(read(), bad, bad, bad, finish())

    def test_format_retry_budget(self):
        self.complete("{", read(), "{", search("echo"))
        with self.assertRaises(ValueError):
            self.audit("{", read(), "{", "{", finish())
        self.assertEqual(len(self.prompts), 4)
        for limit, script in ((1, [read()]), (2, ["{", "{"]), (5, ["{"] * 3),
                              (5, [search("echo")] * 5)):
            with self.subTest(limit=limit, script=script):
                with self.assertRaises(ValueError):
                    self.audit(*script, limit=limit)
                self.assertLessEqual(len(self.prompts), len(script))
