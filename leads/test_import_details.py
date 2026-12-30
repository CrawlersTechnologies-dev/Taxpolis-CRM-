"""Client, 30 Dec 2026: an upload of old clients must keep their file numbers and their other details."""
from .importer import is_file_col
from .models import Lead
from .test_api import LeadApiTestCase
from .test_import import csv_file

SHEET = ('Name,Mobile,Email,Visa,State,FileNo,Address,Last year fee,Remarks,SSN,Bank account,Spouse mobile\n'
         'Ravi Teja,5125550901,ravi@x.com,H1B,Texas,TP-0459,"12 Main St, Austin",$350,Filed with us 2024,123-45-6789,99887766,5125550999\n')


class ImportDetailTests(LeadApiTestCase):
    def run_import(self, text):
        r = self.as_(self.owner).post('/api/leads/import', {'file': csv_file(text), 'assign': ''}, format='multipart')
        self.assertIn(r.status_code, (200, 201), r.content)
        return r.json()

    def test_file_number_headings_in_any_spelling(self):
        for h in ('file no', 'file no.', 'fileno', 'file_no', 'file number', 'old file no', 'old file', 'file', 'file id', 'file #', 'file ref', 'files', 'client file no', 'prev file number'):
            self.assertTrue(is_file_col(h), h)
        for h in ('file name', 'file type', 'file status', 'file notes', 'profile', 'mobile'):
            self.assertFalse(is_file_col(h), h)

    def test_the_other_columns_are_kept_and_private_ones_are_not(self):
        p = self.as_(self.owner).post('/api/leads/import/preview', {'file': csv_file(SHEET)}, format='multipart').json()
        self.assertEqual(p['columns']['file_numbers'], ['FileNo'])
        self.assertEqual(p['columns']['kept'], ['Address', 'Last year fee', 'Remarks', 'Spouse mobile'])
        self.assertEqual(p['columns']['not_imported'], ['SSN', 'Bank account'])
        self.run_import(SHEET)
        lead = Lead.objects.get(name='Ravi Teja')
        self.assertEqual(lead.old_file_nos, 'TP-0459')
        self.assertEqual(lead.import_details, [['Address', '12 Main St, Austin'], ['Last year fee', '$350'], ['Remarks', 'Filed with us 2024'], ['Spouse mobile', '5125550999']])
        self.assertNotIn('123-45-6789', str(lead.import_details) + lead.notes)
        shown = dict(self.as_(self.owner).get(f'/api/leads/{lead.lead_id}').json()['import_details'])
        self.assertEqual(shown['Address'], '12 Main St, Austin')

    def test_a_number_in_an_extra_column_is_hidden_like_the_lead_phone(self):
        self.run_import(SHEET)
        lead = Lead.objects.get(name='Ravi Teja')
        lead.owner = self.anita
        lead.save()
        got = self.as_(self.anita).get(f'/api/leads/{lead.lead_id}').json()
        self.assertNotEqual(dict(got['import_details'])['Spouse mobile'] == '5125550999', got['phone'] != '5125550901')

    def test_an_old_client_already_in_the_crm_gets_the_file_numbers_and_details_added(self):
        self.run_import('Name,Mobile\nRavi Teja,5125550901\n')
        lead = Lead.objects.get(name='Ravi Teja')
        lead.notes = 'Agent note'
        lead.save()
        p = self.as_(self.owner).post('/api/leads/import/preview', {'file': csv_file(SHEET)}, format='multipart').json()
        self.assertEqual((p['counts']['duplicate'], p['adds_to_existing']), (1, 1))
        self.assertNotIn('dup_pk', p['rows'][0])
        r = self.run_import(SHEET)
        self.assertEqual((r['imported'], r['updated']), (0, 1))
        lead.refresh_from_db()
        self.assertEqual((lead.old_file_nos, lead.notes, lead.phone), ('TP-0459', 'Agent note', '5125550901'))
        self.assertEqual(dict(lead.import_details)['Remarks'], 'Filed with us 2024')
        # the same file again changes nothing more
        self.assertEqual(self.run_import(SHEET)['updated'], 0)
        self.assertEqual(Lead.objects.filter(name='Ravi Teja').count(), 1)
