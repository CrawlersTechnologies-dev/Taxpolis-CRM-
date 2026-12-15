import re
import tempfile
from pathlib import Path

from django.core import mail
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from rest_framework.test import APIClient, APITestCase

from accounts.models import Profile, Role
from billing.models import Invoice
from billing import services as billing
from cases.models import Case, CaseDocument
from leads.models import Lead, LeadSource
from signin.tokens import issue_token
from work.models import Notification

from .activity import ClientActivity, record

PDF = b'%PDF-1.4\n1 0 obj\n<<>>\nendobj\n' + b'x' * 200


@override_settings(PRIVATE_FILES_DIR=Path(tempfile.mkdtemp(prefix='tx-private-')))
class ActivityTests(APITestCase):
    def setUp(self):
        cache.clear()
        mk = lambda e, r, n: Profile.objects.create(email=e, role=r, full_name=n, status='active')
        self.owner = mk('boss@firm.test', Role.OWNER, 'Boss')
        self.agent = mk('anita@firm.test', Role.CALLER, 'Anita K.')
        self.other_agent = mk('dev@firm.test', Role.CALLER, 'Dev S.')
        self.process = mk('nandini@firm.test', Role.PROCESS, 'Nandini P.')
        self.billing = mk('bill@firm.test', Role.BILLING, 'Bill')
        self.support = mk('sam@firm.test', Role.SUPPORT, 'Sam')
        self.client_user = mk('ravi@example.com', Role.CLIENT, 'Ravi Kumar')
        self.lead = Lead.objects.create(name='Ravi Kumar', email='ravi@example.com', phone='2145550101', source=LeadSource.objects.get(prefix='MT'), owner=self.agent)
        self.case = Case.objects.create(case_id='TX-9900', lead=self.lead, agent=self.agent, file_no='TP-0990', status='link_shared', tax_year=2025)
        self.api = APIClient()

    def c(self, method, path, body=None, **kw):
        return getattr(self.api, method)(path, body, HTTP_AUTHORIZATION='Bearer ' + issue_token(self.client_user, aal='aal1')[0], **kw)

    def staff(self, who, path):
        return APIClient().get(path, HTTP_AUTHORIZATION='Bearer ' + issue_token(who)[0])

    def events(self):
        return list(ClientActivity.objects.order_by('id').values_list('event', flat=True))

    def test_visits_are_logged_once_a_day_and_the_estimate_view_only_when_there_is_one(self):
        self.c('get', '/api/portal/case')
        self.c('get', '/api/portal/case')
        self.assertEqual(self.events(), ['portal'])
        Invoice.objects.create(case=self.case, number='INV-1', fee=100)
        self.c('get', '/api/portal/case')
        self.c('get', '/api/portal/case')
        self.assertEqual(self.events(), ['portal', 'estimate'])

    def test_the_agents_hear_about_uploads_and_not_every_file(self):
        doc = CaseDocument.objects.create(case=self.case, name='W-2')
        self.c('post', f'/api/portal/cases/{self.case.case_id}/documents', {'name': 'W-2 second', 'files': [SimpleUploadedFile('a.pdf', PDF), SimpleUploadedFile('b.pdf', PDF)]}, format='multipart')
        self.assertEqual(self.events(), ['upload', 'upload'])
        self.assertEqual(Notification.objects.filter(recipient=self.agent, text__startswith='Ravi Kumar uploaded a document').count(), 1)  # one notice, not one per file
        self.assertFalse(Notification.objects.filter(recipient=self.other_agent).exists())  # only the agent on the file
        self.assertEqual(doc.pk is not None, True)

    def test_submit_signing_payment_and_requests_notify_the_right_teams(self):
        from cases.services import client_submit
        from esign.models import SignatureRequest
        client_submit(self.case)
        for who in (self.agent,):
            self.assertTrue(Notification.objects.filter(recipient=who, text__startswith='Ravi Kumar submitted documents').exists())
        self.assertEqual(self.events(), ['submit'])
        Case.objects.filter(pk=self.case.pk).update(status='esign')
        SignatureRequest.objects.create(case=self.case)
        self.c('post', f'/api/portal/sign/{self.case.case_id}', {'name': 'Ravi Kumar', 'agree': True}, format='json')
        for who in (self.support, self.agent):
            self.assertTrue(Notification.objects.filter(recipient=who, text__startswith='Ravi Kumar signed form 8879').exists(), who.role)
        Case.objects.filter(pk=self.case.pk).update(status='invoiced')
        Invoice.objects.create(case=self.case, number='INV-2', fee=100)
        self.assertEqual(billing.record_card_payment('INV-2', 100, 'cs_1'), 'recorded')
        for who in (self.billing, self.agent):
            self.assertTrue(Notification.objects.filter(recipient=who, text__contains='paid the invoice · $100.00').exists(), who.role)
        self.c('post', '/api/portal/tickets', {'category': 'Billing', 'message': 'Question about my invoice please'}, format='json')
        self.assertEqual(self.events()[-1], 'ticket')
        self.assertFalse(Notification.objects.filter(text__icontains='raised a request').exists())  # requests have their own alert

    def test_a_new_sign_up_tells_the_owner(self):
        cache.clear()
        mail.outbox.clear()
        pub = APIClient()
        pub.post('/api/portal/signup/request', {'name': 'New Person', 'email': 'new@example.com', 'country': 'US', 'phone': '469 555 0131', 'visa': 'H1B', 'terms': True, 'consent': True}, format='json')
        code = re.search(r'code is (\d{6})', mail.outbox[-1].body).group(1)
        pub.post('/api/portal/signup/verify', {'email': 'new@example.com', 'code': code}, format='json')
        self.assertIn('signup', self.events())
        self.assertTrue(Notification.objects.filter(recipient=self.owner, text__startswith='New Person signed up').exists())

    def test_the_refund_click_is_logged_once_a_day_and_only_for_clients(self):
        self.assertEqual(self.c('post', '/api/portal/activity', {'event': 'refund', 'detail': 'state'}, format='json').status_code, 200)
        self.c('post', '/api/portal/activity', {'event': 'refund'}, format='json')
        self.assertEqual(ClientActivity.objects.filter(event='refund').count(), 1)
        self.assertEqual(self.c('post', '/api/portal/activity', {'event': 'pay'}, format='json').status_code, 400)  # the browser can't claim a payment
        self.assertEqual(APIClient().post('/api/portal/activity', {'event': 'refund'}, format='json', HTTP_AUTHORIZATION='Bearer ' + issue_token(self.agent)[0]).status_code, 403)

    def test_a_failure_in_the_log_never_breaks_what_the_client_was_doing(self):
        self.assertIsNone(record('nonsense', self.lead))
        self.assertIsNone(record('upload', None))

    def test_who_sees_the_panels_and_the_report(self):
        record('upload', self.lead, self.case, 'W-2')
        self.assertEqual(self.staff(self.agent, f'/api/cases/{self.case.case_id}/activity').json()['rows'][0]['detail'], 'W-2')
        self.assertEqual(self.staff(self.agent, f'/api/leads/{self.lead.lead_id}/activity').status_code, 200)
        self.assertEqual(self.staff(self.other_agent, f'/api/leads/{self.lead.lead_id}/activity').status_code, 403)  # not their lead
        self.assertEqual(self.staff(self.other_agent, f'/api/cases/{self.case.case_id}/activity').status_code, 404)
        r = self.staff(self.owner, '/api/owner/client-activity?days=7').json()
        self.assertEqual((r['total'], r['counts']['upload'], r['clients']), (1, 1, 1))
        for who in (self.agent, self.billing, self.process):
            self.assertEqual(self.staff(who, '/api/owner/client-activity').status_code, 403, who.role)

    def test_the_log_holds_no_answers_or_numbers(self):
        record('details', self.lead, self.case)
        row = ClientActivity.objects.get()
        self.assertEqual((row.detail, row.event), ('', 'details'))

    def test_the_owner_finds_a_client_by_file_no_case_id_or_email_and_a_search_looks_back_a_year(self):
        from datetime import timedelta
        from django.utils import timezone
        record('signup', self.lead, case=self.case)
        ClientActivity.objects.update(at=timezone.now() - timedelta(days=40))
        url = '/api/owner/client-activity?days=7&q='
        self.assertEqual(self.staff(self.owner, '/api/owner/client-activity?days=7').json()['rows'], [])  # nothing in the last 7 days
        for q in ('TP-0990', 'tx-9900', 'ravi@example', 'Ravi', self.lead.lead_id):
            rows = self.staff(self.owner, url + q).json()['rows']
            self.assertEqual(len(rows), 1, q)
        self.assertEqual(self.staff(self.owner, url + 'nobody').json()['rows'], [])
