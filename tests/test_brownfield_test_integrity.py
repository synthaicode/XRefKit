import pytest

from tools import brownfield_test_integrity as integrity


@pytest.mark.parametrize("filename", [
    "tests/test_xref.py",
    "packages/review/evaluation/cases/basic/expected.yaml",
    "skills/csharp_review/references/eval/score_findings.py",
    "project/unit/ExampleTests.cs",
    "sitecustomize.py",
    "pypi/package/pyproject.toml",
    "tools/brownfield_codex_role.py",
    ".github/workflows/brownfield-test-integrity.yml",
])
def test_protects_test_inputs_and_controls(filename):
    assert integrity.protected(filename)


def test_product_code_eligible_without_test_approval():
    assert not integrity.protected("xrefkit/xref.py")


def test_renamed_test_still_exposes_original_path():
    paths = integrity.changed_paths([[{
        "filename": "docs/xref.py",
        "previous_filename": "tests/test_xref.py",
        "status": "renamed",
    }]], 1)
    assert any(map(integrity.protected, paths))


def test_incomplete_pr_file_metadata_blocks():
    with pytest.raises(integrity.Rejection, match="incomplete"):
        integrity.changed_paths([[]], 1)


def test_approval_binds_pr_number_base_and_head(monkeypatch):
    import base64
    import json

    record = {"number": 19, "base": "a" * 40, "head": "b" * 40}
    contents = base64.b64encode(json.dumps({"approvals": [record]}).encode()).decode()
    event = {"number": 19, "base": {"sha": "a" * 40}, "head": {"sha": "b" * 40}}

    def api(endpoint, *, optional=False):
        if "/git/ref/" in endpoint:
            return {"object": {"sha": "c" * 40}}
        return {"type": "file", "encoding": "base64", "content": contents}

    monkeypatch.setattr(integrity, "api", api)
    assert integrity.has_approval("owner/project", event)
    event["head"]["sha"] = "d" * 40
    assert not integrity.has_approval("owner/project", event)
