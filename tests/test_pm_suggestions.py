"""Offline contract for mandatory PM coverage checks and optional suggestions."""

import json
import re
import unittest

from tools.pm_coverage import conditions, run


IDS = {
    "T01": ("literal", "contexts", "execution"),
    "T02": ("classes", "boundaries", "combinations"),
    "T03": ("identity", "version", "freshness"),
    "T04": ("authority", "scope", "effects"),
    "T05": ("transitions", "order", "races"),
    "T06": ("failure", "atomicity", "recovery"),
    "T07": ("oracle", "invariants"),
    "T08": ("display", "diagnostics"),
    "T09": ("real", "doubles"),
}
PATH, OTHER = "tests/test_sample.py", "tests/test_other.py"
FILES = {PATH: b"assert first\n   \nassert second\nassert unseen\n", OTHER: b"assert other\n"}
QUESTION = "Does the result preserve the input?"
READ = dict(op="read", path=PATH, start=1, end=3)
SEARCH = dict(op="search", query="unseen")


def finish(view, *statuses):
    checks = [dict(id=key, status=statuses[i] if i < len(statuses) else "covered",
                   path=PATH, line=1, reason="Inspect the first comparison.")
              for i, key in enumerate(IDS[view])]
    return dict(op="finish", checks=checks)


def suggestions(view, count=1):
    keys = IDS[view]
    return [dict(related_id=keys[i % len(keys)], path=PATH, line=3,
                 proposal=f"Add comparison case {i}.") for i in range(count)]


