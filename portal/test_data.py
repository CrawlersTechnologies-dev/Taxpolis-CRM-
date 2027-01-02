from messaging.testutil import give_mailboxes
from audit.models import AuditEntry
from cases.models import Case, CaseDocument
from leads.models import Lead
from leads.test_api import LeadApiTestCase
from messaging.models import ClientMessage
from securedata.models import ProtectedDetails
from tickets.models import Ticket, TicketMessage
from accounts.models import Role


class PortalDataTests(LeadApiTestCase):
    def setUp(self):
        super().setUp()
        self.case = Case.objects.create(case_id='TX-9200', lead=self.lead_a, ref_code='abc', status='link_shared')
        CaseDocument.objects.create(case=self.case, name='W-2', status='approved')
        CaseDocument.objects.create(case=self.case, name='Passport', status='missing', remark='Photo is blurry')
        # a different client with their own case
        self.other_lead = Lead.objects.create(name='Other Person', phone='4155550199', email='other@x.com', source=self.mt)
        self.other_case = Case.objects.create(case_id='TX-9201', lead=self.other_lead, ref_code='xyz')
        self.imran = self.person(Role.CLIENT, 'Imran Das')
        Lead.objects.filter(pk=self.lead_a.pk).update(email='imran@x.com', email_key='imran@x.com')
        self.imran.email = 'imran@x.com'
        self.imran.save()
        self.api = self.as_(self.imran, aal='aal1')
        give_mailboxes(self)  # client emails go only from the sender's own mailbox

    def test_a_client_sees_only_their_own_case(self):
        d = self.api.get('/api/portal/case').json()
        self.assertEqual([c['id'] for c in d['cases']], ['TX-9200'])
        c = d['cases'][0]
        self.assertEqual((c['step'], c['docs_missing'], c['headline']), (0, 1, 'Upload your documents'))
        self.assertEqual([x['label'] for x in c['docs']], ['Approved', 'Re-send needed'])
        self.assertNotIn('file', c['docs'][0])
        self.assertNotIn('TX-9201', str(d))

    def test_emails_from_taxpolis_are_the_clients_own_sent_emails_only(self):
        ClientMessage.objects.create(lead=self.lead_a, channel='email', direction='out', subject='Your link', body='Hello', delivery='sent', by=self.anita)
        ClientMessage.objects.create(lead=self.lead_a, channel='whatsapp', direction='out', body='wa text', delivery='sent', by=self.anita)
        ClientMessage.objects.create(lead=self.lead_a, channel='email', direction='in', subject='From client', body='x')
        ClientMessage.objects.create(lead=self.other_lead, channel='email', direction='out', subject='Not yours', body='x', delivery='sent', by=self.anita)
        emails = self.api.get('/api/portal/case').json()['emails']
        self.assertEqual([e['subject'] for e in emails], ['Your link'])

    def test_a_closed_case_says_so_to_the_client(self):
        Case.objects.filter(pk=self.case.pk).update(status='closed')
        c = self.api.get('/api/portal/case').json()['cases'][0]
        self.assertEqual(c['headline'], 'Your return is filed and your case is closed')

    def test_the_invoice_email_is_kept_on_the_clients_timeline_and_shows_in_the_portal(self):
        from billing import services as billing_services
        from billing.models import Invoice
        inv = Invoice.objects.create(case=self.case, number='INV-9', fee=220, discount=0, shared_at=self.case.created_at, channel='Email + portal')
        self.assertTrue(billing_services.email_client(inv, by=self.owner))  # from the Billing person's own mailbox
        emails = self.api.get('/api/portal/case').json()['emails']
        self.assertEqual([e['subject'] for e in emails], ['Your Taxpolis invoice is ready'])

    def test_case_ssn_last4_is_never_invented(self):
        from cases.serializers import CaseDetailSerializer
        self.assertEqual(CaseDetailSerializer(self.case).data['ssn4'], '')
        ProtectedDetails.objects.create(lead=self.lead_a, ssn='123456789', ssn_last4='6789')
        self.case.refresh_from_db()
        self.assertEqual(CaseDetailSerializer(Case.objects.get(pk=self.case.pk)).data['ssn4'], '6789')

    def test_details_show_only_last_four_digits(self):
        ProtectedDetails.objects.create(lead=self.lead_a, ssn='123456789', ssn_last4='6789', bank_name='Chase', bank_account='000111222333', bank_last4='2333')
        d = self.api.get('/api/portal/details').json()['people'][0]
        self.assertEqual((d['ssn_last4'], d['bank_last4'], d['bank_name']), ('6789', '2333', 'Chase'))
        self.assertNotIn('123456789', str(d))
        self.assertNotIn('000111222333', str(d))

    def test_raise_a_ticket_reply_and_see_staff_answers_but_not_internal_lines(self):
        r = self.api.post('/api/portal/tickets', {'category': 'Refund status', 'message': 'Where is my refund? It has been a month.'}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        tid = r.json()['id']
        t = Ticket.objects.get(ticket_id=tid)
        self.assertEqual((t.source, t.channel, t.lead_id, t.owner_id), ('client', 'Portal', self.lead_a.pk, None))
        TicketMessage.objects.create(ticket=t, kind='agent', by=self.support, text='Looking into it now.')
        TicketMessage.objects.create(ticket=t, kind='sys', text='Converted to a task for the CPA team')
        d = self.api.get('/api/portal/tickets').json()['tickets'][0]
        self.assertEqual([m['from'] for m in d['messages']], ['you', 'taxpolis'])
        self.assertEqual(d['status'], 'replied')
        self.assertEqual(self.api.post(f'/api/portal/tickets/{tid}/reply', {'text': 'Thank you, please keep me posted.'}, format='json').status_code, 200)
        t.status = 'closed'
        t.save()
        self.assertEqual(self.api.post(f'/api/portal/tickets/{tid}/reply', {'text': 'One more question please.'}, format='json').status_code, 400)
        self.assertTrue(AuditEntry.objects.filter(action='portal.ticket').exists())

    def test_ticket_input_is_checked(self):
        post = lambda **d: self.api.post('/api/portal/tickets', d, format='json')
        self.assertEqual(post(category='Nonsense', message='This is long enough text').status_code, 400)
        self.assertEqual(post(category='Billing', message='short').status_code, 400)
        self.assertEqual(post(category='Billing', message='My SSN is 123-45-6789 please check').status_code, 400)
        for _ in range(5):
            self.assertEqual(post(category='Billing', message='Please explain the invoice amount').status_code, 201)
        self.assertEqual(post(category='Billing', message='Please explain the invoice amount').status_code, 400)  # too many in an hour

    def test_one_client_cannot_touch_anothers_tickets(self):
        t = Ticket.objects.create(lead=self.other_lead, subject='Theirs', source='client', channel='Portal')
        TicketMessage.objects.create(ticket=t, kind='client', text='private question')
        self.assertEqual(self.api.get('/api/portal/tickets').json()['tickets'], [])
        self.assertEqual(self.api.post(f'/api/portal/tickets/{t.ticket_id}/reply', {'text': 'Trying to reply to it'}, format='json').status_code, 404)

    def test_the_client_menu_has_only_the_client_screens(self):
        for ok in ('portal', 'pdetails', 'pprev', 'phelp', 'myrefs', 'ptools'):
            self.assertEqual(self.api.get('/api/screens/' + ok).status_code, 200, ok)
        for staff_only in ('leads', 'owner', 'audit', 'billing'):
            self.assertEqual(self.api.get('/api/screens/' + staff_only).status_code, 403, staff_only)

    def test_staff_are_refused_by_the_portal_apis(self):
        # as_() reuses one test client, so this signs in as the agent from here on
        staff = self.as_(self.anita)
        for path in ('/api/portal/case', '/api/portal/tickets', '/api/portal/details'):
            self.assertEqual(staff.get(path).status_code, 403, path)


class PortalEstimateTests(LeadApiTestCase):
    """The client sees the estimate Billing sent them (the version they were sent, never a newer draft), without the fee."""

    def setUp(self):
        super().setUp()
        self.case = Case.objects.create(case_id='TX-9200', lead=self.lead_a, ref_code='abc', status='cpa_review')
        self.imran = self.person(Role.CLIENT, 'Imran Das')
        Lead.objects.filter(pk=self.lead_a.pk).update(email='imran@x.com', email_key='imran@x.com')
        self.imran.email = 'imran@x.com'
        self.imran.save()
        self.api = self.as_(self.imran, aal='aal1')

    TABLES = [{'head': 'Tax planning estimation', 'title': 'TP', 'rows': [{'p': 'Federal', 'a': 1500}, {'p': 'State (TX)', 'a': -200}]}]

    def estimate(self, version, fee=350):
        from cases.models import CaseEstimate
        return CaseEstimate.objects.create(case=self.case, version=version, tables=self.TABLES, fee=fee, by=self.cpa)

    def sent(self, version):
        from cases.models import EstimateSent
        EstimateSent.objects.create(case=self.case, version=version, channel='email', by=self.owner)

    def mine(self):
        return self.api.get('/api/portal/case').json()['cases'][0]

    def test_nothing_is_shown_until_billing_sends_it(self):
        self.estimate(1)
        self.assertIsNone(self.mine()['estimate'])

    def test_the_client_sees_the_tables_of_the_version_they_were_sent_and_no_fee(self):
        self.estimate(1)
        self.sent(1)
        self.estimate(2, fee=425)  # a newer draft the client hasn't been sent
        e = self.mine()['estimate']
        self.assertEqual(e['tables'][0]['rows'][1], {'p': 'State (TX)', 'a': -200})
        self.assertEqual(set(e), {'tables'})  # no version number or 'updated' tag for the client
        self.assertNotIn('350', str(e))
        self.assertNotIn('425', str(e))
        self.sent(2)
        self.assertEqual(set(self.mine()['estimate']), {'tables'})

    def test_the_owner_can_hide_the_section(self):
        from portal.models import PortalSettings
        self.estimate(1)
        self.sent(1)
        s, _ = PortalSettings.objects.get_or_create(pk=1)
        s.hidden_sections = ['estimate']
        s.save()
        self.assertIsNone(self.mine()['estimate'])
