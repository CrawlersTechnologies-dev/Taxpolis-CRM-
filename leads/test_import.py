from django.core.files.uploadedfile import SimpleUploadedFile

from work.models import Task

from .models import Lead
from .test_api import LeadApiTestCase

GOOD = """full_name,mobile,email,visa,state,utm_source
Kavya Menon,+1 (512) 555-0187,kavya.m@example.com,H1B,Texas,webinar
Rahul Gupta,+1 (408) 555-0162,rahul.g@example.com,green card,ca,facebook
Vivek Iyer,+1 (617) 555-0135,,OPT,Other,linkedin
"""


def csv_file(text, name='leads.csv'):
    return SimpleUploadedFile(name, text.encode('utf-8'), content_type='text/csv')


class CsvPreviewTests(LeadApiTestCase):
    def preview(self, text, who=None):
        return self.as_(who or self.owner).post('/api/leads/import/preview', {'file': csv_file(text)},
                                                format='multipart')

    def test_good_rows_are_new_and_values_are_matched(self):
        r = self.preview(GOOD).json()
        self.assertEqual(r['counts'], {'rows': 3, 'new': 3, 'duplicate': 0, 'invalid': 0})
        rahul = r['rows'][1]
        self.assertEqual((rahul['visa'], rahul['state']), ('Green card', 'California'))
        self.assertEqual(r['rows'][2]['state'], 'Other')
        self.assertFalse(Lead.objects.filter(name='Kavya Menon').exists(), 'preview must not save')

    def test_duplicates_of_existing_leads_and_within_the_file(self):
        text = GOOD + 'Imran Again,703-555-0101,new@x.com,H1B,Texas\nKavya Twin,5125550187,k2@x.com,H1B,Texas\n'
        rows = self.preview(text).json()['rows']
        self.assertEqual(rows[3]['detail'], f'Duplicate of {self.lead_a.lead_id} Imran Das')
        self.assertEqual(rows[4]['detail'], 'Same person as row 2')

    def test_bad_rows_say_why(self):
        text = ('name,phone,email,visa\nA,5125550111,,H1B\nGood Name,12345,,H1B\n'
                'Good Name,5125550112,not-an-email,H1B\nGood Name,5125550113,,Tourist\n')
        details = [r['detail'] for r in self.preview(text).json()['rows']]
        self.assertEqual(details, ['Missing name', 'Phone needs at least 10 digits', 'Email doesn’t look right',
                                   'Unknown visa “Tourist”'])

    def test_files_we_cannot_use_are_explained(self):
        self.assertIn('no data rows', self.preview('name,phone\n').json()['detail'])
        self.assertIn('couldn’t find a name and phone column', self.preview('who,when\na,b\n').json()['detail'])
        r = self.as_(self.owner).post('/api/leads/import/preview', {}, format='multipart')
        self.assertEqual(r.status_code, 400)

    def test_only_the_owner_can_upload(self):
        for who in [self.anita, self.support, self.compliance]:
            self.assertEqual(self.preview(GOOD, who).status_code, 403, who.role)


class CsvImportTests(LeadApiTestCase):
    def run_import(self, text, assign=''):
        return self.as_(self.owner).post('/api/leads/import', {'file': csv_file(text), 'assign': assign},
                                         format='multipart')

    def test_import_creates_csv_import_leads_and_skips_the_rest(self):
        text = GOOD + 'Imran Again,703-555-0101,,H1B,Texas\nX,1,,H1B,Texas\n'
        r = self.run_import(text).json()
        self.assertEqual((r['imported'], r['skipped']), (3, 2))
        self.assertEqual(r['lead_ids'], ['IMP-1000', 'IMP-1001', 'IMP-1002'])
        kavya = Lead.objects.get(lead_id='IMP-1000')
        self.assertIsNone(kavya.owner)
        self.assertTrue(kavya.events.first().text.startswith('Imported from leads.csv by Upaad'))

    def test_import_and_give_everything_to_one_agent(self):
        self.run_import(GOOD, assign=str(self.dev.id))
        self.assertEqual(Lead.objects.filter(lead_id__startswith='IMP-', owner=self.dev).count(), 3)
        self.assertEqual(Task.objects.filter(assignee=self.dev, title__startswith='First call').count(), 3)

    def test_split_evenly_between_agents(self):
        self.run_import(GOOD, assign='split')
        owners = list(Lead.objects.filter(lead_id__startswith='IMP-').order_by('id').values_list('owner__full_name',
                                                                                                flat=True))
        self.assertEqual(sorted(set(owners)), ['Anita K.', 'Dev S.'])

    def test_bad_agent_choice_imports_nothing(self):
        self.assertEqual(self.run_import(GOOD, assign=str(self.support.id)).status_code, 400)
        self.assertFalse(Lead.objects.filter(lead_id__startswith='IMP-').exists())

    def test_importing_the_same_file_twice_adds_nothing_new(self):
        self.run_import(GOOD)
        r = self.run_import(GOOD).json()
        self.assertEqual((r['imported'], r['skipped']), (0, 3))

    def test_sample_file_downloads(self):
        r = self.as_(self.owner).get('/api/leads/import/sample')
        self.assertEqual(r['Content-Type'], 'text/csv; charset=utf-8')
        self.assertIn(b'full_name,mobile,email,visa,state', r.content)
        self.assertEqual(self.as_(self.anita).get('/api/leads/import/sample').status_code, 403)
