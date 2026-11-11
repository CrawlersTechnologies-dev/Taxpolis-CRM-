import tempfile
from datetime import timedelta
from pathlib import Path

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient, APITestCase

from accounts.models import Profile, Role
from audit.models import AuditEntry
from cases.models import Case, CaseDocument
from filing.models import PastFile
from leads.models import Lead, LeadSource
from messaging.models import ClientMessage
from signin.tokens import issue_token
from tickets.models import Ticket, TicketMessage
from work.models import Notification

PDF = b'%PDF-1.4\n1 0 obj\n<<>>\nendobj\n' + b'x' * 200
JPG = b'\xff\xd8\xff\xe0' + b'z' * 100


@override_settings(PRIVATE_FILES_DIR=Path(tempfile.mkdtemp(prefix='tx-private-')))
class PortalExtraBase(APITestCase):
    def setUp(self):
        cache.clear()
        mk = lambda e, r, n: Profile.objects.create(email=e, role=r, full_name=n, status='active')
        self.owner = mk('boss@firm.test', Role.OWNER, 'Boss')
        self.agent = mk('anita@firm.test', Role.CALLER, 'Anita K.')
        self.process = mk('nandini@firm.test', Role.PROCESS, 'Nandini P.')
        self.cpa = mk('meera@firm.test', Role.CPA, 'Meera Rao')
        self.client_user = mk('ravi@example.com', Role.CLIENT, 'Ravi Kumar')
        src = LeadSource.objects.get(prefix='MT')
        self.lead = Lead.objects.create(name='Ravi Kumar', email='ravi@example.com', phone='2145550101', source=src, owner=self.agent)
        self.case = Case.objects.create(case_id='TX-9800', lead=self.lead, agent=self.agent, review_cpa=self.cpa, file_no='TP-0980', status='link_shared', tax_year=2025)
        self.api = APIClient()

    def c(self, method, path, body=None, **kw):
        return getattr(self.api, method)(path, body, HTTP_AUTHORIZATION='Bearer ' + issue_token(self.client_user, aal='aal1')[0], **kw)

    def add(self, name='1099-B from Robinhood', files=None, **extra):
        files = files if files is not None else [SimpleUploadedFile('a.pdf', PDF)]
        return self.c('post', f'/api/portal/cases/{self.case.case_id}/documents', {'name': name, 'files': files, **extra}, format='multipart')


class AddDocumentTests(PortalExtraBase):
    def test_a_client_adds_a_document_with_two_files(self):
        r = self.add(files=[SimpleUploadedFile('a.pdf', PDF), SimpleUploadedFile('b.jpg', JPG)], note='second employer')
        self.assertEqual((r.status_code, r.json()['added']), (201, 2), r.content)
        docs = list(CaseDocument.objects.filter(case=self.case, added_by_client=True).order_by('pk'))
        self.assertEqual([(d.name, d.status, d.optional, d.via) for d in docs], [('1099-B from Robinhood · 1 of 2', 'uploaded', True, 'Client portal'), ('1099-B from Robinhood · 2 of 2', 'uploaded', True, 'Client portal')])
        self.assertTrue(self.case.history.filter(by_client=True, text__contains='added 2 files for “1099-B from Robinhood” · second employer (from the portal)').exists())
        self.assertTrue(AuditEntry.objects.filter(action='portal.add_doc').exists())
        self.assertFalse(Notification.objects.filter(text__contains='after submitting').exists())  # still at the link stage: no "check it" alert (the agent only hears the normal upload activity)

    def test_after_submitting_the_team_is_told(self):
        self.case.status = 'submitted'
        self.case.save()
        self.assertEqual(self.add().status_code, 201)
        for who in (self.agent, self.process, self.cpa):
            self.assertTrue(Notification.objects.filter(recipient=who, text__contains='after submitting').exists(), who.role)

    def test_open_until_the_return_is_filed(self):
        for st in ('cpa_review', 'invoiced', 'in_progress', 'esign'):
            self.case.status = st
            self.case.save()
            self.assertEqual(self.add(name=f'Doc {st}').status_code, 201, st)
        self.case.status = 'filed'
        self.case.save()
        self.assertEqual(self.add().status_code, 400)

    def test_bad_input_saves_nothing(self):
        for kw in ({'name': ''}, {'name': 'x' * 61}, {'name': 'SSN 123-45-6789'}, {'files': []}, {'files': [SimpleUploadedFile('a.pdf', b'not a pdf')]},
                   {'files': [SimpleUploadedFile('a.exe', PDF)]}, {'files': [SimpleUploadedFile('a.pdf', b'')]},
                   {'files': [SimpleUploadedFile('a.pdf', PDF), SimpleUploadedFile('b.pdf', b'bad')]}):
            self.assertEqual(self.add(**kw).status_code, 400, kw)
        self.assertEqual(CaseDocument.objects.count(), 0)  # even the good first file of the last try was not kept
        self.assertEqual(self.add(files=[SimpleUploadedFile(f'{i}.pdf', PDF) for i in range(11)]).status_code, 400)

    def test_only_the_clients_own_case(self):
        other = Profile.objects.create(email='other@example.com', role=Role.CLIENT, full_name='Other', status='active')
        r = self.api.post(f'/api/portal/cases/{self.case.case_id}/documents', {'name': 'x y', 'files': [SimpleUploadedFile('a.pdf', PDF)]}, format='multipart',
                          HTTP_AUTHORIZATION='Bearer ' + issue_token(other, aal='aal1')[0])
        self.assertEqual(r.status_code, 404)
        self.assertEqual(APIClient().post(f'/api/portal/cases/{self.case.case_id}/documents', {}, format='multipart').status_code, 401)


