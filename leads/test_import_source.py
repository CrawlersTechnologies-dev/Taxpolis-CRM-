import io

from django.core.files.uploadedfile import SimpleUploadedFile
from openpyxl import load_workbook

from .models import Lead
from .test_api import LeadApiTestCase
from .test_import import csv_file

HEAD = 'Lead ID,Name,Mobile,Email,Visa,State,Source\n'


class ImportSourceTests(LeadApiTestCase):
    """A lead's category (and so its ID) comes from the file: a Source column, or the letters of a Lead ID it already has."""

    def run_it(self, text):
        return self.as_(self.owner).post('/api/leads/import', {'file': csv_file(text)}, format='multipart')

    def test_each_row_goes_under_its_source_and_takes_that_sources_next_id(self):
        r = self.run_it(HEAD + ',Aa Meta,5125550201,a@x.com,H1B,Texas,Meta Ads (Facebook / Instagram)\n,Bb Ref,5125550202,b@x.com,H1B,Texas,Referral\n'
                        ',Cc Meta,5125550203,c@x.com,H1B,Texas,meta\n,Dd Plain,5125550204,d@x.com,H1B,Texas,\n')
        self.assertEqual(r.status_code, 201, r.content)
        got = {l.name: (l.lead_id, l.source.prefix) for l in Lead.objects.filter(name__in=['Aa Meta', 'Bb Ref', 'Cc Meta', 'Dd Plain'])}
        n = int(got['Aa Meta'][0].split('-')[1])
        self.assertEqual(got['Aa Meta'], (f'MT-{n}', 'MT'))
        self.assertEqual(got['Cc Meta'], (f'MT-{n + 1}', 'MT'))  # "meta" is enough, and the numbers carry on
        self.assertEqual(got['Bb Ref'][1], 'REF')
        self.assertEqual(got['Dd Plain'][1], 'IMP')  # no source: CSV import, as before

    def test_a_given_lead_id_picks_its_source(self):
        self.assertEqual(self.run_it(HEAD + 'WB-2001,Ee Webinar,5125550205,e@x.com,H1B,Texas,\n').status_code, 201)
        l = Lead.objects.get(name='Ee Webinar')
        self.assertEqual((l.lead_id, l.source.prefix), ('WB-2001', 'WB'))

    def test_an_unknown_source_or_a_clash_with_the_lead_id_is_a_problem_row(self):
        text = HEAD + ',Ff,5125550206,f@x.com,H1B,Texas,Billboard\nMT-3000,Gg,5125550207,g@x.com,H1B,Texas,Referral\n'
        r = self.as_(self.owner).post('/api/leads/import/preview', {'file': csv_file(text)}, format='multipart').json()
        self.assertEqual(r['counts']['invalid'], 2)
        self.assertIn('Unknown source', r['rows'][0]['detail'])
        self.assertIn('belongs to', r['rows'][1]['detail'])

    def test_the_preview_shows_the_source_and_prefix(self):
        r = self.as_(self.owner).post('/api/leads/import/preview', {'file': csv_file(HEAD + ',Hh,5125550208,h@x.com,H1B,Texas,Google Ads\n')}, format='multipart').json()
        self.assertEqual((r['rows'][0]['source'], r['rows'][0]['prefix']), ('Google Ads', 'GA'))

    def test_the_demo_excel_downloads_and_imports_as_it_is(self):
        d = self.as_(self.owner).get('/api/leads/import/sample?type=template')
        self.assertEqual(d.status_code, 200)
        wb = load_workbook(io.BytesIO(d.content))
        self.assertEqual(wb.sheetnames[:2], ['Leads', 'How to fill'])
        self.assertIn('Leads', wb.sheetnames)
        self.assertEqual([c.value for c in wb['Leads'][1]][:3], ['Lead ID', 'Name', 'Mobile'])
        up = SimpleUploadedFile('t.xlsx', d.content, content_type='application/octet-stream')
        pr = self.as_(self.owner).post('/api/leads/import/preview', {'file': up}, format='multipart').json()
        self.assertEqual(pr['counts'], {'rows': 5, 'new': 5, 'duplicate': 0, 'invalid': 0})
        self.assertEqual(self.as_(self.anita).get('/api/leads/import/sample?type=template').status_code, 403)

    def test_a_guard_quote_before_a_plus_number_is_not_kept(self):
        r = self.as_(self.owner).post('/api/leads/import/preview', {'file': csv_file(HEAD + ",Ii,'+1 (512) 555-0299,i@x.com,H1B,Texas,\n")}, format='multipart').json()
        self.assertEqual(r['rows'][0]['phone'], '+1 (512) 555-0299')
