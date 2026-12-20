"""Follow the same settings discovery path as a CLI client."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


def invoke(*args, success=True):
    markers = {"OPENAI_API_KEY": "fake-openai-secret-42", "AZURE_OPENAI_API_KEY": "fake-azure-secret-42"}
    result = subprocess.run(
        [sys.executable, "-B", "-m", "xrefkit", *args],
        cwd=Path(__file__).resolve().parents[1],
        env=dict(os.environ, PYTHONIOENCODING="utf-8", **markers),
        capture_output=True, timeout=20, encoding="utf-8",
    )
    for marker in markers.values():
        assert marker not in result.stdout + result.stderr
    assert result.returncode == (0 if success else 2), result.stderr
    assert "Traceback" not in result.stdout + result.stderr
    return result.stdout


def test_discover_settings_from_cli():
    root = invoke("--help")
    assert "xrefkit help --json" in root
    assert "xrefkit help api" in root
    listing = invoke("help", "--help")
    index = json.loads(invoke("help", "--json"))
    assert index["schema_version"] == 1
    ids = [row["id"] for row in index["topics"]]
    assert len(ids) == len(set(ids))
    assert {"api", "azure", "mcp", "runtime", "discovery", "updates", "omission", "publication"} <= set(ids)
    for row in index["topics"]:
        assert f"xrefkit help {row['id']}" in listing
        command = row["command"].split()
        assert command == ["xrefkit", "help", row["id"], "--json"]
        topic = json.loads(invoke(*command[1:]))
        assert topic["schema_version"] == 1
        assert topic["id"] == row["id"]
        assert topic["title"] == row["title"]
        text = " ".join(invoke(*command[1:-1]).split())
        for field in ("title", "location", "default", "requires", "set", "verify", "reset", "caution"):
            value = topic[field]
            assert isinstance(value, str) and value.strip()
            assert " ".join(value.split()) in text


def test_openai_backend_and_azure_are_distinct():
    api = json.loads(invoke("help", "api", "--json"))
    assert "OPENAI_API_KEY" in api["set"]
    assert "XREFKIT_PM_RUNNER" in api["set"] and "responses" in api["set"]
    assert "XREFKIT_PM_RUNNER" in api["reset"]
    assert "codex" in api["default"].lower()
    azure = invoke("help", "azure")
    for name in ("AZURE_OPENAI_API_KEY", "endpoint", "deployment", "enableLive"):
        assert name in azure


@pytest.mark.parametrize("args", [("unknown-setting", "--json"), ("api", "--invalid-option")])
def test_invalid_settings_request_fails(args):
    invoke("help", *args, success=False)


def test_updates_require_explicit_authority_and_approval():
    topic = json.loads(invoke("help", "updates", "--json"))
    assert "policy" in topic["location"]
    for value in ("False", "None", "拒否"):
        assert value in topic["default"]
    assert "policy['updates'] = True" in topic["set"]
    assert "policy['updates'] = False" in topic["reset"]
    assert "operation_id" in topic["reset"]
    assert "分離" in topic["requires"] and "監視" in topic["requires"]
    assert "人間" in topic["verify"] and "prepare_update_gate" in topic["verify"]


def test_omission_only_for_verified_analysis():
    topic = json.loads(invoke("help", "omission", "--json"))
    assert "policy['omission']" in topic["location"]
    assert "[]" in topic["default"] and "省略しない" in topic["default"]
    assert "analysis" in topic["set"] and "['Graph']" in topic["set"]
    assert "policy['omission'] = []" in topic["reset"]
    for value in ("reusable", "partial", "manifest", "pins"):
        assert value in topic["verify"]


def test_publication_is_a_request_condition():
    topic = json.loads(invoke("help", "publication", "--json"))
    key = "request['knowledge']['publication']"
    assert key in topic["location"]
    assert "False" in topic["default"]
    assert f"{key} = True" in topic["set"]
    assert f"{key} = False" in topic["reset"]
    for value in ("readback", "service_xid", "graph", "document", "service", "index", "published"):
        assert value in topic["verify"]
    assert "人間" in topic["caution"]