class FilingSwitcherTests(PortalExtraBase):
    def test_the_filing_that_needs_action_comes_first(self):
        old = Lead.objects.create(name='Ravi Kumar', email='ravi@example.com', phone='2145550101', source=LeadSource.objects.get(prefix='MT'))
        # a second filing (amendment of the earlier year) that is waiting for payment
        Case.objects.create(case_id='TX-9801', lead=old, agent=self.agent, status='invoiced', tax_year=2024)
        self.case.status = 'in_progress'
        self.case.save()
        d = self.c('get', '/api/portal/case').json()
        self.assertEqual([(c['id'], c['needs_action']) for c in d['cases']], [('TX-9801', True), ('TX-9800', False)])
        self.case.status = 'link_shared'
        self.case.save()
        d = self.c('get', '/api/portal/case').json()
        self.assertEqual([c['id'] for c in d['cases']], ['TX-9800', 'TX-9801'])  # both need action: newest year first


class InboxTests(PortalExtraBase):
    def setUp(self):
        super().setUp()
        ClientMessage.objects.create(lead=self.lead, channel='email', direction='out', subject='Your invoice', body='Pay here', delivery='sent')
        ClientMessage.objects.create(lead=self.lead, channel='sms', direction='out', body='text', delivery='sent')  # not an email: not shown
        ClientMessage.objects.create(lead=self.lead, channel='email', direction='out', subject='Failed', body='x', delivery='failed')
        self.t = Ticket.objects.create(lead=self.lead, subject='Refund?', channel='Portal', category='Refund status', source=Ticket.Source.CLIENT, raised_by=self.client_user)
        TicketMessage.objects.create(ticket=self.t, kind=TicketMessage.Kind.CLIENT, text='Where is it?', at=self.t.created_at)
        TicketMessage.objects.create(ticket=self.t, kind=TicketMessage.Kind.AGENT, text='It was accepted', at=timezone.now(), by=self.owner)

    def test_emails_and_replies_with_unread_counts(self):
        d = self.c('get', '/api/portal/inbox').json()
        self.assertEqual(sorted(i['kind'] for i in d['items']), ['mail', 'reply'])
        self.assertEqual(d['unread'], 2)
        self.assertNotIn('Where is it?', str(d))  # the client's own words are not "from Taxpolis"

    def test_opening_it_marks_everything_read_and_new_items_count_again(self):
        self.c('post', '/api/portal/inbox')
        self.assertEqual(self.c('get', '/api/portal/inbox').json()['unread'], 0)
        from datetime import timedelta  # the Windows clock ticks about every 15 ms, so make the new message clearly later
        ClientMessage.objects.create(lead=self.lead, channel='email', direction='out', subject='Another', body='y', delivery='sent', at=timezone.now() + timedelta(seconds=1))
        self.assertEqual(self.c('get', '/api/portal/inbox').json()['unread'], 1)

    def test_a_resolved_ticket_shows_and_other_clients_see_nothing_of_it(self):
        Ticket.objects.filter(pk=self.t.pk).update(status='closed', closed_at=timezone.now())
        kinds = [i['kind'] for i in self.c('get', '/api/portal/inbox').json()['items']]
        self.assertIn('resolved', kinds)
        other = Profile.objects.create(email='other@example.com', role=Role.CLIENT, full_name='Other', status='active')
        r = self.api.get('/api/portal/inbox', HTTP_AUTHORIZATION='Bearer ' + issue_token(other, aal='aal1')[0])
        self.assertEqual(r.json(), {'items': [], 'unread': 0})


class PreviousYearsTests(PortalExtraBase):
    def test_closed_cases_and_old_sheet_files_are_listed_newest_first(self):
        l2 = Lead.objects.create(name='Ravi Kumar', email='ravi@example.com', phone='2145550101', source=LeadSource.objects.get(prefix='MT'))
        old = Case.objects.create(case_id='TX-9700', lead=l2, file_no='TP-0310', status='closed', tax_year=2024, refund_status='refund', closed_at=timezone.now() - timedelta(days=200))
        CaseDocument.objects.create(case=old, name='W-2', status='approved', file='w2.pdf')
        CaseDocument.objects.create(case=old, name='Prior-year return', status='missing')
        PastFile.objects.create(file_no='TP-0100', name='Ravi Kumar', email='ravi@example.com', year=2022, kind='REG', refund='due')
        PastFile.objects.create(file_no='TP-0310', name='Ravi Kumar', email='ravi@example.com', year=2024, kind='REG')  # same file as the closed case
        PastFile.objects.create(file_no='TP-0900', name='Ravi Kumar', email='ravi@example.com', year=2025, kind='REG')  # the current year is not "previous"
        PastFile.objects.create(file_no='TP-0555', name='Someone', email='someone@else.com', year=2021, kind='REG')
        d = self.c('get', '/api/portal/previous').json()
        self.assertEqual([(y['year'], y['file_no'], y['source']) for y in d['years']], [(2024, 'TP-0310', 'taxpolis'), (2022, 'TP-0100', 'archive')])
        self.assertEqual(d['years'][0]['docs'], ['W-2'])  # only documents that were really sent

    def test_ask_for_an_older_year_raises_a_help_request(self):
        r = self.c('post', '/api/portal/previous/ask', {'year': '2020', 'what': 'Both'}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        t = Ticket.objects.get(ticket_id=r.json()['ticket'])
        self.assertEqual((t.subject, t.channel, t.lead), ('Older year request · 2020 · Both', 'Portal', self.lead))
        self.assertEqual(self.c('post', '/api/portal/previous/ask', {'year': 'soon', 'what': 'Both'}, format='json').status_code, 400)
        self.assertEqual(self.c('post', '/api/portal/previous/ask', {'year': '2020', 'what': 'Magic'}, format='json').status_code, 400)
