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
        self.assertTrue(rows[4]['detail'].startswith('Same mobile as row 2'), rows[4]['detail'])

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
        self.assertIn(b'Lead ID,Name,Mobile,Email,Alternate mobile,Alternate email,Visa,State,Source', r.content)
        self.assertEqual(self.as_(self.anita).get('/api/leads/import/sample').status_code, 403)


class CsvLeadIdTests(LeadApiTestCase):
    """The file may bring its own Lead IDs; blank cells still get one made by the CRM."""

    def preview(self, text):
        return self.as_(self.owner).post('/api/leads/import/preview', {'file': csv_file(text)}, format='multipart').json()

    def run_import(self, text, assign=''):
        return self.as_(self.owner).post('/api/leads/import', {'file': csv_file(text), 'assign': assign}, format='multipart')

    def test_ids_in_the_file_are_used_as_given_and_blank_ones_are_made(self):
        text = ('Lead ID,name,mobile,email,visa,state\n'
                'TP-5001,Kavya Menon,+1 (512) 555-0187,kavya.m@example.com,H1B,Texas\n'
                ',Rahul Gupta,+1 (408) 555-0162,rahul.g@example.com,H1B,California\n'
                'tp-5003,Vivek Iyer,+1 (617) 555-0135,,OPT,Other\n')
        r = self.run_import(text).json()
        self.assertEqual((r['imported'], r['skipped']), (3, 0))
        self.assertEqual(r['lead_ids'], ['TP-5001', 'IMP-1000', 'TP-5003'])  # IDs are kept in file order; lowercase is tidied
        self.assertEqual(Lead.objects.get(lead_id='TP-5001').name, 'Kavya Menon')
        self.assertEqual(Lead.objects.get(lead_id='IMP-1000').name, 'Rahul Gupta')

    def test_preview_shows_the_id_each_row_will_get(self):
        rows = self.preview('lead_id,name,mobile\nTP-1,A Person,5125550111\n,B Person,5125550112\n')['rows']
        self.assertEqual([r['lead_id'] for r in rows], ['TP-1', ''])
        self.assertEqual([r['result'] for r in rows], ['new', 'new'])

    def test_an_id_that_is_already_used_is_refused_for_that_row_only(self):
        text = f'lead id,name,mobile\n{self.lead_a.lead_id},New Person,5125550111\nTP-7,Other Person,5125550112\n'
        rows = self.preview(text)['rows']
        self.assertEqual(rows[0]['result'], 'invalid')
        self.assertEqual(rows[0]['detail'], f'Lead ID {self.lead_a.lead_id} is already used by {self.lead_a.name}')
        self.assertEqual(rows[1]['result'], 'new')
        r = self.run_import(text).json()
        self.assertEqual((r['imported'], r['skipped'], r['lead_ids']), (1, 1, ['TP-7']))

    def test_the_same_id_twice_in_the_file_keeps_the_first_row(self):
        rows = self.preview('lead id,name,mobile\nTP-9,First Person,5125550111\nTP-9,Second Person,5125550112\n')['rows']
        self.assertEqual([r['result'] for r in rows], ['new', 'invalid'])
        self.assertEqual(rows[1]['detail'], 'Lead ID TP-9 is also in row 2')

    def test_an_id_in_the_wrong_shape_is_refused_with_an_example(self):
        for bad in ('1001', 'TP1001', 'TOOLONGX-1', 'TP-', 'TP-12345678', 'T P-1'):
            row = self.preview(f'lead id,name,mobile\n{bad},A Person,5125550111\n')['rows'][0]
            self.assertEqual(row['result'], 'invalid', bad)
            self.assertIn('should look like MT-1024', row['detail'])

    def test_a_row_that_is_a_duplicate_person_is_still_skipped_whatever_its_id(self):
        rows = self.preview(f'lead id,name,mobile\nTP-20,Same Person,{self.lead_a.phone}\n')['rows']
        self.assertEqual(rows[0]['result'], 'duplicate')

    def test_header_spellings_are_recognised_but_other_columns_are_not_mistaken_for_it(self):
        for head in ('Lead ID', 'lead_id', 'LeadID', 'ID', 'Lead No'):
            self.assertEqual(self.preview(f'{head},name,mobile\nTP-30,A Person,5125550111\n')['rows'][0]['lead_id'], 'TP-30', head)
        row = self.preview('paid,name,mobile\nyes,A Person,5125550111\n')['rows'][0]
        self.assertEqual(row['lead_id'], '')

    def test_an_id_in_the_imp_range_never_clashes_with_the_ids_the_crm_makes(self):
        text = 'lead id,name,mobile\n,A Person,5125550111\nIMP-1000,B Person,5125550112\n,C Person,5125550113\n'
        r = self.run_import(text).json()
        self.assertEqual(r['lead_ids'], ['IMP-1001', 'IMP-1000', 'IMP-1002'])
        self.assertEqual(Lead.objects.filter(lead_id__startswith='IMP-').count(), 3)

    def test_nothing_changes_for_a_file_without_the_column(self):
        r = self.run_import(GOOD).json()
        self.assertEqual(r['lead_ids'], ['IMP-1000', 'IMP-1001', 'IMP-1002'])

    def test_ids_work_with_assigning_and_the_history_line(self):
        r = self.run_import('lead id,name,mobile\nTP-40,A Person,5125550111\n', assign=str(self.anita.pk)).json()
        lead = Lead.objects.get(lead_id=r['lead_ids'][0])
        self.assertEqual(lead.owner, self.anita)
        self.assertTrue(any(e.text.startswith('Imported from leads.csv') for e in lead.events.all()))

    def test_an_excel_file_can_bring_ids_too(self):
        import xlsxio
        raw = xlsxio.build(['Lead ID', 'Name', 'Mobile'], [['TP-50', 'A Person', '5125550111']], 'Leads')
        upload = SimpleUploadedFile('leads.xlsx', raw, content_type='application/octet-stream')
        r = self.as_(self.owner).post('/api/leads/import', {'file': upload, 'assign': ''}, format='multipart').json()
        self.assertEqual(r['lead_ids'], ['TP-50'])
