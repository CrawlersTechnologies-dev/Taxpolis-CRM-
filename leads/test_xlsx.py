import io
import zipfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from openpyxl import Workbook, load_workbook

import xlsxio
from audit.models import AuditEntry

from .models import Lead
from .test_api import LeadApiTestCase

HEAD = ['full_name', 'mobile', 'email', 'visa', 'state']


def book(rows, formulas=False):
    wb = Workbook()
    ws = wb.active
    for r in rows:
        ws.append(r)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def xfile(raw, name='leads.xlsx'):
    return SimpleUploadedFile(name, raw, content_type=xlsxio.XLSX_TYPE)


class HelperTests(SimpleTestCase):
    def test_round_trip_and_numbers_become_text(self):
        raw = xlsxio.build(['Name', 'Phone'], [['Asha', 5125550187], ['', '']], 'T')
        self.assertEqual(xlsxio.read_rows(raw), [['Name', 'Phone'], ['Asha', '5125550187']])  # the empty row is dropped

    def test_text_that_looks_like_a_formula_is_stored_harmless(self):
        raw = xlsxio.build(['Name'], [['=HYPERLINK("http://evil")'], ['+1 512'], ['@bad'], ['-x'], ['fine']])
        ws = load_workbook(io.BytesIO(raw)).active
        self.assertEqual([c.value for c in ws['A']][1:], ["'=HYPERLINK(\"http://evil\")", "'+1 512", "'@bad", "'-x", 'fine'])
        self.assertNotEqual(ws['A2'].data_type, 'f')

    def test_a_formula_in_an_uploaded_sheet_is_read_as_plain_text_not_run(self):
        raw = book([['Name'], ['=1+1']])
        rows = xlsxio.read_rows(raw)
        self.assertNotIn(['2'], rows)  # never evaluated: a formula with no saved result is simply empty

    def test_wrong_and_damaged_files_are_explained(self):
        for raw, part in ((b'name,phone\na,b\n', 'not an Excel'), (b'PK\x03\x04junk', 'could not be opened')):
            with self.assertRaises(xlsxio.XlsxProblem) as cm:
                xlsxio.read_rows(raw, 'x.xlsx')
            self.assertIn(part, str(cm.exception))

    def test_a_zip_that_is_not_a_workbook_and_a_zip_bomb_are_refused(self):
        plain = io.BytesIO()
        with zipfile.ZipFile(plain, 'w') as z:
            z.writestr('a.txt', 'hi')
        with self.assertRaises(xlsxio.XlsxProblem):
            xlsxio.read_rows(plain.getvalue())
        bomb = io.BytesIO()
        with zipfile.ZipFile(bomb, 'w', zipfile.ZIP_DEFLATED) as z:
            z.writestr('[Content_Types].xml', '0' * (50 * 1024 * 1024))
        self.assertLess(len(bomb.getvalue()), xlsxio.MAX_BYTES)
        with self.assertRaises(xlsxio.XlsxProblem) as cm:
            xlsxio.read_rows(bomb.getvalue())
        self.assertIn('too large', str(cm.exception))

    def test_size_and_row_limits(self):
        with self.assertRaises(xlsxio.XlsxProblem):
            xlsxio.read_rows(b'PK' + b'0' * 100, max_bytes=50)
        with self.assertRaises(xlsxio.XlsxProblem) as cm:
            xlsxio.read_rows(book([['a']] * 12), max_rows=5)
        self.assertIn('more than 5 rows', str(cm.exception))


class LeadExcelTests(LeadApiTestCase):
    def post(self, url, raw, who=None, **extra):
        return self.as_(who or self.owner).post(url, {'file': xfile(raw), **extra}, format='multipart')

    def test_an_excel_file_previews_and_imports_like_a_csv(self):
        raw = book([HEAD, ['Kavya Menon', 5125550187, 'kavya.m@example.com', 'H1B', 'Texas'], ['Rahul Gupta', '+1 (408) 555-0162', '', 'green card', 'ca']])
        r = self.post('/api/leads/import/preview', raw).json()
        self.assertEqual(r['counts'], {'rows': 2, 'new': 2, 'duplicate': 0, 'invalid': 0})
        self.assertFalse(Lead.objects.filter(name='Kavya Menon').exists())
        r = self.post('/api/leads/import', raw, assign='')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(Lead.objects.filter(name='Kavya Menon').count(), 1)
        self.assertEqual(Lead.objects.get(name='Kavya Menon').phone_key, '5125550187')

    def test_a_broken_excel_file_is_explained(self):
        r = self.post('/api/leads/import/preview', b'PK\x03\x04junk')
        self.assertEqual(r.status_code, 400)
        self.assertIn('could not be opened', r.json()['detail'])

    def test_the_sample_comes_as_excel_too(self):
        r = self.as_(self.owner).get('/api/leads/import/sample?type=xlsx')
        self.assertEqual(r.status_code, 200)
        rows = xlsxio.read_rows(r.content)
        self.assertEqual((rows[0][:2], len(rows)), (['full_name', 'mobile'], 5))
        self.assertEqual(self.as_(self.anita).get('/api/leads/import/sample?type=xlsx').status_code, 403)

    def test_the_audit_log_exports_to_excel_and_the_download_is_logged(self):
        r = self.as_(self.owner).get('/api/audit/export?type=xlsx')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(xlsxio.read_rows(r.content)[0][:3], ['Time (UTC)', 'User', 'Action'])
        self.assertTrue(AuditEntry.objects.filter(action='export.audit', result='alert').exists())
        self.assertEqual(self.as_(self.anita).get('/api/audit/export?type=xlsx').status_code, 403)
