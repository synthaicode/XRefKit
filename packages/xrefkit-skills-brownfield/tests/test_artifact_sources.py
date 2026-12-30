import hashlib
import json
import sys
from zipfile import ZipFile

import pytest
from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Font
from openpyxl.worksheet.datavalidation import DataValidation
from reportlab.lib import colors
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Table, TableStyle


@pytest.fixture
def provider(monkeypatch):
    monkeypatch.setitem(sys.modules, "xrefkit_skills_project_management", None)
    from xrefkit_skills_brownfield import agreement_cli, artifact_sources, domain_agreements
    return agreement_cli, artifact_sources.inspect_files, domain_agreements


@pytest.fixture
def files(tmp_path):
    book = Workbook()
    sheet = book.active
    sheet.title = "記録"
    sheet.append(["担当", "状態", "達成率"])
    sheet.append(["夜間当番", "完了", 0.75])
    sheet["A1"].font = Font(bold=True)
    sheet["C2"].number_format = "0%"
    sheet["B1"].comment = Comment("状態は一覧から選択", "editor")
    sheet["E1"] = "廃止項目"
    sheet.column_dimensions["E"].hidden = True
    sheet.print_area = "A1:D4"
    sheet.oddHeader.center.text = "運用記録"
    sheet["A4"] = "記入要領"
    sheet.merge_cells("A4:C4")
    rule = DataValidation(type="list", formula1='"未着手,完了"')
    sheet.add_data_validation(rule)
    rule.add("B2:B30")
    sheet["D2"] = "=C2*100"
    hidden = book.create_sheet("補助")
    hidden.sheet_state = "hidden"
    hidden["A1"] = "hidden value"
    xlsx = tmp_path / "past.xlsx"
    book.save(xlsx)

    pdf = tmp_path / "standard.pdf"
    canvas = Canvas(str(pdf))
    canvas.setFont("Helvetica-Bold", 16)
    canvas.drawString(45, 760, "Recording standard")
    canvas.setFont("Helvetica", 11)
    canvas.drawString(45, 730, "Record the observable outcome for each handoff.")
    table = Table([["Step", "Outcome"], ["Release", "Visible signal"]], colWidths=[90, 110])
    table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 1, colors.black)]))
    table.wrapOn(canvas, 400, 700)
    table.drawOn(canvas, 45, 640)
    from PIL import Image
    from reportlab.lib.utils import ImageReader
    canvas.drawImage(ImageReader(Image.new("RGB", (20, 20), "black")), 45, 400)
    canvas.showPage()
    canvas.rect(60, 600, 80, 60)
    canvas.save()
    return xlsx, pdf


def test_inspection_cli_and_knowledge(tmp_path, files, capsys, provider):
    agreement_cli, _, domain_agreements = provider
    xlsx, pdf = files
    out = tmp_path / "sources.json"
    assert agreement_cli.main(["inspect-artifacts", "--artifact", str(xlsx), "--rule", str(pdf), "--out", str(out)]) == 0
    messages = capsys.readouterr().err
    assert "page 2" in messages and "page 1, image" in messages
    request = json.loads(out.read_bytes())
    rows = request["sources"]
    assert len({r["id"] for r in rows}) == len(rows)
    assert {r["revision"] for r in rows} == {hashlib.sha256(f.read_bytes()).hexdigest() for f in files}
    assert all("hidden value" not in r["text"] and "廃止項目" not in r["text"] for r in rows)
    assert any("A$1:$D$4" in r["text"] and "print area" in r["location"] for r in rows)
    assert any("運用記録" in r["text"] and "oddHeader" in r["location"] for r in rows)
    assert any("A4:C4" in r["location"] and "merge" in r["location"] for r in rows)
    assert any("0%" in r["text"] and "=C2*100" in r["text"] for r in rows)
    assert any("未着手,完了" in r["text"] and "B2:B30" in r["location"] for r in rows)
    assert any("Visible signal" in r["text"] and "table 1, row 2" in r["location"] for r in rows)
    def analyzer(req):
        results = []
        for key, phrase in [("layout", "担当"), ("writing", "Record the observable outcome")]:
            row = next(r for r in req["sources"] if phrase in r["text"])
            results.append(dict(key=key, decision=phrase, basis="agreed",
                                rule=phrase, condition="handoff", stakeholder=None,
                                evidence=[dict(source=row["id"], quote=phrase)]))
        return {"agreements": results}
    refs = domain_agreements.extract_agreements(tmp_path, "documents", request, analyzer)
    fmt, writing = [domain_agreements.read_agreement(tmp_path, "documents", ref) for ref in refs]
    assert (fmt["basis"], writing["basis"]) == ("inferred", "agreed")
    assert fmt["evidence"][0]["location"].startswith("記録!")
    assert writing["evidence"][0]["revision"] == hashlib.sha256(pdf.read_bytes()).hexdigest()


def test_broken_workbook_xml(files, tmp_path, provider):
    _, inspect_files, _ = provider
    original, _ = files
    corrupt = tmp_path / "broken.xlsx"
    with ZipFile(original) as src, ZipFile(corrupt, "w") as dst:
        for name in src.namelist():
            dst.writestr(name, b"<broken" if name == "xl/workbook.xml" else src.read(name))
    with pytest.raises(ValueError, match="broken.xlsx"):
        inspect_files([corrupt])


def test_unreadable_inputs(tmp_path, provider):
    _, inspect_files, _ = provider
    broken = tmp_path / "bad.xlsx"
    broken.write_bytes(b"not a workbook")
    with pytest.raises(ValueError, match="invalid XLSX"):
        inspect_files([broken])
    pdf = tmp_path / "scan.pdf"
    canvas = Canvas(str(pdf))
    canvas.rect(1, 1, 10, 10)
    canvas.save()
    with pytest.raises(ValueError, match="OCR"):
        inspect_files([pdf])


def test_markdown_only_project(tmp_path, provider):
    _, inspect_files, _ = provider
    artifact = tmp_path / "design.md"
    raw = '## Scope\n\n- **Decision**\n'.encode("utf-8-sig")
    artifact.write_bytes(raw)
    source, = inspect_files([artifact])["sources"]
    assert source["text"] == raw.decode("utf-8-sig")
    assert source["representation"] == "Markdown source"
    assert source["revision"] == hashlib.sha256(raw).hexdigest()
