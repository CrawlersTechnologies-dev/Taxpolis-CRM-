"""The tax notes sheet as an Excel file, and back. The file a client downloads can be filled in and uploaded again.

Layout (one sheet): Key | Section | Question | Answer | Details. The Key column is what the importer reads, so questions can be reworded
without breaking an old file. SSN / ITIN numbers are exported masked, and a masked value in an uploaded file leaves the saved number alone.
"""
import re

import xlsxio

from . import services
from .schema import FIELDS, SECTIONS, applies, fresh_years

HEAD = ['Key', 'Section', 'Question', 'Answer', 'Details']
EXTRA_ROWS = 2  # blank rows offered under each list so there is room to add a dependent


def _answer_text(spec, v):
    if v in (None, ''):
        return ''
    if spec['kind'] == 'yesno':
        return 'Yes' if v == 'yes' else 'No'
    if spec.get('sensitive'):
        return services.mask_ssn(v)
    return v


def build(case):
    fresh_years(case.tax_year)
    a = {**services.prefill(case), **services.load(case)}
    rows = []
    for s in SECTIONS:
        if not applies(s, a):
            continue
        for x in s['fields']:
            if x['kind'] != 'list' and not applies(x, a):  # a list is always offered, so a dependant can be added in the sheet
                continue
            if x['kind'] == 'list':
                have = a.get(x['key']) or []
                for n in range(1, min(x['max_rows'], max(len(have) + EXTRA_ROWS, 3)) + 1):
                    row = have[n - 1] if n <= len(have) else {}
                    for sub in x['fields']:
                        rows.append([f'{x["key"]}.{n}.{sub["key"]}', s['title'], f'{x["label"]} {n} · {sub["label"]}', _answer_text(sub, row.get(sub['key'])), ''])
                continue
            rows.append([x['key'], s['title'], x['label'], _answer_text(x, a.get(x['key'])), a.get(x['key'] + '_detail', '') if x['kind'] == 'yesno' else ''])
    return xlsxio.build(HEAD, rows, 'Tax notes')


def _convert(spec, text):
    t = str(text or '').strip()
    if not t:
        return ''
    if spec['kind'] == 'yesno':
        return {'yes': 'yes', 'y': 'yes', 'no': 'no', 'n': 'no'}.get(t.lower(), t)
    if spec['kind'] == 'select':
        return next((o for o in spec['options'] if o.lower() == t.lower()), t)
    if spec['kind'] == 'date':
        return t[:10]  # Excel dates come back as 2025-03-09T00:00:00
    if spec['kind'] == 'money':
        return t.replace('$', '').replace(',', '')
    return t


class SheetProblem(Exception):
    pass


def parse(raw, name='the file'):
    fresh_years()
    """The answers an uploaded sheet holds, as the same dict the form sends. Raises SheetProblem for a file that isn't one of ours."""
    try:
        rows = xlsxio.read_rows(raw, name, max_rows=1500)
    except xlsxio.XlsxProblem as err:
        raise SheetProblem(str(err))
    if not rows or [c.strip().lower() for c in rows[0][:1]] != ['key']:
        raise SheetProblem('This is not a Taxpolis tax notes sheet. Download the sheet from your portal, fill it in and upload that file.')
    incoming, lists = {}, {}
    for r in rows[1:]:
        key = (r[0] if r else '').strip()
        answer = r[3] if len(r) > 3 else ''
        detail = r[4] if len(r) > 4 else ''
        m = re.fullmatch(r'(\w+)\.(\d+)\.(\w+)', key)
        if m and FIELDS.get(m.group(1), {}).get('kind') == 'list':
            lst = FIELDS[m.group(1)]
            sub = next((s for s in lst['fields'] if s['key'] == m.group(3)), None)
            if sub:
                lists.setdefault(m.group(1), {}).setdefault(int(m.group(2)), {})[m.group(3)] = _convert(sub, answer)
            continue
        spec = FIELDS.get(key)
        if not spec or spec['kind'] == 'list':
            continue
        incoming[key] = _convert(spec, answer)
        if spec['kind'] == 'yesno':
            incoming[key + '_detail'] = str(detail or '').strip()
    for key, rows_by_n in lists.items():
        incoming[key] = [rows_by_n[n] for n in sorted(rows_by_n)]
    return incoming
