import json
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote, unquote

from xrefkit.skill_knowledge_audit import audit


def skill(root, folder, identifier, extra="", header=None):
    template = Path(__file__).resolve().parents[1] / "skills/implementation_flow/SKILL.v1.md"
    body = template.read_text(encoding="utf-8").replace("skill_id: implementation_flow",
                                                       "skill_id: " + identifier)
    if header is not None:
        start = body.index("knowledge_needs:\n")
        end = body.index("control_refs:", start)
        body = body[:start] + "knowledge_needs: " + header + "\n" + body[end:]
    # Keep the validated header and identity but remove unrelated template links.
    opening = body.split("\n---\n", 1)[0]
    own = "D7B4E9A2C610"
    source = root / "skills" / folder / "SKILL.v1.md"
    source.parent.mkdir(parents=True)
    source.write_text(opening + '\n---\n<!-- xid: '+own+' -->\n<a id="xid-'+own+'"></a>\n# Test\n'+extra,
                      encoding="utf-8")
    return source


def write_doc(root, name="example.md", body="# Title\n\n## First\n\nA.\n"):
    path = root / "knowledge" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('<!-- xid: AB12CD34EF56 -->\n<a id="xid-AB12CD34EF56"></a>\n\n'+body,
                    encoding="utf-8")
    return path


def test_anchor_sensitive_events_and_deduplicated_counts(tmp_path):
    write_doc(tmp_path)
    skill(tmp_path, "one", "one",
          "[a](../../knowledge/example.md#section-a) [b](../../knowledge/example.md#section-b)\n", "[]")
    result = audit(tmp_path)
    assert result["defects"]["counts"] == dict(xids=1, events=2, occurrences=2, skills=1)
    group, = result["defects"]["groups"]
    assert group["xid"] == "AB12CD34EF56"
    assert [e["anchor"] for e in group["events"]] == ["section-a", "section-b"]
    path = tmp_path / "skills/one/SKILL.v1.md"
    path.write_text(path.read_text(encoding="utf-8").replace("#section-b", "#section-a"), encoding="utf-8")
    assert audit(tmp_path)["defects"]["counts"] == dict(xids=1, events=1, occurrences=2, skills=1)
    skill(tmp_path, "two", "two", "[a](../../knowledge/example.md#section-a)", "[]")
    assert audit(tmp_path)["defects"]["counts"] == dict(xids=1, events=1, occurrences=3, skills=2)


def test_pack_membership_direct_refs_dynamic_external_and_missing(tmp_path):
    write_doc(tmp_path)
    skill(tmp_path, "one", "one", "[missing](../../knowledge/missing.md)", """
- id: runtime
  query: find by purpose
  required_when: needed
  seed_xids: []
- id: outside
  query: external
  required_when: always
  seed_xids: [AB123456789A]""")
    source = tmp_path / "docs/note.md"
    source.parent.mkdir()
    source.write_text("<!-- xid: AB123456789A -->", encoding="utf-8")
    manifest = tmp_path / "skills/packs/demo/pack.md"
    manifest.parent.mkdir(parents=True)
    tick = chr(96)
    manifest.write_text(f"- pack_id: {tick}demo{tick}\n- uses_skills:\n  - {tick}skills/one{tick}\n"
                        f"- owns_knowledge:\n  - {tick}knowledge/example.md{tick}\n"
                        f"- uses_knowledge:\n  - {tick}knowledge/missing.md#xid-AB123456789B{tick}\n", encoding="utf-8")
    result = audit(tmp_path)
    assert result["packs"][0]["uses_skills"] == ["skills/one/SKILL.v1.md"]
    assert result["defects"]["counts"] == dict(xids=1, events=1, occurrences=1, skills=0)
    assert len(result["defects"]["no_xid"]) == 1
    assert {(r["status"], r["target"]) for r in result["rows"] if r["skill"]} == {
        ("dynamic", ""), ("external", "docs/note.md"), ("broken", "knowledge/missing.md")}
    pack_row, = (r for r in result["rows"] if r["status"] == "resolved")
    assert pack_row["skill"] == "" and pack_row["pack"] == "demo"


