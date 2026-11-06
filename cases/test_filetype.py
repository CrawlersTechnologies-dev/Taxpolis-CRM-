from rest_framework.test import APITestCase

from accounts.models import Profile, Role
from audit.models import AuditEntry
from filing.models import PastFile
from leads.models import Lead, LeadSource
from signin.tokens import issue_token

from . import services
from .models import CaseDocument, FileTypeOption


class FileTypeTests(APITestCase):
    def setUp(self):
        mk = lambda e, r, n: Profile.objects.create(email=e, role=r, full_name=n, status='active')
        self.owner = mk('boss@firm.test', Role.OWNER, 'Boss')
        self.process = mk('nandini@firm.test', Role.PROCESS, 'Nandini P.')
        self.agent = mk('anita@firm.test', Role.CALLER, 'Anita K.')
        self.meera = mk('meera@firm.test', Role.CPA, 'Meera Rao')
        self.suresh = mk('suresh@firm.test', Role.CPA, 'Suresh Iyer')
        self.source = LeadSource.objects.filter(prefix='MT').first() or LeadSource.objects.create(name='Meta Ads', prefix='MT', next_number=1000)
        self.case = self.mk_case(1, 'Ravi Kumar', 'ravi@example.com', '2145550101')
        self.case.review_cpa = self.meera
        self.case.file_no = 'TP-0756'
        self.case.save()

    def mk_case(self, n, name, email, phone, year=2025):
        lead = Lead.objects.create(lead_id=f'MT-22{n:02d}', name=name, email=email, phone=phone, source=self.source, owner=self.agent, created_by=self.owner)
        case, _ = services.get_or_create_case(lead, self.agent, '1040')
        case.tax_year = year
        case.save()
        return case

    def call(self, who, method, path, body=None):
        return getattr(self.client, method)(path, body or {}, format='json', HTTP_AUTHORIZATION='Bearer ' + issue_token(who)[0])

    def url(self, c=None):
        return f'/api/cases/{(c or self.case).case_id}/file-info'

    def test_process_and_the_cpa_on_the_file_set_the_type_others_cannot(self):
        self.assertEqual(self.call(self.process, 'post', self.url(), {'file_types': ['Standard', 'ITIN (W-7)']}).status_code, 200)
        self.case.refresh_from_db()
        self.assertEqual(self.case.file_types, ['Standard', 'ITIN (W-7)'])
        self.assertEqual(self.call(self.meera, 'post', self.url(), {'file_types': ['Itemized']}).status_code, 200)
        self.assertEqual(self.call(self.suresh, 'post', self.url(), {'file_types': ['Standard']}).status_code, 404)  # not his file: not even visible
        self.assertEqual(self.call(self.agent, 'post', self.url(), {'file_types': ['Standard']}).status_code, 403)  # the agent sees the file but may not change it
        billing = Profile.objects.create(email='b@firm.test', role=Role.BILLING, full_name='Bill', status='active')
        self.assertEqual(self.call(billing, 'post', self.url(), {'file_types': ['Standard']}).status_code, 403)
        self.assertEqual(AuditEntry.objects.filter(action='case.file_type').count(), 2)

    def test_a_new_type_becomes_available_to_everyone(self):
        r = self.call(self.process, 'post', self.url(), {'file_types': ['schedule f', 'Standard']})
        self.assertEqual(r.json()['file_types'], ['schedule f', 'Standard'])
        self.assertTrue(FileTypeOption.objects.filter(name='schedule f').exists())
        meta = self.call(self.process, 'get', '/api/cases/meta').json()['file_types']
        for t in ('schedule f', 'ITIN (W-7)', 'Tax planning'):
            self.assertIn(t, meta)
        r = self.call(self.process, 'post', self.url(), {'file_types': ['SCHEDULE F']})  # same name, other spelling: not a second type
        self.assertEqual(r.json()['file_types'], ['schedule f'])
        self.assertEqual(FileTypeOption.objects.count(), 1)
        self.assertEqual(self.call(self.process, 'post', self.url(), {'file_types': ['a<b']}).status_code, 400)
        self.assertEqual(self.call(self.process, 'post', self.url(), {'file_types': ['x' * 41]}).status_code, 400)

    def test_old_file_numbers_are_checked_and_shown_in_the_case(self):
        r = self.call(self.process, 'post', self.url(), {'old_files': ['tp-0310', 'TP-0310', 'TP-0756', 'TP-0200']})
        self.assertEqual(r.json()['old_file_nos'], ['TP-0310', 'TP-0200'])  # upper-cased, no repeats, never its own number
        self.assertEqual(self.call(self.process, 'post', self.url(), {'old_files': ['??']}).status_code, 400)
        d = self.call(self.process, 'get', f'/api/cases/{self.case.case_id}').json()
        self.assertEqual(d['oldFileNos'], ['TP-0310', 'TP-0200'])
        self.assertEqual(self.call(self.process, 'post', self.url(), {'old_files': []}).json()['old_file_nos'], [])

    def test_a_closed_case_cannot_be_changed(self):
        self.case.status = 'closed'
        self.case.save()
        self.assertEqual(self.call(self.owner, 'post', self.url(), {'file_types': ['Standard']}).status_code, 403)

    def test_returning_clients_are_found_by_email_phone_and_name_but_not_by_chance(self):
        old = self.mk_case(2, 'R Kumar', 'ravi@example.com', '2145559999', year=2024)
        old.file_no, old.status = 'TP-0310', 'closed'
        old.save()
        PastFile.objects.create(file_no='TP-0200', name='Someone Else', phone='(214) 555-0101', year=2023, kind='REG')
        PastFile.objects.create(file_no='TP-0150', name='Ravi Kumar', year=2022, kind='REG')
        PastFile.objects.create(file_no='TP-0100', name='Nobody Alike', email='x@y.com', phone='9999999999', year=2022, kind='REG')
        PastFile.objects.create(file_no='TP-0900', name='Ravi Kumar', year=2025, kind='REG')  # same year or later: not "old"
        got = {m['fileNo']: m['why'] for m in self.call(self.process, 'get', self.url()).json()['possible']}
        self.assertEqual(got, {'TP-0310': 'same email', 'TP-0200': 'same phone', 'TP-0150': 'same name'})
        self.call(self.process, 'post', self.url(), {'old_files': ['TP-0310']})
        d = self.call(self.process, 'get', self.url()).json()
        self.assertNotIn('TP-0310', [m['fileNo'] for m in d['possible']])  # already linked
        self.assertEqual([(h['fileNo'], h['current']) for h in d['history']], [('TP-0756', True), ('TP-0310', False)])
        self.assertEqual(d['history'][1]['caseId'], old.case_id)

    def test_agents_do_not_get_the_suggestions(self):
        PastFile.objects.create(file_no='TP-0150', name='Ravi Kumar', year=2022, kind='REG')
        self.case.agent = self.agent
        self.case.save()
        d = self.call(self.agent, 'get', self.url()).json()
        self.assertEqual((d['can_edit'], d['possible']), (False, []))

    def test_search_by_old_file_number_email_and_phone(self):
        self.call(self.process, 'post', self.url(), {'old_files': ['TP-0310']})
        PastFile.objects.create(file_no='TP-0200', old_file_no='TP-0050', name='Ravi Kumar', email='ravi@example.com', phone='(214) 555-0101', year=2023, kind='REG')
        ids = lambda who, q: [c['id'] for c in self.call(who, 'get', '/api/cases?q=' + q).json()['results']]
        self.assertEqual(ids(self.process, 'TP-0310'), [self.case.case_id])
        self.assertEqual(ids(self.process, 'TP-0200'), [self.case.case_id])  # an old-sheet file finds the client's current case
        self.assertEqual(ids(self.process, 'ravi@example.com'), [self.case.case_id])
        self.assertEqual(ids(self.owner, '2145550101'), [self.case.case_id])  # full numbers can be searched only by teams that may see them
        self.assertEqual(ids(self.process, 'TP-9999'), [])
        self.assertEqual(ids(self.meera, 'TP-0310'), [self.case.case_id])

    def test_approve_can_carry_the_type_and_old_numbers(self):
        c = self.mk_case(3, 'Asha Rao', 'asha@example.com', '2145550303')
        CaseDocument.objects.filter(case=c).update(status='approved')
        c.status = 'submitted'
        c.save()
        r = self.call(self.process, 'post', f'/api/cases/{c.case_id}/approve', {'cpa': self.meera.pk, 'file_no': 'TP-0800', 'file_types': ['Itemized'], 'old_files': ['tp-0111']})
        self.assertEqual(r.status_code, 200, r.content)
        c.refresh_from_db()
        self.assertEqual((c.file_types, c.old_file_nos), (['Itemized'], 'TP-0111'))
