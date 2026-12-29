"""Offline tests for the environment passed to Brownfield workers."""

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import pm_publication


ALLOWED = (
    "SYSTEMROOT WINDIR COMSPEC PATH PATHEXT TEMP TMP LOCALAPPDATA APPDATA "
    "USERPROFILE HOMEDRIVE HOMEPATH PROGRAMFILES PROGRAMDATA NUMBER_OF_PROCESSORS "
    "PROCESSOR_ARCHITECTURE OS USERNAME"
).split()
EXCLUDED = {
    "gH_ToKeN": "fake-gh",
    "GitHub_Enterprise_Token": "fake-github",
    "aWs_Secret_Access_Key": "fake-aws",
    "OpenAI_Api_Key": "fake-api",
    "CUSTOM_SIGNING_SECRET": "fake-signing",
    "DEPLOY_ALIAS": "fake-gh",
    "GH_CONFIG_DIR": "private-config",
    "PYTHONPATH": "extra-modules",
    "PATH_BACKUP": "other-path",
    "UNRELATED": "ordinary",
}


class PublisherBoundaryTests(unittest.TestCase):
    def test_only_windows_allowlist_survives(self):
        expected = {key: f"Value-{key}" for key in ALLOWED}
        source = {key.title(): value for key, value in expected.items()} | EXCLUDED
        original = source.copy()
        result = pm_publication.worker_environment(source)
        self.assertIsInstance(result, dict)
        self.assertEqual(len(result), len(expected))
        self.assertEqual({key.upper(): value for key, value in result.items()}, expected)
        self.assertEqual(source, original)

    def test_fresh_dict_even_when_nothing_is_filtered(self):
        for source in ({}, {"PATH": "bin"}):
            with self.subTest(source=source):
                result = pm_publication.worker_environment(source)
                self.assertIsInstance(result, dict)
                self.assertEqual(result, source)
                self.assertIsNot(result, source)
                self.assertIsNot(result, pm_publication.worker_environment(source))

    def test_invalid_entries_rejected_even_for_excluded_names(self):
        for source in (
            {1: "value"}, {"TEMP": None}, {"OTHER": 42},
            {"Path": "one", "pATH": "two"}, {"alias": "same", "ALIAS": "same"},
        ):
            with self.subTest(source=source), self.assertRaises(ValueError):
                pm_publication.worker_environment(source)

    @patch("subprocess.run")
    def test_role_receives_only_trusted_arguments_and_filtered_environment(self, run):
        args = [
            "--codex", "C:/Program Files/Codex/codex.exe", "--repo", "C:/repo",
            "--revision", "a" * 40, "--role", "test-author", "--write", "tests/test_x.py",
            "--prompt-file", "C:/task notes.md", "--output", "C:/candidate",
        ]
        script = Path(pm_publication.__file__).resolve().with_name("brownfield_codex_role.py")
        command = [sys.executable, str(script), *args]
        allowed = {"SYSTEMROOT": "C:/Windows", "PATH": "C:/bin", "TEMP": "C:/temp"}
        with patch.dict(os.environ, allowed | EXCLUDED, clear=True):
            parent = dict(os.environ)
            pm_publication.run_role(args)
            run.assert_called_once()
            call = run.call_args
            self.assertEqual(list(map(os.fspath, call.args[0])), command)
            self.assertIs(call.kwargs["check"], True)
            self.assertFalse(call.kwargs.get("shell", False))
            self.assertEqual(call.kwargs["env"], allowed)
            self.assertEqual(dict(os.environ), parent)