def test_scan_sections_and_generated_relative_links(tmp_path):
    name = "日本語 #100%.md"
    write_doc(tmp_path, name, "# Title\n\n## Same\n\none\n\n~~~\n## false\n~~~\n\n## Same\n\ntwo\n")
    skill(tmp_path, "skill 日本語#%", "one", "", "[]")
    bad = tmp_path / "skills/bad/SKILL.v1.md"
    bad.parent.mkdir()
    bad.write_text("broken", encoding="utf-8")
    output = tmp_path / "generated/report.html"
    json_path = tmp_path / "generated/report.json"
    subprocess.run([sys.executable, "-m", "xrefkit", "skill-knowledge-audit", "--root", str(tmp_path),
                    "--html", str(output), "--json", str(json_path)], check=True)
    data = json.loads(json_path.read_bytes())
    assert data["scope"] == dict(root=str(tmp_path), found=2, parsed=1, unreadable=1)
    assert data["errors"][0]["source"] == "skills/bad/SKILL.v1.md"
    sections = data["docs"]["knowledge/"+name]["sections"]
    assert [s["title"] for s in sections] == ["Same", "Same"]
    assert sections[0]["line"] != sections[1]["line"]
    html = output.read_text(encoding="utf-8")
    payload = html.split('id="audit-data">', 1)[1].split("</script>", 1)[0]
    urls = json.loads(payload)["links"]
    for path, url in urls.items():
        assert "#" not in url
        assert (output.parent / unquote(url)).resolve() == (tmp_path / path).resolve()



def test_distinct_broken_paths_and_missing_or_ambiguous_seeds(tmp_path):
    write_doc(tmp_path)
    skill(tmp_path, "one", "one", "[a](../../knowledge/example.md#xid-AB12CD34EF55)", "[]")
    skill(tmp_path, "two", "two", "[b](../../knowledge/absent.md#xid-AB12CD34EF55)", "[]")
    result = audit(tmp_path)["defects"]
    assert result["counts"] == dict(xids=1, events=2, occurrences=2, skills=2)
    assert {event["code"] for event in result["groups"][0]["events"]} == {"missing_anchor", "missing_file"}
    write_doc(tmp_path, "second.md")
    skill(tmp_path, "three", "three", "", """
- id: resources
  query: supporting resources
  required_when: preparing
  seed_xids: [AB12CD34EF56, B123456789AB]""")
    result = audit(tmp_path)
    assert {r["reason_code"] for r in result["rows"] if r["skill"] == "three"} == {
        "duplicate_xid", "missing_xid"}


def test_pack_membership_literal_encoded_and_anchored_paths(tmp_path):
    write_doc(tmp_path)

    literal = "skills/日本語 #100%"
    encoded = quote(literal, safe="/")
    escaped = "skills/literal%23"
    for directory, identifier in [(literal, "special"), (escaped, "escaped"), ("skills/literal#", "hash")]:
        skill(tmp_path, directory.removeprefix("skills/"), identifier, header="[]")
    pack = tmp_path / "skills/packs/test/pack.md"
    pack.parent.mkdir(parents=True)
    tick = chr(96)
    fields = {"owns_skills": [literal, escaped, "../skills/outside"],
              "uses_skills": [encoded + "/SKILL.v1.md#section", literal + "#section",
                              encoded, "skills/literal%2523#section", "skills/%2e%2e/outside"]}
    pack.write_text("- pack_id: test\n" + "".join(
        f"- {field}:\n" + "".join(f"  - {tick}{entry}{tick}\n" for entry in entries)
        for field, entries in fields.items()), encoding="utf-8")
    actual, = audit(tmp_path)["packs"]
    special, percent = literal + "/SKILL.v1.md", escaped + "/SKILL.v1.md"
    assert actual["owns_skills"] == [special, percent]
    assert actual["uses_skills"] == [special, special, special, percent]
