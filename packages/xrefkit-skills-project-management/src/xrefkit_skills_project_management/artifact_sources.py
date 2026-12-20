"""Inspect explicitly selected PM artifacts and emit revision-bound evidence passages."""
from __future__ import annotations

from collections import Counter
from hashlib import sha256
from io import BytesIO
from itertools import groupby
import json
from pathlib import Path
from zipfile import BadZipFile


def _xlsx(stream):
    import openpyxl
    from openpyxl.cell.cell import MergedCell
    from openpyxl.utils import get_column_letter, range_boundaries

    workbook = openpyxl.load_workbook(stream, data_only=False, keep_links=False)
    try:
        for sheet in workbook.worksheets:
            if sheet.sheet_state != "visible":
                continue
            name = sheet.title
            hidden_cols = [(c.min or 1, c.max or c.min or 1) for c in sheet.column_dimensions.values() if c.hidden]
            hidden_rows = {r for r, dim in sheet.row_dimensions.items() if dim.hidden}
            if hidden_cols or hidden_rows:
                cols = [f"{get_column_letter(lo)}:{get_column_letter(hi)}" for lo, hi in hidden_cols]
                yield f"{name} (visibility)", f"Hidden columns: {cols}; hidden rows: {sorted(hidden_rows)}"
            if sheet.print_area:
                yield f"{name} (print area)", f"Print area: {sheet.print_area}"
            for field in ("print_title_rows", "print_title_cols"):
                if value := getattr(sheet, field):
                    yield f"{name} ({field})", str(value)
            for field in ("oddHeader", "oddFooter", "evenHeader", "evenFooter", "firstHeader", "firstFooter"):
                if value := str(getattr(sheet, field)):
                    yield f"{name} ({field})", value
            for region in sorted(map(str, sheet.merged_cells.ranges)):
                yield f"{name}!{region} (merge)", "Merged cells: " + region
            for table in sheet.tables.values():
                first_col = range_boundaries(table.ref)[0]
                headers = [header for col, header in enumerate(table.column_names, first_col)
                           if not any(lo <= col <= hi for lo, hi in hidden_cols)]
                yield f"{name}!{table.ref} (table)", f"Table {table.displayName}: " + " | ".join(headers)
            for region in sheet.conditional_formatting:
                for index, rule in enumerate(sheet.conditional_formatting[region], 1):
                    yield (f"{name}!{region.sqref} (conditional format {index})",
                           f"Conditional format: {rule.type}; operator={rule.operator}; formulas={rule.formula}")
            for index, validation in enumerate(sheet.data_validations.dataValidation, 1):
                spec = {field: getattr(validation, field) for field in (
                    "type", "operator", "formula1", "formula2", "allowBlank", "promptTitle", "prompt", "error")}
                yield f"{name}!{validation.sqref} (validation {index})", "Data validation: " + json.dumps(
                    {k: v for k, v in spec.items() if v is not None}, ensure_ascii=False)
            # iter_rows() materializes every blank in a rectangular range, which can be
            # millions of cells in a sparsely formatted template. Inspect instantiated cells only.
            cells = sorted((c for c in sheet._cells.values() if not isinstance(c, MergedCell)
                            and c.row not in hidden_rows and not any(lo <= c.column <= hi for lo, hi in hidden_cols)
                            and (c.value is not None or c.has_style or c.comment)), key=lambda c: (c.row, c.column))
            for _, row in groupby(cells, key=lambda c: c.row):
                row = list(row)
                lines = []
                for cell in row:
                    details = []
                    if cell.number_format != "General":
                        details.append("number format=" + cell.number_format)
                    if cell.font.bold:
                        details.append("bold")
                    if cell.fill.patternType == "solid":
                        color = cell.fill.fgColor
                        details.append(f"fill {color.type}={color.value}")
                    if cell.alignment.wrap_text:
                        details.append("wrap")
                    if cell.data_type == "f":
                        details.append("formula")
                    if cell.comment:
                        details.append("comment=" + cell.comment.text)
                    value = cell.value
                    if cell.data_type == "f" and not isinstance(value, str):
                        value = json.dumps(dict(value), ensure_ascii=False, sort_keys=True) + " " + (getattr(value, "text", "") or "")
                    value = str(value) if value is not None else "[blank]"
                    lines.append(f"{cell.coordinate}: {value}" + (" [" + "; ".join(details) + "]" if details else ""))
                span = f"{row[0].coordinate}:{get_column_letter(row[-1].column)}{row[-1].row}"
                yield f"{name}!{span}", "\n".join(lines)
    finally:
        workbook.close()


