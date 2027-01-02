"""Reading and writing real Excel (.xlsx) files, safely. Used by every import and export.

Reading: the file is size-limited, checked to be a real .xlsx (a zip of the right kind, not a "zip bomb"), and only the first
sheet's cell VALUES are read. Formulas are never run: we read what Excel last saved, as plain text.
Writing: any text that starts with = + - @ is stored with a leading apostrophe, so it can never run as a formula when opened.
"""
import datetime
import io
import zipfile

from django.http import HttpResponse
from openpyxl import Workbook, load_workbook
from openpyxl.utils.exceptions import InvalidFileException

XLSX_TYPE = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
MAX_BYTES = 2 * 1024 * 1024
MAX_UNPACKED = 40 * 1024 * 1024  # what the zip may expand to; a "bomb" is much bigger than its file
MAX_COLS = 60


class XlsxProblem(Exception):
    """The file can't be read; the message says why, in plain words."""


def looks_like_xlsx(raw):
    return raw[:2] == b'PK'


def safe_cell(v):
    """A value that is safe to store in a sheet."""
    if isinstance(v, str):
        return "'" + v if v[:1] in ('=', '+', '-', '@', '\t', '\r') else v
    if isinstance(v, datetime.datetime) and v.time() == datetime.time(0):
        return v.date().isoformat()  # a date cell reads 2025-03-14, not 2025-03-14T00:00:00
    if isinstance(v, (datetime.datetime, datetime.date)):
        return v.isoformat()
    return v


def _text(v):
    if v is None:
        return ''
    if isinstance(v, float) and v.is_integer():
        return str(int(v))  # a phone typed as a number comes back as 5125550187, not 5125550187.0
    if isinstance(v, datetime.datetime) and v.time() == datetime.time(0):
        return v.date().isoformat()  # a date cell reads 2025-03-14, not 2025-03-14T00:00:00
    if isinstance(v, (datetime.datetime, datetime.date)):
        return v.isoformat()
    return str(v).strip()


def _open(raw, name, max_bytes):
    if len(raw) > max_bytes:
        raise XlsxProblem(f'“{name}” is larger than {max_bytes // (1024 * 1024)} MB. Split it into smaller files.')
    if not looks_like_xlsx(raw):
        raise XlsxProblem(f'“{name}” is not an Excel (.xlsx) file.')
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            if sum(i.file_size for i in z.infolist()) > MAX_UNPACKED:
                raise XlsxProblem(f'“{name}” is too large once opened.')
            if '[Content_Types].xml' not in z.namelist():
                raise XlsxProblem(f'“{name}” is not an Excel (.xlsx) file.')
        return load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    except XlsxProblem:
        raise
    except (zipfile.BadZipFile, InvalidFileException, KeyError, ValueError, OSError):
        raise XlsxProblem(f'“{name}” could not be opened. Save it again as an Excel Workbook (.xlsx).')


def _sheet_rows(sheet, name, max_rows):
    rows = []
    for r in sheet.iter_rows(values_only=True, max_col=MAX_COLS):
        cells = [_text(c) for c in r]
        while cells and not cells[-1]:
            cells.pop()  # the sheet is read 60 columns wide; drop the empty tail
        if any(cells):
            rows.append(cells)
        if len(rows) > max_rows + 1:
            raise XlsxProblem(f'“{name}” has more than {max_rows:,} rows. Upload at most {max_rows:,} at a time.')
    return rows


def read_rows(raw, name='the file', max_rows=5000, max_bytes=MAX_BYTES):
    """The first sheet as a list of rows of text. Empty rows are dropped."""
    wb = _open(raw, name, max_bytes)
    try:
        return _sheet_rows(wb.worksheets[0], name, max_rows)
    finally:
        wb.close()


def read_sheets(raw, name='the file', max_rows=5000, max_bytes=MAX_BYTES):
    """Every visible sheet as (sheet name, rows of text), for workbooks that keep one client list on several tabs."""
    wb = _open(raw, name, max_bytes)
    try:
        return [(ws.title, _sheet_rows(ws, name, max_rows)) for ws in wb.worksheets if ws.sheet_state == 'visible']
    finally:
        wb.close()


def build(headers, rows, title='Sheet'):
    """A workbook as bytes: a bold header row, then the rows. Text cells are made formula-safe."""
    wb = Workbook()
    ws = wb.active
    ws.title = title[:31]
    ws.append([safe_cell(h) for h in headers])
    for r in rows:
        ws.append([safe_cell(v) for v in r])
    from openpyxl.styles import Font
    for c in ws[1]:
        c.font = Font(bold=True)
    for i, h in enumerate(headers, start=1):
        width = max([len(str(h))] + [len(str(r[i - 1])) for r in rows[:200] if i - 1 < len(r)])
        ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = min(max(width + 2, 10), 50)
    ws.freeze_panes = 'A2'
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def response(data, filename):
    res = HttpResponse(data, content_type=XLSX_TYPE)
    res['Content-Disposition'] = f'attachment; filename="{filename}"'
    return res
