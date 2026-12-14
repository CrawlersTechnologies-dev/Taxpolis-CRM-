from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APITestCase

from accounts.models import Profile, Role
from audit.models import AuditEntry
from cases.models import Case, CaseStatus
from leads.models import Lead, LeadSource
from signin.tokens import issue_token

from .models import ClientInvite

HEAD = 'Name,Mobile,Email,Alternate mobile,Alternate email,File no,Old file no,Tax year\n'


def sheet(rows, name='existing.csv'):
    return SimpleUploadedFile(name, (HEAD + rows).encode(), content_type='text/csv')


class ExistingClientsTests(APITestCase):
    def setUp(self):
        mk = lambda e, r, n: Profile.objects.create(email=e, role=r, full_name=n, status='active')
        self.owner, self.agent = mk('boss@ex.test', Role.OWNER, 'Boss'), mk('anita@ex.test', Role.CALLER, 'Anita K.')
        src = LeadSource.objects.filter(prefix='MT').first() or LeadSource.objects.create(name='Meta Ads', prefix='MT', next_number=1000)
        self.kavya = Lead.objects.create(lead_id='MT-2400', name='Kavya Menon', email='kavya@ex.test', email_key='kavya@ex.test', phone='5125550187',
                                         phone_key='5125550187', source=src, owner=self.agent, created_by=self.owner)
        self.kcase = Case.objects.create(case_id='TX-9400', file_no='TP-0310', lead=self.kavya, status=CaseStatus.CLOSED, old_file_nos='OLD-1')

    def go(self, who, path, data=None, fmt='multipart'):
        self.client.credentials(HTTP_AUTHORIZATION='Bearer ' + issue_token(who)[0])
        return self.client.post('/api/' + path, data or {}, format=fmt)

    def preview(self, rows):
        r = self.go(self.owner, 'admin/existing-clients/preview', {'file': sheet(rows)})
        self.assertEqual(r.status_code, 200, r.content)
        return {x['name']: x for x in r.json()['rows']}

    def test_each_row_is_new_updated_held_or_refused(self):
        rows = self.preview(
            'Kavya M,5125550187,KAVYA@ex.test,,,TP-0999,,2024\n'          # email matches Kavya: update, name differs
            'Rahul Gupta,4085550162,rahul@ex.test,,,TP-0400,,2024\n'  # new
            'Mixed Person,5125550187,rahul@ex.test,,,,,\n'       # mobile is Kavya's, email is... checked below
            'Old Number,2145550000,,,,,OLD-1,\n'                 # matched by an old file number
            'Bad,12,,,,,,\n')
        self.assertEqual(rows['Kavya M']['result'], 'update')
        self.assertTrue(any('Name differs' in n for n in rows['Kavya M']['notes']))
        self.assertTrue(any('TP-0999 is added as an old file number' in n for n in rows['Kavya M']['notes']))
        self.assertEqual(rows['Rahul Gupta']['result'], 'new')
        self.assertEqual(rows['Old Number']['result'], 'update')
        self.assertEqual(rows['Bad']['result'], 'invalid')

    def test_a_row_that_points_at_two_different_clients_is_held(self):
        other = Lead.objects.create(lead_id='MT-2401', name='Other', email='o@ex.test', email_key='o@ex.test', phone='2145550111', phone_key='2145550111',
                                    source=self.kavya.source, created_by=self.owner)
        r = self.preview('Someone,5125550187,o@ex.test,,,,,\n')['Someone']
        self.assertEqual(r['result'], 'conflict')
        self.assertIn(other.lead_id, r['detail'])
        out = self.go(self.owner, 'admin/existing-clients/import', {'file': sheet('Someone,5125550187,o@ex.test,,,,,\n')}).json()
        self.assertEqual((out['new'], out['updated'], out['skipped']), (0, 0, 1))

    def test_import_adds_clients_with_closed_files_and_only_fills_blanks(self):
        r = self.go(self.owner, 'admin/existing-clients/import', {'file': sheet(
            'Kavya Menon,9998887777,kavya@ex.test,4085550001,alt@ex.test,TP-0777,OLD-9,2024\n'
            'Rahul Gupta,4085550162,rahul@ex.test,,,TP-0400,2019/55,2024\n'
            'Odd Number,4085550199,odd@ex.test,,,A 12.2020,,2023\n')})
        self.assertEqual(r.json()['new'], 2)
        self.assertEqual(r.json()['updated'], 1)
        self.kavya.refresh_from_db()
        self.assertEqual((self.kavya.phone, self.kavya.alt_phone, self.kavya.alt_email), ('5125550187', '4085550001', 'alt@ex.test'))  # phone kept, blanks filled
        self.kcase.refresh_from_db()
        self.assertEqual(self.kcase.file_no, 'TP-0310')
        self.assertEqual(self.kcase.old_file_nos.split(','), ['OLD-1', 'OLD-9', 'TP-0777'])
        rahul = Case.objects.get(lead__name='Rahul Gupta')
        self.assertEqual((rahul.file_no, rahul.status, rahul.tax_year, rahul.old_file_nos), ('TP-0400', CaseStatus.CLOSED, 2024, '2019/55'))
        odd = Case.objects.get(lead__name='Odd Number')
        self.assertTrue(odd.file_no.startswith('TP-'))
        self.assertEqual(odd.old_file_nos, 'A 12.2020')  # an older format is kept as an old number
        self.assertEqual(Lead.objects.get(name='Rahul Gupta').source.name, 'Existing client')
        # a second upload of the same sheet adds nothing new
        again = self.go(self.owner, 'admin/existing-clients/import', {'file': sheet('Rahul Gupta,4085550162,rahul@ex.test,,,TP-0400,,2024\n')}).json()
        self.assertEqual((again['new'], Case.objects.filter(lead__name='Rahul Gupta').count()), (0, 1))
        self.assertTrue(AuditEntry.objects.filter(action='portal.clients_import').exists())

    def test_an_imported_client_can_get_a_sign_in_code(self):
        from . import auth
        self.go(self.owner, 'admin/existing-clients/import', {'file': sheet('Rahul Gupta,4085550162,rahul@ex.test,,,TP-0400,,2024\n')})
        self.assertIsNotNone(auth.client_profile('rahul@ex.test'))

    def test_only_the_owner_can_use_it(self):
        for who in (self.agent,):
            self.assertEqual(self.go(who, 'admin/existing-clients/preview', {'file': sheet('A B,5125550000,,,,,,\n')}).status_code, 403)
            self.client.credentials(HTTP_AUTHORIZATION='Bearer ' + issue_token(who)[0])
            self.assertEqual(self.client.get('/api/admin/client-logins').status_code, 403)

    def test_search_finds_a_client_by_name_file_number_old_number_email_or_mobile(self):
        self.client.credentials(HTTP_AUTHORIZATION='Bearer ' + issue_token(self.owner)[0])
        for q in ('kavya', 'TP-0310', 'OLD-1', 'kavya@ex', '555-0187', '5125550187', 'MT-2400'):
            names = [c['name'] for c in self.client.get('/api/admin/client-logins', {'q': q}).json()['clients']]
            self.assertEqual(names, ['Kavya Menon'], q)

    def test_invites_are_sent_once_logged_and_tracked(self):
        self.go(self.owner, 'admin/existing-clients/import', {'file': sheet('Rahul Gupta,4085550162,rahul@ex.test,,,TP-0400,,2024\nNo Email,4085550100,,,,TP-0401,,2024\n')})
        self.client.credentials(HTTP_AUTHORIZATION='Bearer ' + issue_token(self.owner)[0])
        states = {c['name']: c['state'] for c in self.client.get('/api/admin/client-logins').json()['clients']}
        self.assertEqual((states['Rahul Gupta'], states['No Email']), ('not_invited', 'no_email'))
        out = self.go(self.owner, 'admin/client-logins/invite', {'all_not_invited': True}, 'json').json()
        self.assertEqual((out['sent'], out['skipped']), (2, 1))  # Kavya and Rahul; the one with no email is skipped
        self.assertEqual(len(mail.outbox), 2)
        self.assertIn('rahul@ex.test', [m.to[0] for m in mail.outbox])
        self.assertNotIn('code is', mail.outbox[0].body)  # no code or secret is put in the invite
        again = self.go(self.owner, 'admin/client-logins/invite', {'all_not_invited': True}, 'json').json()
        self.assertEqual(again['sent'], 0)  # nobody is invited twice by "all"
        one = self.go(self.owner, 'admin/client-logins/invite', {'lead_ids': ['MT-2400']}, 'json').json()
        self.assertEqual(one['sent'], 1)  # a chosen client can be re-sent
        self.assertEqual(ClientInvite.objects.filter(lead=self.kavya).count(), 2)
        states = {c['name']: c['state'] for c in self.client.get('/api/admin/client-logins').json()['clients']}
        self.assertEqual(states['Rahul Gupta'], 'invited')

    def test_the_sample_sheet_downloads_and_reads_back_as_all_new(self):
        self.client.credentials(HTTP_AUTHORIZATION='Bearer ' + issue_token(self.owner)[0])
        r = self.client.get('/api/admin/existing-clients/sample')
        self.assertEqual(r.status_code, 200)
        up = SimpleUploadedFile('s.xlsx', r.content, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        rows = self.go(self.owner, 'admin/existing-clients/preview', {'file': up}).json()['rows']
        self.assertEqual([x['name'] for x in rows], ['Kavya Menon', 'Rahul Gupta'])
        self.assertEqual(rows[0]['result'], 'update')  # Kavya is already in this test's data; Rahul is new
        self.assertEqual(rows[1]['result'], 'new')