class SuggestionTests(unittest.TestCase):
    def audit(self, view, *script, limit=5):
        self.prompts = []

        def invoke(raw):
            i = len(self.prompts)
            self.assertLess(i, min(limit, len(script)))
            self.assertLessEqual(len(raw.encode()), 65536)
            prompt = json.loads(raw)
            self.prompts.append(prompt)
            self.assertEqual(prompt["calls_left"], limit - i)
            self.assertEqual(prompt["question"], QUESTION)
            self.assertEqual(prompt["conditions"], conditions(view))
            self.assertEqual(set(prompt["conditions"]), set(IDS[view]))
            reply = script[i]
            return reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)

        return run(view, FILES, QUESTION, invoke, limit=limit)

    def test_only_mandatory_checks_decide(self):
        cases = [((), "pass"), (("covered", "unknown"), "unknown"),
                 (("unknown", "gap"), "fail")]
        for view in IDS:
            for statuses, verdict in cases:
                for count in (None, 0, 1, 5):
                    with self.subTest(view=view, statuses=statuses, count=count):
                        reply = finish(view, *statuses)
                        if count is not None:
                            reply["suggestions"] = suggestions(view, count)
                        self.assertEqual(self.audit(view, READ, reply), dict(reply, verdict=verdict))

    def reject(self, view, *script):
        with self.assertRaises(ValueError):
            self.audit(view, *script, limit=len(script))
        self.assertEqual(len(self.prompts), len(script))

    def test_model_cannot_change_check_roles(self):
        view = "T04"
        reply = dict(finish(view), suggestions=suggestions(view))
        a, b, c = reply["checks"]
        for checks in ([b, c], [a, a, c], [a, b, c, dict(a, id="extra")],
                       [a, dict(b, optional=True), c], [a, dict(b, status="suggestion"), c]):
            with self.subTest(checks=checks):
                self.reject(view, READ, dict(reply, checks=checks))
        for field in ("verdict", "override", "verdict_override"):
            with self.subTest(field=field):
                self.reject(view, READ, dict(reply, **{field: "fail"}))
        for op in (READ, SEARCH):
            with self.subTest(op=op), self.assertRaises(ValueError):
                self.audit(view, dict(op, suggestions=[]), READ, reply)

    def test_invalid_suggestions_are_errors(self):
        for view in IDS:
            item, = suggestions(view)
            invalid = [None, False, {}, "[]", item, suggestions(view, 6), [None], [item, "text"]]
            invalid.extend([{k: v for k, v in item.items() if k != key}] for key in item)
            for key, values in {
                "related_id": ("extra", None, []),
                "path": ("missing.py", None),
                "line": (True, False, 1.0, "1", 0, -1, 2, 4, 5),
                "proposal": ("", " \t\n", 1, None),
                "status": ("gap",), "verdict": ("fail",), "extra": (True,),
            }.items():
                invalid.extend([dict(item, **{key: value})] for value in values)
            for value in invalid:
                with self.subTest(view=view, value=value):
                    self.reject(view, READ, SEARCH, dict(finish(view), suggestions=value))

            with self.subTest(view=view, unread_path=OTHER):
                reply = dict(finish(view), suggestions=[dict(item, path=OTHER, line=1)])
                self.reject(view, dict(READ, end=1), reply)

    def test_duplicate_keys_at_each_level(self):
        reply = dict(finish("T08"), suggestions=suggestions("T08"))
        raw = json.dumps(reply)
        for obj, key in ((reply, "suggestions"), (reply["checks"][0], "id"),
                         (reply["suggestions"][0], "proposal")):
            field = json.dumps({key: obj[key]})[1:-1]
            bad = raw.replace(field, f"{field}, {field}", 1)
            with self.subTest(key=key):
                self.reject("T08", READ, bad)

    def test_budgets_include_suggestions(self):
        reply = dict(finish("T01"), suggestions=suggestions("T01"))
        self.assertEqual(self.audit("T01", "{", READ, "{", SEARCH, reply),
                         dict(reply, verdict="pass"))
        with self.assertRaises(ValueError):
            self.audit("T01", READ, "{", "{", "{", reply)
        self.assertEqual(len(self.prompts), 4)
        reply["suggestions"][0]["proposal"] = "界" * 5500
        self.reject("T01", READ, reply)

    def assert_topics(self, text, *patterns):
        for pattern in patterns:
            self.assertRegex(text, pattern)

    def test_review_instructions(self):
        for view in IDS:
            with self.subTest(view=view):
                self.audit(view, READ, finish(view))
                prompt = self.prompts[0]
                self.assertFalse({"answers", "questions", "verdict"} & prompt.keys())
                task = " ".join(prompt["task"].lower().split())
                guidance = task + " " + " ".join(prompt["conditions"].values()).lower()
                self.assertNotRegex(guidance, r"\.py\b|\bline\s+#?\d+\b|\banswer\s*[:=]")
                self.assert_topics(
                    task, "finish", "checks", "suggestions", "related_id", "proposal",
                    r"\[\s*\]", r"\b5\b|five", "mandatory|required",
                    "optional|supplement|advisory", "non.?blank|non.?empty",
                    "positive|1-based|>= ?1|> ?0", "int", "read",
                    "direct|explicit", "positive|support|confirm|in favor",
                    "negative|counter|contradict|against|refut",
                    "requirement", "lens|lenses|generic|general|condition",
                    "control|govern|preced|priority|outrank|scope|authoritative",
                    r"(?:never|not|avoid|no|without)\b.{0,65}"
                    r"(?:invent|add|creat|expand|infer|extra|new|impos|introduc|assum|extend)"
                    r".{0,50}(?:require|obligation|criteria|scope|check|condition)",
                    r"(?:never|cannot|not|no|neither)\b.{0,110}"
                    r"(?:gap.{0,25}unknown|unknown.{0,25}gap)",
                )
                # Check any illustrated object independently of key order or type notation.
                for obj in re.findall(r"\{[^{}]*related_id[^{}]*\}", task):
                    fields = re.findall(r"""['"]?(\w+)['"]?\s*:""", obj)
                    if fields:
                        self.assertCountEqual(fields, ["related_id", "path", "line", "proposal"])
                self.assertRegex(task, r"finish.{0,350}suggestions|suggestions.{0,150}finish")
                self.assertRegex(task, r"related_id.{0,250}proposal|proposal.{0,250}related_id")
                self.assert_topics(task, "path", "line")

    def test_requirement_specific_scope(self):
        for view in ("T04", "T08"):
            with self.subTest(view=view):
                self.audit(view, READ, finish(view))
                prompt = self.prompts[0]
                descriptions = prompt["conditions"]
                guidance = (prompt["task"] + " " + " ".join(descriptions.values())).lower()
                exception = r"unless|explicit|only if|when required|if required|if requested"
                self.assert_topics(guidance, exception)
                if view == "T04":
                    self.assert_topics(descriptions["scope"].lower(), "preflight", "profile",
                                       "target", "den|reject|block|prevent|refus",
                                       "chang|differ|mismatch|alter|switch|unauthor",
                                       "before|prior", "credential")
                    self.assertRegex(guidance, "approv")
                    topics = (("bind|bound|tie",), ("re-?us|replay",))
                else:
                    self.assert_topics(guidance, "summar", "detail", "source|origin",
                                       "value|data", "status", "path|provenance",
                                       "layer|level")
                    topics = (("html",), ("diagnos|message", "specific|exact|wording|precis"))
                clauses = re.split(r"[.!?;]", " ".join(guidance.split()))
                optional = r"optional|suggest|supplement|advisory|unless|only if|if required|if requested"
                for topic in topics:
                    with self.subTest(topic=topic):
                        matches = [c for c in clauses if re.search(topic[0], c)]
                        for clause in matches:
                            self.assertNotRegex(clause, r"\balways\s+require[ds]?\b")
                        self.assertTrue(any(all(re.search(p, c) for p in (*topic, optional))
                                            for c in matches), matches)