def _pdf(stream, warnings):
    import pdfplumber

    with pdfplumber.open(stream) as pdf:
        for page in pdf.pages:
            prefix = f"page {page.page_number}"
            try:
                for image in page.images:
                    box = tuple(round(image[k], 1) for k in ("x0", "top", "x1", "bottom"))
                    warnings.append(f"{prefix}, image {box}: image content not read; verify separately or use OCR")
                text = page.extract_text()
                if not text or not text.strip():
                    warnings.append(prefix + ": no extractable text; image/OCR review required")
                    continue
                yield prefix, text
                fonts = Counter((c.get("fontname", ""), round(c["size"], 1)) for c in page.chars)
                if fonts:
                    body_size = Counter(round(c["size"], 1) for c in page.chars).most_common(1)[0][0]
                    for number, line in enumerate(page.extract_text_lines(), 1):
                        chars = line.get("chars", [])
                        if any(round(c["size"], 1) > body_size or "bold" in c.get("fontname", "").lower()
                               for c in chars):
                            yield f"{prefix}, styled line {number}", f'{line["text"]} [visually emphasized]'
                    yield prefix + " (typography)", "\n".join(
                        f"{font}, {size:g} pt: {count} characters" for (font, size), count in fonts.most_common())
                for index, table in enumerate(page.find_tables(), 1):
                    box = ", ".join(f"{n:.1f}" for n in table.bbox)
                    for number, row in enumerate(table.extract(), 1):
                        yield f"{prefix}, table {index}, row {number} (bbox {box})", " | ".join(
                            cell or "" for cell in row)
            finally:
                page.close()


def document_rows(suffix, data, issues):
    if suffix == ".md":
        yield "document", data.decode("utf-8-sig")
        return
    try:
        with BytesIO(data) as stream:
            if suffix == ".xlsx":
                yield from _xlsx(stream)
            else:
                from pdfplumber.utils.exceptions import PdfminerException
                try:
                    yield from _pdf(stream, issues)
                except PdfminerException as exc:
                    raise ValueError(f"PDF could not be read: {exc}") from exc
    except ImportError as exc:
        raise ValueError("Install xrefkit-skills-project-management[documents] to inspect artifacts") from exc
    except (BadZipFile, SyntaxError, KeyError) as exc:
        raise ValueError(f"invalid XLSX archive or document structure: {exc}") from exc


def output_text(path, data, location):
    suffix = Path(path).suffix.lower()
    if suffix not in (".xlsx", ".pdf"):
        return data.decode("utf-8-sig")
    for label, text in document_rows(suffix, data, []):
        if label == location:
            return text
    raise ValueError(f"no extractable evidence at {location!r} in {Path(path).name}")


def inspect_files(artifacts=(), rules=(), *, warnings=None):
    """Collect source passages for agreement or criteria extraction."""
    sources = []
    seen = set()
    for kind, paths in (("artifact", artifacts), ("rule", rules)):
        for item in paths:
            path = Path(item)
            suffix = path.suffix.lower()
            if suffix not in (".md", ".xlsx", ".pdf"):
                raise ValueError(f"{path.name}: supported file types are .md, .xlsx and .pdf")
            if path.name.casefold() in seen:
                raise ValueError(f"duplicate source filename: {path.name}; use distinct source names")
            seen.add(path.name.casefold())
            data = path.read_bytes()
            revision = sha256(data).hexdigest()
            issues = []
            found = False
            try:
                for number, (location, text) in enumerate(document_rows(suffix, data, issues), 1):
                    if text.strip():
                        sources.append({"id": f"{path.name}#{number}", "revision": revision,
                                        "location": location, "text": text, "kind": kind,
                                        "representation": "Markdown source" if suffix == ".md"
                                        else "page text" if suffix == ".pdf" and location[5:].isdigit()
                                        else "structured observation"})
                        found = True
            except ValueError as exc:
                raise ValueError(f"{path.name}: {exc}") from exc
            if warnings is not None:
                warnings.extend(f"{path.name}: {issue}" for issue in issues)
            if not found:
                raise ValueError(f"{path.name}: no readable evidence" + (f" ({issues[0]})" if issues else ""))
    if not sources:
        raise ValueError("select a rule or artifact file")
    return {"sources": sources}
