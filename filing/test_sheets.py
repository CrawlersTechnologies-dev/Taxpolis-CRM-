import json

from accounts.models import Profile, Role
from audit.models import AuditEntry
from cases.models import CaseStatus
from leads.models import Lead, LeadSource

from .models import PastFile
from .sheets import sample, tax_year_now

NOW = tax_year_now()  # the season being filed now; the tests work out every year from it
PAST = NOW - 1
SAMPLE = sample()
from .test_admin_tools import AdminToolsTestCase, issue_token

HEAD = 'LEAD ID\tOLD FILE NO\tFILE NO\tSTAFF\tDATE\tNAME\tCONTACT\tMAIL\tREMARKS\tREFERRED BY\tREFUND STATUS\tEFILE STATUS\n'


class SheetImportTests(AdminToolsTestCase):
    def setUp(self):
        super().setUp()
        for prefix, name in (('REF', 'Referral'), ('EX', 'Existing client'), ('HUB', 'HubSpot'), ('IMP', 'CSV import')):
            LeadSource.objects.get_or_create(prefix=prefix, defaults={'name': name, 'next_number': 100})
        self.vivek = Profile.objects.create(email='vivek@sh.test', role=Role.CALLER, full_name='Vivek D.', status='active')

    def send(self, who, path, body):
        return self.client.post(path, body, format='json', HTTP_AUTHORIZATION='Bearer ' + issue_token(who)[0])

    def check(self, text, who=None):
        return self.send(who or self.owner, '/api/admin/sheet-import/check', {'text': text})

    def run_import(self, text, **extra):
        return self.send(self.owner, '/api/admin/sheet-import', {'text': text, **extra})

    def row(self, lead='', old='', file='', staff='VIVEK', date=f'09-03-{NOW}', name='Test Person', phone='4787100001', mail='t@example.com', filing=f'REG-{PAST}', ref='', refund='REFUND', efile='E FILING DONE'):
        return f'{lead}\t{old}\t{file}\t{staff}\t{date}\t{name}\t{phone}\t{mail}\t{filing}\t{ref}\t{refund}\t{efile}\n'

    def test_the_sample_sheet_is_understood_and_checked(self):
        d = self.check(SAMPLE).json()
        self.assertEqual(d['map']['name'], 'NAME')
        self.assertEqual(d['map']['old'], 'OLD FILE NO')
        self.assertEqual(d['map']['file'], 'FILE NO')
        self.assertEqual((len(d['rows']), d['ready'], d['archive'], d['leads']), (4, 4, 2, 2))
        first = d['rows'][0]
        self.assertEqual((first['file'], first['old'], first['kind'], first['year'], first['refund'], first['action']), ('TP-0359', 'TP-0459', 'REG', PAST, 'refund', 'archive'))
        self.assertEqual((d['rows'][1]['kind'], d['rows'][1]['refund']), ('LLC', 'due'))
        self.assertEqual(d['rows'][2]['action'], 'lead')

    def test_importing_adds_past_files_and_leads(self):
        r = self.run_import(SAMPLE)
        self.assertEqual((r.status_code, r.json()), (200, {'archived': 2, 'leads': 2, 'skipped': 0}))
        p = PastFile.objects.get(file_no='TP-0359')
        self.assertEqual((p.old_file_no, p.kind, p.year, p.refund, p.referred_by, str(p.filed_on)), ('TP-0459', 'REG', PAST, 'refund', 'ARJUN PARDASANI', f'{NOW}-03-09'))
        self.assertIn('Old file no TP-0459', p.note)
        lead = Lead.objects.get(lead_id='MT-1450')
        self.assertEqual((lead.name, lead.source.prefix, lead.status), ('PAVAN AKSHAY ABHANGE', 'MT', 'new'))
        self.assertTrue(Lead.objects.filter(lead_id='HUB-33941').exists())
        self.assertTrue(AuditEntry.objects.filter(action='admin.sheet_import').exists())

    def test_imported_files_appear_in_the_archive_and_the_export(self):
        self.run_import(SAMPLE)
        d = self.client.get('/api/admin/filed-archive', HTTP_AUTHORIZATION='Bearer ' + issue_token(self.owner)[0]).json()
        by = {r['file_no']: r for r in d['rows']}
        self.assertEqual((by['TP-0359']['ret'], by['TP-0359']['refund'], by['TP-0364']['ret']), (f'REG-{PAST}', 'refund', f'LLC-{PAST}'))
        self.assertEqual(d['refunds']['due'], 'Due')
        one = self.client.get(f'/api/admin/filed-archive/{by["TP-0359"]["id"]}', HTTP_AUTHORIZATION='Bearer ' + issue_token(self.owner)[0])
        self.assertEqual((one.status_code, one.json()['name']), (200, 'Nagisetty hari kalyan'))
        self.assertEqual(self.client.get('/api/admin/filed-archive/PAST-9999', HTTP_AUTHORIZATION='Bearer ' + issue_token(self.owner)[0]).status_code, 404)
        out = self.client.get('/api/admin/filed-archive/export?type=json', HTTP_AUTHORIZATION='Bearer ' + issue_token(self.owner)[0])
        self.assertIn('TP-0359', [r['file_no'] for r in json.loads(out.content)])

    def test_bad_rows_are_flagged_and_skipped(self):
        TEXT = HEAD + self.row(name='', file='TP-1') + self.row(file='') + self.row(file='TP-2', mail='nope') + self.row(file='TP-3', name='Good One')
        d = self.check(TEXT).json()
        self.assertEqual([r['issues'] for r in d['rows']], [['No name'], ['A filed return needs a file no'], ['Email looks wrong'], []])
        r = self.run_import(TEXT)
        self.assertEqual(r.json(), {'archived': 1, 'leads': 0, 'skipped': 3})

    def test_file_numbers_already_in_the_crm_or_repeated_are_refused(self):
        self.case.file_no = 'TP-5000'
        self.case.save()
        self.run_import(HEAD + self.row(file='TP-6000'))
        d = self.check(HEAD + self.row(file='TP-5000') + self.row(file='TP-6000') + self.row(file='TP-7000') + self.row(file='TP-7000', name='Other')).json()
        self.assertEqual([r['issues'] for r in d['rows']], [['File no already in the CRM'], ['File no already in the CRM'], [], ['File no repeated in this sheet']])

    def test_lead_rows_are_checked_for_phone_source_and_duplicates(self):
        existing = Lead.objects.create(lead_id='MT-2999', name='Already Here', phone='9995550000', email='here@example.com', source=LeadSource.objects.get(prefix='MT'), owner=self.agent)
        TEXT = (HEAD + self.row(lead='MT-3001', phone='123', filing=f'REG-{NOW}', efile='', refund='')
                + self.row(lead='ZZ-1', filing=f'REG-{NOW}', efile='', refund='', phone='4045550001', mail='z@example.com')
                + self.row(lead='MT-2999', filing=f'REG-{NOW}', efile='', refund='', phone='4045550002', mail='y@example.com')
                + self.row(lead='MT-3002', filing=f'REG-{NOW}', efile='', refund='', phone=existing.phone, mail='w@example.com')
                + self.row(lead='MT-3003', filing=f'REG-{NOW}', efile='', refund='', phone='4045550003', mail='a@example.com')
                + self.row(lead='MT-3004', filing=f'REG-{NOW}', efile='', refund='', phone='4045550003', mail='b@example.com'))
        issues = [r['issues'] for r in self.check(TEXT).json()['rows']]
        self.assertEqual(issues[0], ['Phone needs 10 digits'])
        self.assertEqual(issues[1], ['No lead source with prefix ZZ'])
        self.assertEqual(issues[2], ['Lead ID already exists'])
        self.assertEqual(issues[3], ['Already lead MT-2999'])
        self.assertEqual(issues[4], [])
        self.assertEqual(issues[5], ['Same phone as an earlier row'])

    def test_a_lead_without_an_id_gets_one_from_the_import_source(self):
        self.run_import(HEAD + self.row(lead='', filing=f'REG-{NOW}', efile='', refund='', phone='4045550009', mail='n@example.com'))
        self.assertTrue(Lead.objects.filter(lead_id__startswith='IMP-', phone='4045550009').exists())

    def test_the_staff_name_assigns_the_agent_and_leads_can_be_left_out(self):
        self.run_import(HEAD + self.row(lead='MT-3100', staff='VIVEK/AJAY', filing=f'REG-{NOW}', efile='', refund='', phone='4045550010', mail='q@example.com'))
        self.assertEqual(Lead.objects.get(lead_id='MT-3100').owner, self.vivek)
        r = self.run_import(HEAD + self.row(lead='MT-3101', filing=f'REG-{NOW}', efile='', refund='', phone='4045550011', mail='r@example.com'), make_leads=False)
        self.assertEqual(r.json(), {'archived': 0, 'leads': 0, 'skipped': 1})
        self.assertFalse(Lead.objects.filter(lead_id='MT-3101').exists())

    def test_the_server_checks_again_so_a_stale_preview_cannot_import_a_bad_row(self):
        text = HEAD + self.row(file='TP-8000')
        self.check(text)
        self.run_import(text)
        again = self.run_import(text)  # the same sheet pasted twice
        self.assertEqual(again.json(), {'archived': 0, 'leads': 0, 'skipped': 1})
        self.assertEqual(PastFile.objects.filter(file_no='TP-8000').count(), 1)

    def test_bad_input_and_permissions(self):
        self.assertEqual(self.check('only one line').status_code, 400)
        self.assertEqual(self.send(self.owner, '/api/admin/sheet-import/check', {'text': 5}).status_code, 400)
        self.assertEqual(self.check('a' * 500_000).status_code, 400)
        for who in (self.agent, self.cpa, self.billing):
            self.assertEqual(self.check(SAMPLE, who).status_code, 403)
            self.assertEqual(self.send(who, '/api/admin/sheet-import', {'text': SAMPLE}).status_code, 403)
        self.assertFalse(PastFile.objects.exists())

    def test_comma_separated_sheets_work_too(self):
        text = f'Lead ID,File No,Staff,Date,Name,Contact,Mail,Remarks,Efile Status\n,TP-9100,VIVEK,10-03-{NOW},Comma Person,4045550020,c@example.com,REG-{PAST},E FILING DONE\n'
        d = self.check(text).json()
        self.assertEqual((d['ready'], d['rows'][0]['file']), (1, 'TP-9100'))
