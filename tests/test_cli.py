import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from xrefkit.__main__ import main
from xrefkit.skillmeta import GUARD_CAPABILITY_REF, GUARD_KNOWLEDGE_REF, REQUIRED_OS_CONTRACT, SKILL_RUNTIME_CAPABILITY_REF


class CliTests(unittest.TestCase):
    def _valid_meta_text(self) -> str:
        os_contract = "".join(
            f"  - {key}: `{value}`\n" for key, value in REQUIRED_OS_CONTRACT.items()
        )
        return (
            "# Skill Meta: sample\n\n"
            "- skill_id: `sample_skill`\n"
            "- summary: sample summary\n"
            "- use_when: sample use\n"
            "- input: sample input\n"
            "- output: sample output\n"
            "- maturity: `stable`\n"
            "- execution_mode: `local_default`\n"
            "- guard_policy: `required`\n"
            "- capability_layering: `required`\n"
            "- workflow_protocol: `required`\n"
            "- tuning: sample specialization\n"
            "- role_responsibilities:\n"
            "  - executor: sample execution responsibility\n"
            "- os_contract:\n"
            f"{os_contract}"
            "- constraints: keep observed boundary explicit\n"
            "- skill_doc: `./SKILL.md`\n"
            "- capability_refs:\n"
            f"  - `{SKILL_RUNTIME_CAPABILITY_REF}`\n"
            f"  - `{GUARD_CAPABILITY_REF}`\n"
            "- knowledge_refs:\n"
            f"  - `{GUARD_KNOWLEDGE_REF}`\n"
            "- observation_refs:\n"
            "  - `../../observations/sample.md`\n"
        )

    def _write_valid_skill(self, root: Path) -> Path:
        meta = root / "skills" / "sample" / "meta.md"
        meta.parent.mkdir(parents=True, exist_ok=True)
        meta.write_text(self._valid_meta_text(), encoding="utf-8")
        (meta.parent / "SKILL.md").write_text("# Sample Skill\n", encoding="utf-8")
        return meta

    def _write_completed_skill_run(self, root: Path) -> Path:
        self._write_valid_skill(root)
        out = root / "work" / "sessions" / "run.md"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(
                0,
                main(
                    [
                        "skill",
                        "run",
                        "--root",
                        str(root),
                        "--meta",
                        "skills/sample/meta.md",
                        "--task",
                        "Create a controlled output",
                        "--out",
                        str(out),
                    ]
                ),
            )
            self.assertEqual(
                0,
                main(
                    [
                        "skill",
                        "workitem",
                        "--log",
                        str(out),
                        "--item",
                        "WI-001",
                        "--text",
                        "Implement controlled output",
                        "--completion-criterion",
                        "output is written and validated",
                        "--status",
                        "done",
                        "--role",
                        "sample_skill:executor",
                    ]
                ),
            )
            for artifact_id, kind, target, role in (
                ("OUT-001", "output", "docs/output.md", "sample_skill:executor"),
                ("EVD-001", "evidence", "python tools/run_quality_gate.py xrefkit", "sample_skill:checker"),
            ):
                self.assertEqual(
                    0,
                    main(
                        [
                            "skill",
                            "artifact",
                            "--log",
                            str(out),
                            "--artifact",
                            artifact_id,
                            "--kind",
                            kind,
                            "--target",
                            target,
                            "--item",
                            "WI-001",
                            "--status",
                            "done",
                            "--role",
                            role,
                        ]
                    ),
                )
            for phase, role in (
                ("execution", "sample_skill:executor"),
                ("check", "sample_skill:checker"),
                ("handoff", "sample_skill:handoff_owner"),
            ):
                self.assertEqual(
                    0,
                    main(
                        [
                            "skill",
                            "phase",
                            "--log",
                            str(out),
                            "--phase",
                            phase,
                            "--status",
                            "done",
                            "--role",
                            role,
                        ]
                    ),
                )
        return out

    def _write_second_valid_skill(self, root: Path) -> Path:
        meta = root / "skills" / "receiver" / "meta.md"
        meta.parent.mkdir(parents=True, exist_ok=True)
        meta.write_text(self._valid_meta_text().replace("sample_skill", "receiver_skill"), encoding="utf-8")
        (meta.parent / "SKILL.md").write_text("# Receiver Skill\n", encoding="utf-8")
        return meta

    def test_main_xref_check_json_returns_zero_and_emits_payload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            doc = root / "docs" / "ok.md"
            doc.parent.mkdir(parents=True, exist_ok=True)
            doc.write_text(
                "<!-- xid: A01234567890 -->\n<a id=\"xid-A01234567890\"></a>\n\n# Ok\n",
                encoding="utf-8",
            )

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = main(["xref", "check", "--root", str(root), "--json"])

            payload = json.loads(stdout.getvalue())
            self.assertEqual(0, exit_code)
            self.assertEqual(1, payload["index_size"])
            self.assertEqual([], payload["missing_xid"])
            self.assertEqual([], payload["issues"])

    def test_main_xref_check_text_preserves_mixed_diagnostic_associations(self) -> None:
        def require_unique_keys(pairs):
            fields = {}
            for name, value in pairs:
                if name in fields:
                    raise ValueError(f"duplicate JSON key: {name}")
                fields[name] = value
            return fields

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for relative_path, xid, title, link in (
                ("docs/alpha/first.md", "AAAA11111111", "First", ""),
                ("docs/alpha/second.md", "AAAA11111111", "Second", ""),
                ("docs/beta/third.md", "CCCC33333333", "Third", ""),
                ("docs/beta/fourth.md", "CCCC33333333", "Fourth", ""),
                (
                    "docs/source/red.md",
                    "BBBB22222222",
                    "Red",
                    "[Missing red](../missing/red-target.md#xid-FFFFFFFFFFFF)",
                ),
                (
                    "docs/source/blue.md",
                    "DDDD44444444",
                    "Blue",
                    "[Missing blue](../missing/blue-target.md#xid-EEEEEEEEEEEE)",
                ),
            ):
                doc = root / relative_path
                doc.parent.mkdir(parents=True, exist_ok=True)
                content = f'<!-- xid: {xid} -->\n<a id="xid-{xid}"></a>\n\n# {title}\n'
                if link:
                    content += f"\n{link}\n"
                doc.write_text(content, encoding="utf-8")

            stdout = io.StringIO()
            stderr = io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                exit_code = main(["xref", "check", "--root", str(root)])

            self.assertEqual(1, exit_code)
            self.assertEqual("", stderr.getvalue())
            lines = stdout.getvalue().splitlines()
            self.assertEqual(["index_size: 4", "missing_xid: 0", "issues: 4"], lines[:3])
            self.assertEqual(4, len(lines[3:]))

            diagnostics = []
            prefix = "  - "
            for line in lines[3:]:
                self.assertTrue(line.startswith(prefix), line)
                try:
                    fields = json.loads(line[len(prefix):], object_pairs_hook=require_unique_keys)
                except ValueError as exc:
                    self.fail(f"Invalid diagnostic line {line!r}: {exc}")
                self.assertIsInstance(fields, dict, line)
                self.assertTrue(all(isinstance(value, str) for value in fields.values()), line)
                if fields.get("type") == "duplicate_xid":
                    self.assertEqual({"type", "xid", "path_a", "path_b"}, set(fields), line)
                    paths = tuple(sorted(fields[key].replace("\\", "/") for key in ("path_a", "path_b")))
                    diagnostics.append((fields["type"], fields["xid"], paths))
                elif fields.get("type") == "broken_xref":
                    self.assertEqual({"type", "xid", "from"}, set(fields), line)
                    diagnostics.append((fields["type"], fields["xid"], fields["from"].replace("\\", "/")))
                else:
                    self.fail(f"Unknown diagnostic type: {line!r}")

            self.assertCountEqual(
                [
                    ("duplicate_xid", "AAAA11111111", ("docs/alpha/first.md", "docs/alpha/second.md")),
                    ("duplicate_xid", "CCCC33333333", ("docs/beta/fourth.md", "docs/beta/third.md")),
                    ("broken_xref", "FFFFFFFFFFFF", "docs/source/red.md"),
                    ("broken_xref", "EEEEEEEEEEEE", "docs/source/blue.md"),
                ],
                diagnostics,
            )


    def test_main_xref_show_json_returns_one_for_missing_xid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            doc = root / "docs" / "ok.md"
            doc.parent.mkdir(parents=True, exist_ok=True)
            doc.write_text(
                "<!-- xid: A01234567890 -->\n<a id=\"xid-A01234567890\"></a>\n\n# Ok\n",
                encoding="utf-8",
            )

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = main(["xref", "show", "--root", str(root), "--json", "MISSING12345"])

            payload = json.loads(stdout.getvalue())
            self.assertEqual(1, exit_code)
            self.assertFalse(payload["ok"])
            self.assertEqual("xid_not_found", payload["error"])

    def test_main_skill_check_json_reports_invalid_meta(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            meta = root / "meta.md"
            meta.write_text(
                "# Skill Meta: broken\n\n"
                "- skill_id: `broken_skill`\n"
                "- execution_mode: `local_default`\n",
                encoding="utf-8",
            )

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = main(["skill", "check", "--root", str(root), "--meta", "meta.md", "--json"])

            payload = json.loads(stdout.getvalue())
            self.assertEqual(1, exit_code)
            self.assertEqual(1, len(payload))
            self.assertFalse(payload[0]["ok"])
            self.assertIn("missing skill_doc", payload[0]["errors"])

    def test_main_skill_check_draft_level_accepts_minimum_meta(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            meta = root / "meta.md"
            meta.write_text(
                "# Skill Meta: draft\n\n"
                "- skill_id: `draft_skill`\n"
                "- summary: draft summary\n"
                "- use_when: early use hypothesis\n"
                "- input: rough input\n"
                "- output: rough output\n"
                "- skill_doc: `./SKILL.md`\n"
                "- maturity: `draft`\n",
                encoding="utf-8",
            )

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = main(
                    ["skill", "check", "--root", str(root), "--meta", "meta.md", "--level", "draft", "--json"]
                )

            payload = json.loads(stdout.getvalue())
            self.assertEqual(0, exit_code)
            self.assertTrue(payload[0]["ok"])
            self.assertEqual("draft", payload[0]["checked_level"])

    def test_main_skill_merge_plan_json_reports_adopt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "work" / "imports" / "legacy"
            source.mkdir(parents=True)
            (source / "meta.md").write_text(
                "# Legacy Meta\n\n"
                "- skill_id: `legacy_skill`\n"
                "- summary: old skill\n"
                "- use_when: old use\n"
                "- input: old input\n"
                "- output: old output\n"
                "- skill_doc: `./SKILL.md`\n"
                "- maturity: `draft`\n",
                encoding="utf-8",
            )
            (source / "SKILL.md").write_text("# Legacy\n", encoding="utf-8")

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = main(
                    [
                        "skill",
                        "merge-plan",
                        "--root",
                        str(root),
                        "--source",
                        "work/imports/legacy",
                        "--json",
                    ]
                )

            payload = json.loads(stdout.getvalue())
            self.assertEqual(0, exit_code)
            self.assertEqual("legacy_skill", payload["identity"]["source_skill_id"])
            self.assertEqual("adopt", payload["classification"]["proposed"])

    def test_main_skill_run_writes_runtime_log(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_valid_skill(root)
            out = root / "work" / "sessions" / "run.md"

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = main(
                    [
                        "skill",
                        "run",
                        "--root",
                        str(root),
                        "--meta",
                        "skills/sample/meta.md",
                        "--task",
                        "Create a controlled output",
                        "--out",
                        str(out),
                        "--json",
                    ]
                )

            payload = json.loads(stdout.getvalue())
            self.assertEqual(0, exit_code)
            self.assertTrue(payload["ok"])
            self.assertTrue(str(payload["skill_doc"]).endswith("SKILL.md"))
            self.assertEqual("sample_skill:executor", payload["assigned_roles"]["executor"])
            self.assertEqual("sample_skill:checker", payload["assigned_roles"]["checker"])
            self.assertTrue(out.exists())
            text = out.read_text(encoding="utf-8")
            self.assertIn("## Skill Load Gate", text)
            self.assertIn("## Runtime Role Assignment", text)
            self.assertIn("## Workflow Runtime Binding", text)
            runtime_role_assignment = text.split("## Runtime Role Assignment", 1)[1].split("## Role Responsibilities", 1)[0]
            self.assertNotIn("- capability: ", runtime_role_assignment)
            self.assertNotIn("- tuning: ", runtime_role_assignment)
            self.assertNotIn("- responsibility: ", runtime_role_assignment)
            self.assertIn("- owner: `workflow_protocol`", text)
            self.assertIn("- contract_xid: `8D50A972BA9F`", text)
            self.assertIn("- source: `legacy_meta_compatibility`", text)
            self.assertIn("- instruction_basis: `run.task`", text)
            self.assertIn("- capability_layering: `required`", text)
            self.assertIn("- workflow_protocol: `required`", text)
            self.assertIn("- tuning: `sample specialization`", text)
            self.assertIn("## Role Responsibilities", text)
            self.assertIn("- executor: `sample execution responsibility`", text)
            self.assertIn("## Workflow Protocol", text)
            self.assertIn("- checker: `protocol-owned deterministic workflow-progression verification via xrefkit skill verify`", text)
            self.assertIn("- quality_reviewer: `protocol-owned output-content acceptance when the quality gate is required`", text)
            self.assertIn("- handoff_owner: `protocol-owned explicit handoff progression`", text)
            self.assertIn(f"- `{SKILL_RUNTIME_CAPABILITY_REF}`", text)
            self.assertIn("## Worklist", text)
            self.assertIn("## Concrete Work Items", text)
            self.assertIn("## Runtime Artifacts", text)
            self.assertIn("## Execution Role", text)
            self.assertIn("## Check Role", text)
            self.assertIn("## Closure Gate", text)
            self.assertIn("Create a controlled output", text)
            self.assertIn("- maturity: `stable`", text)
            self.assertIn("## Startup Inputs", text)
            self.assertIn("- none", text)

    def test_main_skill_run_rejects_unclosed_handoff_source_log(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_valid_skill(root)
            self._write_second_valid_skill(root)
            source = root / "work" / "sessions" / "source.md"
            out = root / "work" / "sessions" / "receiver.md"

            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    0,
                    main(
                        [
                            "skill",
                            "run",
                            "--root",
                            str(root),
                            "--meta",
                            "skills/sample/meta.md",
                            "--task",
                            "Produce a source handoff",
                            "--out",
                            str(source),
                        ]
                    ),
                )

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = main(
                    [
                        "skill",
                        "run",
                        "--root",
                        str(root),
                        "--meta",
                        "skills/receiver/meta.md",
                        "--task",
                        "Consume the handoff",
                        "--out",
                        str(out),
                        "--handoff-source-log",
                        str(source),
                        "--json",
                    ]
                )

            payload = json.loads(stdout.getvalue())
            self.assertEqual(1, exit_code)
            self.assertFalse(payload["ok"])
            self.assertIn("handoff source log must have Closure Gate done or escalated before startup", payload["errors"][0])

    def test_main_skill_run_accepts_closed_handoff_source_log(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = self._write_completed_skill_run(root)
            self._write_second_valid_skill(root)
            out = root / "work" / "sessions" / "receiver.md"

            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(0, main(["skill", "close", "--log", str(source)]))

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = main(
                    [
                        "skill",
                        "run",
                        "--root",
                        str(root),
                        "--meta",
                        "skills/receiver/meta.md",
                        "--task",
                        "Consume the closed handoff",
                        "--out",
                        str(out),
                        "--handoff-source-log",
                        str(source),
                        "--json",
                    ]
                )

            payload = json.loads(stdout.getvalue())
            self.assertEqual(0, exit_code)
            self.assertTrue(payload["ok"])
            self.assertEqual(1, len(payload["handoff_sources"]))
            text = out.read_text(encoding="utf-8")
            self.assertIn("## Startup Inputs", text)
            self.assertIn("source_log: `work/sessions/run.md`", text)
            self.assertIn("closure=`done`", text)

    def test_main_skill_run_rejects_invalid_meta(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            meta = root / "skills" / "sample" / "meta.md"
            meta.parent.mkdir(parents=True, exist_ok=True)
            meta.write_text(
                "# Skill Meta: broken\n\n"
                "- skill_id: `broken_skill`\n"
                "- execution_mode: `local_default`\n",
                encoding="utf-8",
            )
            out = root / "work" / "sessions" / "run.md"

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = main(
                    [
                        "skill",
                        "run",
                        "--root",
                        str(root),
                        "--meta",
                        "skills/sample/meta.md",
                        "--task",
                        "Create a controlled output",
                        "--out",
                        str(out),
                        "--json",
                    ]
                )

            payload = json.loads(stdout.getvalue())
            self.assertEqual(1, exit_code)
            self.assertFalse(payload["ok"])
            self.assertFalse(out.exists())
            self.assertIn("missing skill_doc", payload["errors"])

    def test_main_skill_run_rejects_draft_skill(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            meta = root / "skills" / "sample" / "meta.md"
            meta.parent.mkdir(parents=True, exist_ok=True)
            meta.write_text(
                "# Skill Meta: draft\n\n"
                "- skill_id: `draft_skill`\n"
                "- summary: draft summary\n"
                "- use_when: early use hypothesis\n"
                "- input: rough input\n"
                "- output: rough output\n"
                "- skill_doc: `./SKILL.md`\n"
                "- maturity: `draft`\n",
                encoding="utf-8",
            )
            (meta.parent / "SKILL.md").write_text("# Draft Skill\n", encoding="utf-8")
            out = root / "work" / "sessions" / "run.md"

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = main(
                    [
                        "skill",
                        "run",
                        "--root",
                        str(root),
                        "--meta",
                        "skills/sample/meta.md",
                        "--task",
                        "Try a draft skill",
                        "--out",
                        str(out),
                        "--json",
                    ]
                )

            payload = json.loads(stdout.getvalue())
            self.assertEqual(1, exit_code)
            self.assertFalse(payload["ok"])
            self.assertIn("draft skills are not load-ready", payload["errors"][0])

    def test_main_skill_run_rejects_trial_skill_without_runtime_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            meta = root / "skills" / "sample" / "meta.md"
            meta.parent.mkdir(parents=True, exist_ok=True)
            meta.write_text(
                "# Skill Meta: trial\n\n"
                "- skill_id: `trial_skill`\n"
                "- summary: trial summary\n"
                "- use_when: observed use hypothesis\n"
                "- input: observed input hypothesis\n"
                "- output: observed output hypothesis\n"
                "- skill_doc: `./SKILL.md`\n"
                "- maturity: `trial`\n",
                encoding="utf-8",
            )
            (meta.parent / "SKILL.md").write_text("# Trial Skill\n", encoding="utf-8")
            out = root / "work" / "sessions" / "run.md"

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = main(
                    [
                        "skill",
                        "run",
                        "--root",
                        str(root),
                        "--meta",
                        "skills/sample/meta.md",
                        "--task",
                        "Observe a trial skill",
                        "--out",
                        str(out),
                        "--json",
                    ]
                )

            payload = json.loads(stdout.getvalue())
            self.assertEqual(1, exit_code)
            self.assertFalse(payload["ok"])
            self.assertIn("missing or invalid capability_layering", payload["errors"])
            self.assertIn("missing or invalid workflow_protocol", payload["errors"])
            self.assertIn("missing tuning", payload["errors"])
            self.assertTrue(
                any("missing responsibility" in error for error in payload["errors"])
            )

    def test_main_skill_phase_updates_runtime_log(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_valid_skill(root)
            out = root / "work" / "sessions" / "run.md"

            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    0,
                    main(
                        [
                            "skill",
                            "run",
                            "--root",
                            str(root),
                            "--meta",
                            "skills/sample/meta.md",
                            "--task",
                            "Create a controlled output",
                            "--out",
                            str(out),
                        ]
                    ),
                )

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = main(
                    [
                        "skill",
                        "phase",
                        "--log",
                        str(out),
                        "--phase",
                        "execution",
                        "--status",
                        "done",
                        "--role",
                        "sample_skill:executor",
                        "--note",
                        "executor completed work items",
                        "--json",
                    ]
                )

            payload = json.loads(stdout.getvalue())
            self.assertEqual(0, exit_code)
            self.assertTrue(payload["ok"])
            text = out.read_text(encoding="utf-8")
            self.assertIn("- [x] Execution:", text)
            self.assertIn("## Execution Role\n\n- status: `done`", text)
            self.assertIn("`execution` -> `done` role=`sample_skill:executor`: executor completed work items", text)

    def test_main_skill_phase_rejects_wrong_runtime_role(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_valid_skill(root)
            out = root / "work" / "sessions" / "run.md"

            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    0,
                    main(
                        [
                            "skill",
                            "run",
                            "--root",
                            str(root),
                            "--meta",
                            "skills/sample/meta.md",
                            "--task",
                            "Create a controlled output",
                            "--out",
                            str(out),
                        ]
                    ),
                )

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = main(
                    [
                        "skill",
                        "phase",
                        "--log",
                        str(out),
                        "--phase",
                        "check",
                        "--status",
                        "done",
                        "--role",
                        "sample_skill:executor",
                        "--json",
                    ]
                )

            payload = json.loads(stdout.getvalue())
            self.assertEqual(1, exit_code)
            self.assertFalse(payload["ok"])
            self.assertIn("check phase requires role sample_skill:checker", payload["errors"][0])

    def test_main_skill_run_rejects_missing_skill_doc_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            meta = root / "skills" / "sample" / "meta.md"
            meta.parent.mkdir(parents=True, exist_ok=True)
            meta.write_text(self._valid_meta_text(), encoding="utf-8")
            out = root / "work" / "sessions" / "run.md"

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = main(
                    [
                        "skill",
                        "run",
                        "--root",
                        str(root),
                        "--meta",
                        "skills/sample/meta.md",
                        "--task",
                        "Create a controlled output",
                        "--out",
                        str(out),
                        "--json",
                    ]
                )

            payload = json.loads(stdout.getvalue())
            self.assertEqual(1, exit_code)
            self.assertFalse(payload["ok"])
            self.assertFalse(out.exists())
            self.assertIn("skill_doc not found", payload["errors"][0])

    def test_main_skill_phase_rejects_missing_log(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.md"

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = main(
                    [
                        "skill",
                        "phase",
                        "--log",
                        str(missing),
                        "--phase",
                        "execution",
                        "--status",
                        "done",
                        "--json",
                    ]
                )

            payload = json.loads(stdout.getvalue())
            self.assertEqual(1, exit_code)
            self.assertFalse(payload["ok"])
            self.assertIn("log not found", payload["errors"][0])

    def test_main_skill_workitem_adds_and_updates_concrete_item(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_valid_skill(root)
            out = root / "work" / "sessions" / "run.md"

            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    0,
                    main(
                        [
                            "skill",
                            "run",
                            "--root",
                            str(root),
                            "--meta",
                            "skills/sample/meta.md",
                            "--task",
                            "Create a controlled output",
                            "--out",
                            str(out),
                        ]
                    ),
                )

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = main(
                    [
                        "skill",
                        "workitem",
                        "--log",
                        str(out),
                        "--item",
                        "WI-001",
                        "--text",
                        "Implement controlled output",
                        "--completion-criterion",
                        "output is written and validated",
                        "--status",
                        "in_progress",
                        "--role",
                        "sample_skill:executor",
                        "--json",
                    ]
                )

            payload = json.loads(stdout.getvalue())
            self.assertEqual(0, exit_code)
            self.assertTrue(payload["ok"])
            self.assertEqual("WI-001", payload["work_items"][0]["item_id"])

            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    0,
                    main(
                        [
                            "skill",
                            "workitem",
                            "--log",
                            str(out),
                            "--item",
                            "WI-001",
                            "--status",
                            "done",
                            "--completion-criterion",
                            "output is written and validated",
                            "--role",
                            "sample_skill:executor",
                        ]
                    ),
                )

            text = out.read_text(encoding="utf-8")
            self.assertIn("WI-001 status=`done` role=`sample_skill:executor` criterion=`output is written and validated`", text)

    def test_main_skill_close_rejects_pending_concrete_work_item(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_valid_skill(root)
            out = root / "work" / "sessions" / "run.md"

            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    0,
                    main(
                        [
                            "skill",
                            "run",
                            "--root",
                            str(root),
                            "--meta",
                            "skills/sample/meta.md",
                            "--task",
                            "Create a controlled output",
                            "--out",
                            str(out),
                        ]
                    ),
                )
                self.assertEqual(
                    0,
                    main(
                        [
                            "skill",
                            "workitem",
                            "--log",
                            str(out),
                            "--item",
                            "WI-001",
                        "--text",
                        "Implement controlled output",
                        "--completion-criterion",
                        "output is written and validated",
                        "--status",
                            "pending",
                            "--role",
                            "sample_skill:executor",
                        ]
                    ),
                )
                phase_roles = {
                    "execution": "sample_skill:executor",
                    "check": "sample_skill:checker",
                    "handoff": "sample_skill:handoff_owner",
                }
                for phase, role in phase_roles.items():
                    self.assertEqual(
                        0,
                        main(
                            [
                                "skill",
                                "phase",
                                "--log",
                                str(out),
                                "--phase",
                                phase,
                                "--status",
                                "done",
                                "--role",
                                role,
                            ]
                        ),
                    )

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = main(["skill", "close", "--log", str(out), "--json"])

            payload = json.loads(stdout.getvalue())
            self.assertEqual(1, exit_code)
            self.assertFalse(payload["ok"])
            self.assertTrue(
                any("work item WI-001 must be done or escalated" in error for error in payload["errors"])
            )

    def test_main_skill_artifact_adds_structured_artifact(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_valid_skill(root)
            out = root / "work" / "sessions" / "run.md"

            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    0,
                    main(
                        [
                            "skill",
                            "run",
                            "--root",
                            str(root),
                            "--meta",
                            "skills/sample/meta.md",
                            "--task",
                            "Create a controlled output",
                            "--out",
                            str(out),
                        ]
                    ),
                )

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = main(
                    [
                        "skill",
                        "artifact",
                        "--log",
                        str(out),
                        "--artifact",
                        "OUT-001",
                        "--kind",
                        "output",
                        "--target",
                        "docs/output.md",
                        "--item",
                        "WI-001",
                        "--status",
                        "done",
                        "--role",
                        "sample_skill:executor",
                        "--note",
                        "created output document",
                        "--json",
                    ]
                )

            payload = json.loads(stdout.getvalue())
            self.assertEqual(0, exit_code)
            self.assertTrue(payload["ok"])
            self.assertEqual("OUT-001", payload["artifacts"][0]["artifact_id"])
            text = out.read_text(encoding="utf-8")
            self.assertIn("- [x] OUT-001 kind=`output` status=`done` role=`sample_skill:executor` target=`docs/output.md` item=`WI-001`: created output document", text)

    def test_main_skill_run_records_xid_only_domain_knowledge_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            meta = root / "skills" / "sample" / "meta.md"
            self._write_valid_skill(root)
            meta.write_text(
                meta.read_text(encoding="utf-8")
                + "- knowledge_inputs:\n"
                + "  - name=target_service_structure; accepts=service-map,database-schema; required; purpose=design-context\n",
                encoding="utf-8",
            )
            catalog = root / "domain_catalog.json"
            catalog.write_text(
                json.dumps(
                    {
                        "entries": [
                            {
                                "xid": "LOCAL-SERVICE-MAP-001",
                                "kind": "service-map",
                                "title": "Target service structure",
                                "summary": "Non-standard runtime composition and module boundaries",
                                "tags": ["structure", "custom-framework"],
                                "content_hash": "sha256-service-map",
                                "last_verified": "2026-07-04",
                                "validity_conditions": "Reuse until module boundaries change",
                            },
                            {
                                "xid": "LOCAL-DB-SCHEMA-001",
                                "kind": "database-schema",
                                "title": "Database schema overview",
                                "summary": "Tables and state columns",
                            },
                        ]
                    }
                ),
                encoding="utf-8",
            )
            out = root / "work" / "sessions" / "run.md"

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = main(
                    [
                        "skill",
                        "run",
                        "--root",
                        str(root),
                        "--meta",
                        "skills/sample/meta.md",
                        "--task",
                        "Design a non-standard brownfield service",
                        "--domain-knowledge-catalog",
                        str(catalog),
                        "--knowledge-input",
                        "target_service_structure=LOCAL-SERVICE-MAP-001,LOCAL-DB-SCHEMA-001",
                        "--out",
                        str(out),
                        "--json",
                    ]
                )

            payload = json.loads(stdout.getvalue())
            self.assertEqual(0, exit_code)
            self.assertTrue(payload["ok"])
            self.assertEqual(
                ["LOCAL-SERVICE-MAP-001", "LOCAL-DB-SCHEMA-001"],
                payload["domain_knowledge"]["selected"]["target_service_structure"],
            )
            self.assertEqual(
                "sha256-service-map",
                payload["domain_knowledge"]["available"][0]["content_hash"],
            )
            text = out.read_text(encoding="utf-8")
            self.assertIn("## Domain Knowledge Inputs", text)
            self.assertIn("- log_format: `compact_v1`", text)
            self.assertIn("- operating_contract_xid: `B7A2C94F0E61`", text)
            self.assertIn(
                "### Selected Knowledge Inputs\n\n- target_service_structure:\n"
                "  - `LOCAL-SERVICE-MAP-001`\n  - `LOCAL-DB-SCHEMA-001`",
                text,
            )
            self.assertIn("- xid: `LOCAL-SERVICE-MAP-001`", text)
            self.assertIn("content_hash: `sha256-service-map`", text)
            self.assertIn("last_verified: `2026-07-04`", text)
            self.assertIn("validity_conditions: Reuse until module boundaries change", text)
            self.assertIn("- target_service_structure:", text)
            self.assertIn("  - `LOCAL-DB-SCHEMA-001`", text)
            self.assertNotIn(str(catalog), text)

    def test_main_skill_run_rejects_selected_domain_xid_not_in_catalog(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_valid_skill(root)
            catalog = root / "domain_catalog.json"
            catalog.write_text(
                json.dumps({"entries": [{"xid": "LOCAL-SERVICE-MAP-001", "kind": "service-map"}]}),
                encoding="utf-8",
            )

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = main(
                    [
                        "skill",
                        "run",
                        "--root",
                        str(root),
                        "--meta",
                        "skills/sample/meta.md",
                        "--task",
                        "Design a non-standard brownfield service",
                        "--domain-knowledge-catalog",
                        str(catalog),
                        "--knowledge-input",
                        "target_service_structure=LOCAL-MISSING-001",
                        "--json",
                    ]
                )

            payload = json.loads(stdout.getvalue())
            self.assertEqual(1, exit_code)
            self.assertFalse(payload["ok"])
            self.assertIn(
                "knowledge input target_service_structure references XID not in catalog: LOCAL-MISSING-001",
                payload["errors"],
            )

    def test_main_skill_close_rejects_missing_runtime_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_valid_skill(root)
            out = root / "work" / "sessions" / "run.md"

            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    0,
                    main(
                        [
                            "skill",
                            "run",
                            "--root",
                            str(root),
                            "--meta",
                            "skills/sample/meta.md",
                            "--task",
                            "Create a controlled output",
                            "--out",
                            str(out),
                        ]
                    ),
                )
                self.assertEqual(
                    0,
                    main(
                        [
                            "skill",
                            "workitem",
                            "--log",
                            str(out),
                            "--item",
                            "WI-001",
                        "--text",
                        "Implement controlled output",
                        "--completion-criterion",
                        "output is written and validated",
                        "--status",
                            "done",
                            "--role",
                            "sample_skill:executor",
                        ]
                    ),
                )
                phase_roles = {
                    "execution": "sample_skill:executor",
                    "check": "sample_skill:checker",
                    "handoff": "sample_skill:handoff_owner",
                }
                for phase, role in phase_roles.items():
                    self.assertEqual(
                        0,
                        main(
                            [
                                "skill",
                                "phase",
                                "--log",
                                str(out),
                                "--phase",
                                phase,
                                "--status",
                                "done",
                                "--role",
                                role,
                            ]
                        ),
                    )

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = main(["skill", "close", "--log", str(out), "--json"])

            payload = json.loads(stdout.getvalue())
            self.assertEqual(1, exit_code)
            self.assertFalse(payload["ok"])
            self.assertIn("at least one output artifact is required before closure", payload["errors"])
            self.assertIn("at least one evidence artifact is required before closure", payload["errors"])

    def test_main_skill_close_rejects_incomplete_runtime_log(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_valid_skill(root)
            out = root / "work" / "sessions" / "run.md"

            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    0,
                    main(
                        [
                            "skill",
                            "run",
                            "--root",
                            str(root),
                            "--meta",
                            "skills/sample/meta.md",
                            "--task",
                            "Create a controlled output",
                            "--out",
                            str(out),
                        ]
                    ),
                )

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = main(["skill", "close", "--log", str(out), "--json"])

            payload = json.loads(stdout.getvalue())
            self.assertEqual(1, exit_code)
            self.assertFalse(payload["ok"])
            self.assertIn("Execution Role must be done or escalated", payload["errors"][0])

    def test_main_skill_close_rejects_unresolved_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = self._write_completed_skill_run(Path(tmp))

            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    0,
                    main(
                        [
                            "skill",
                            "concern",
                            "--log",
                            str(out),
                            "--concern",
                            "UNK-001",
                            "--kind",
                            "unknown",
                            "--status",
                            "open",
                            "--text",
                            "Source boundary is not confirmed",
                            "--role",
                            "sample_skill:checker",
                        ]
                    ),
                )

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = main(["skill", "close", "--log", str(out), "--json"])

            payload = json.loads(stdout.getvalue())
            self.assertEqual(1, exit_code)
            self.assertFalse(payload["ok"])
            self.assertIn("unresolved unknowns block closure: UNK-001", payload["errors"])
            self.assertEqual("failed", payload["closure_checks"]["unknown"])

    def test_main_skill_close_allows_escalated_risk(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = self._write_completed_skill_run(Path(tmp))

            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    0,
                    main(
                        [
                            "skill",
                            "concern",
                            "--log",
                            str(out),
                            "--concern",
                            "RSK-001",
                            "--kind",
                            "risk",
                            "--status",
                            "escalated",
                            "--text",
                            "Residual schedule risk needs owner acceptance",
                            "--role",
                            "sample_skill:checker",
                        ]
                    ),
                )

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = main(["skill", "close", "--log", str(out), "--json"])

            payload = json.loads(stdout.getvalue())
            self.assertEqual(0, exit_code)
            self.assertTrue(payload["ok"])
            self.assertEqual("passed", payload["closure_checks"]["risk"])
            self.assertEqual("RSK-001", payload["closure_checks"]["escalated_risks"])

    def test_main_skill_close_rejects_unlinked_non_trivial_judgment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = self._write_completed_skill_run(Path(tmp))

            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    0,
                    main(
                        [
                            "skill",
                            "concern",
                            "--log",
                            str(out),
                            "--concern",
                            "JDG-001",
                            "--kind",
                            "judgment",
                            "--status",
                            "resolved",
                            "--judgment",
                            "non_trivial",
                            "--text",
                            "Chose a minimal runtime register instead of broad schema redesign",
                            "--role",
                            "sample_skill:checker",
                        ]
                    ),
                )

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = main(["skill", "close", "--log", str(out), "--json"])

            payload = json.loads(stdout.getvalue())
            self.assertEqual(1, exit_code)
            self.assertFalse(payload["ok"])
            self.assertIn(
                "non-trivial judgments require a judgment artifact or work/judgments/ reference before closure: JDG-001",
                payload["errors"],
            )
            self.assertEqual("failed", payload["closure_checks"]["judgment"])

    def test_main_skill_close_records_unknown_risk_judgment_checks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = self._write_completed_skill_run(Path(tmp))

            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    0,
                    main(
                        [
                            "skill",
                            "concern",
                            "--log",
                            str(out),
                            "--concern",
                            "UNK-001",
                            "--kind",
                            "unknown",
                            "--status",
                            "resolved",
                            "--text",
                            "Source boundary confirmed",
                            "--role",
                            "sample_skill:checker",
                        ]
                    ),
                )
                self.assertEqual(
                    0,
                    main(
                        [
                            "skill",
                            "concern",
                            "--log",
                            str(out),
                            "--concern",
                            "JDG-001",
                            "--kind",
                            "judgment",
                            "--status",
                            "resolved",
                            "--judgment",
                            "non_trivial",
                            "--target",
                            "work/judgments/JDG-001.md",
                            "--text",
                            "Chose the closure linkage rule",
                            "--role",
                            "sample_skill:checker",
                        ]
                    ),
                )

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = main(["skill", "close", "--log", str(out), "--json"])

            payload = json.loads(stdout.getvalue())
            self.assertEqual(0, exit_code)
            self.assertTrue(payload["ok"])
            self.assertEqual(
                {
                    "unknown": "passed",
                    "risk": "passed",
                    "judgment": "passed",
                    "open_unknowns": "-",
                    "open_risks": "-",
                    "escalated_risks": "-",
                    "open_judgments": "-",
                    "non_trivial_judgments": "JDG-001",
                    "judgment_reference": "present",
                },
                payload["closure_checks"],
            )
            text = out.read_text(encoding="utf-8")
            self.assertIn("### Closure Checks", text)
            self.assertIn("- unknown: `passed` open=`-`", text)
            self.assertIn("- judgment: `passed` open=`-` non_trivial=`JDG-001` reference=`present`", text)

    def test_main_skill_close_accepts_completed_runtime_log(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_valid_skill(root)
            out = root / "work" / "sessions" / "run.md"

            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    0,
                    main(
                        [
                            "skill",
                            "run",
                            "--root",
                            str(root),
                            "--meta",
                            "skills/sample/meta.md",
                            "--task",
                            "Create a controlled output",
                            "--out",
                            str(out),
                        ]
                    ),
                )
                phase_roles = {
                    "execution": "sample_skill:executor",
                    "check": "sample_skill:checker",
                    "handoff": "sample_skill:handoff_owner",
                }
                self.assertEqual(
                    0,
                    main(
                        [
                            "skill",
                            "workitem",
                            "--log",
                            str(out),
                            "--item",
                            "WI-001",
                        "--text",
                        "Implement controlled output",
                        "--completion-criterion",
                        "output is written and validated",
                        "--status",
                            "done",
                            "--role",
                            "sample_skill:executor",
                        ]
                    ),
                )
                for artifact_id, kind, target, role in (
                    ("OUT-001", "output", "docs/output.md", "sample_skill:executor"),
                    ("EVD-001", "evidence", "python tools/run_quality_gate.py xrefkit", "sample_skill:checker"),
                ):
                    self.assertEqual(
                        0,
                        main(
                            [
                                "skill",
                                "artifact",
                                "--log",
                                str(out),
                                "--artifact",
                                artifact_id,
                                "--kind",
                                kind,
                                "--target",
                                target,
                                "--item",
                                "WI-001",
                                "--status",
                                "done",
                                "--role",
                                role,
                            ]
                        ),
                    )
                for phase, role in phase_roles.items():
                    self.assertEqual(
                        0,
                        main(
                            [
                                "skill",
                                "phase",
                                "--log",
                                str(out),
                                "--phase",
                                phase,
                                "--status",
                                "done",
                                "--role",
                                role,
                            ]
                        ),
                    )

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = main(
                    [
                        "skill",
                        "close",
                        "--log",
                        str(out),
                        "--note",
                        "closure gate accepted completed run",
                        "--json",
                    ]
                )

            payload = json.loads(stdout.getvalue())
            self.assertEqual(0, exit_code)
            self.assertTrue(payload["ok"])
            text = out.read_text(encoding="utf-8")
            self.assertIn("- [x] Closure:", text)
            self.assertIn("## Closure Gate\n\n- status: `done`", text)
            self.assertIn("`closure` -> `done` role=`closure_gate`: closure gate accepted completed run", text)

    def test_skill_import_invalid_batch_input_returns_safe_json_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            source = Path(tmp) / "not-a-batch"
            source.mkdir()

            stdout = io.StringIO()
            stderr = io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                exit_code = main(
                    [
                        "skill",
                        "import",
                        str(source),
                        "--root",
                        str(root),
                        "--batch",
                        "--json",
                    ]
                )

            payload = json.loads(stdout.getvalue())
            self.assertEqual(2, exit_code)
            self.assertFalse(payload["ok"])
            self.assertEqual("invalid_input", payload["error"]["code"])
            self.assertEqual("batch source root must contain a skills/ directory", payload["error"]["message"])
            self.assertNotIn(str(root), stdout.getvalue())
            self.assertNotIn(str(source), stdout.getvalue())
            self.assertEqual("", stderr.getvalue())

    def test_skill_import_missing_document_returns_safe_text_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            source = Path(tmp) / "empty-skill"
            source.mkdir()

            stdout = io.StringIO()
            stderr = io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                exit_code = main(
                    [
                        "skill",
                        "import",
                        str(source),
                        "--root",
                        str(root),
                        "--skill-id",
                        "legacy_review",
                    ]
                )

            self.assertEqual(2, exit_code)
            self.assertEqual("", stdout.getvalue())
            self.assertIn("could not find SKILL.md or README.md in the source Skill directory", stderr.getvalue())
            self.assertNotIn(str(root), stderr.getvalue())
            self.assertNotIn(str(source), stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
