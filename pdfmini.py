"""A small PDF writer for plain table reports (Payable days). No extra library: the built-in Helvetica font,
A4 landscape, a title, a subtitle, a header row and as many pages as the rows need, with page numbers.
Text is limited to characters Helvetica can show (Latin-1); anything else becomes '?'."""
from django.http import HttpResponse

PAGE_W, PAGE_H = 842, 595  # A4 landscape, in points
MARGIN = 36
ROW_H = 18
FONT = 9.5
# Helvetica's average character width is about half the font size: enough to fit and trim column text.
CHAR_W = FONT * 0.52


def _clean(value):
    text = '' if value is None else str(value)
    text = text.encode('latin-1', 'replace').decode('latin-1')
    return text.replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)').replace('\r', ' ').replace('\n', ' ')


def _fit(text, width):
    most = max(1, int(width / CHAR_W))
    return text if len(text) <= most else text[:max(1, most - 1)] + '.'


def _widths(head, rows, usable):
    """Columns share the width by how long their longest text is (at least the header)."""
    longest = [max([len(str(h))] + [len(str(r[i])) for r in rows if i < len(r)]) for i, h in enumerate(head)]
    longest = [min(max(n, 4), 40) for n in longest]
    total = sum(longest)
    return [usable * n / total for n in longest]


def _page(title, subtitle, head, rows, widths, number, pages):
    out = []

    def text(x, y, s, size=FONT, bold=False, gray=False):
        out.append(f'BT /{"F2" if bold else "F1"} {size} Tf {0.4 if gray else 0} g {x:.1f} {y:.1f} Td ({s}) Tj ET')

    y = PAGE_H - MARGIN - 14
    text(MARGIN, y, _clean(title), 15, bold=True)
    y -= 16
    text(MARGIN, y, _clean(subtitle), 9.5, gray=True)
    y -= 24
    # header band
    out.append(f'0.93 0.95 0.98 rg {MARGIN} {y - 5:.1f} {PAGE_W - 2 * MARGIN} {ROW_H} re f')
    x = MARGIN + 4
    for h, w in zip(head, widths):
        text(x, y, _clean(_fit(str(h), w - 8)), FONT, bold=True)
        x += w
    for i, r in enumerate(rows):
        y -= ROW_H
        if i % 2:
            out.append(f'0.975 0.98 0.99 rg {MARGIN} {y - 5:.1f} {PAGE_W - 2 * MARGIN} {ROW_H} re f')
        x = MARGIN + 4
        for v, w in zip(r, widths):
            text(x, y, _clean(_fit('' if v is None else str(v), w - 8)))
            x += w
    out.append(f'0.85 0.87 0.9 RG 0.6 w {MARGIN} {y - 8:.1f} m {PAGE_W - MARGIN} {y - 8:.1f} l S')
    text(PAGE_W - MARGIN - 60, MARGIN - 12, f'Page {number} of {pages}', 8, gray=True)
    return '\n'.join(out).encode('latin-1')


def build(title, subtitle, head, rows):
    """The PDF file as bytes."""
    rows = [list(r) for r in rows] or [['No rows'] + [''] * (len(head) - 1)]
    usable = PAGE_W - 2 * MARGIN
    widths = _widths(head, rows, usable)
    per_page = int((PAGE_H - 2 * MARGIN - 70) / ROW_H)
    chunks = [rows[i:i + per_page] for i in range(0, len(rows), per_page)]
    objects = []  # (number, bytes); 1 catalog, 2 pages, 3-4 fonts, then content + page pairs

    def add(body):
        objects.append(body)
        return len(objects)

    add(b'')  # 1: catalog, filled in below
    add(b'')  # 2: pages, filled in below
    add(b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>')
    add(b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>')
    kids = []
    for n, chunk in enumerate(chunks, 1):
        stream = _page(title, subtitle, head, chunk, widths, n, len(chunks))
        content = add(b'<< /Length %d >>\nstream\n' % len(stream) + stream + b'\nendstream')
        kids.append(add(f'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {PAGE_W} {PAGE_H}] '
                        f'/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents {content} 0 R >>'.encode()))
    objects[0] = b'<< /Type /Catalog /Pages 2 0 R >>'
    objects[1] = f'<< /Type /Pages /Kids [{" ".join(f"{k} 0 R" for k in kids)}] /Count {len(kids)} >>'.encode()

    out = bytearray(b'%PDF-1.4\n%\xe2\xe3\xcf\xd3\n')
    offsets = []
    for i, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f'{i} 0 obj\n'.encode() + body + b'\nendobj\n'
    xref = len(out)
    out += f'xref\n0 {len(objects) + 1}\n0000000000 65535 f \n'.encode()
    out += ''.join(f'{o:010d} 00000 n \n' for o in offsets).encode()
    out += f'trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n'.encode()
    return bytes(out)


def response(data, filename):
    res = HttpResponse(data, content_type='application/pdf')
    res['Content-Disposition'] = f'attachment; filename="{filename}"'
    return res
