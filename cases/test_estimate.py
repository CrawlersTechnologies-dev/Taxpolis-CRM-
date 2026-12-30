from unittest import mock

from rest_framework.test import APITestCase

from accounts.models import Profile, Role
from leads.models import Lead, LeadSource
from signin.tokens import issue_token
from work.models import Notification, Task

from . import services
from .models import CaseEstimate, CaseQuote

TABLES = [{'head': 'Tax planning estimation', 'title': 'TP', 'rows': [{'p': 'Federal', 'a': 1500}, {'p': 'State (TX)', 'a': 320.5}]},
          {'head': 'Tax estimate', 'title': 'SP (Asha)', 'rows': [{'p': 'Federal', 'a': -4200}]}]


class EstimateBase(APITestCase):
    def setUp(self):
        mk = lambda e, r, n: Profile.objects.create(email=e, role=r, full_name=n, status='active')
        self.owner = mk('boss@firm.test', Role.OWNER, 'Boss')
        self.agent = mk('anita@firm.test', Role.CALLER, 'Anita K.')
        self.cpa = mk('meera@firm.test', Role.CPA, 'Meera Rao')
        self.other_cpa = mk('other@firm.test', Role.CPA, 'Other CPA')
        self.billing = mk('bill@firm.test', Role.BILLING, 'Bill')
        self.process = mk('nandini@firm.test', Role.PROCESS, 'Nandini P.')
        source = LeadSource.objects.filter(prefix='MT').first() or LeadSource.objects.create(name='Meta Ads', prefix='MT', next_number=1000)
        lead = Lead.objects.create(lead_id='MT-2401', name='Ravi Kumar', email='r@example.com', phone='2145550101', source=source, owner=self.agent, created_by=self.owner)
        self.case, _ = services.get_or_create_case(lead, self.agent, '1040')
        self.case.review_cpa, self.case.status, self.case.file_no = self.cpa, 'cpa_review', 'TP-0800'
        self.case.save()
        self.url = f'/api/cases/{self.case.case_id}/estimate'

    def call(self, who, method, path, body=None):
        return getattr(self.client, method)(path, body or {}, format='json', HTTP_AUTHORIZATION='Bearer ' + issue_token(who)[0])

    def send(self, who=None, **extra):
        body = {'tables': TABLES, 'fee': 350, 'note': 'Based on the approved documents.', **extra}
        return self.call(who or self.cpa, 'post', self.url, body)


class EstimateTests(EstimateBase):
    def test_the_first_estimate_goes_to_billing_and_is_the_fee_billing_works_from(self):
        r = self.send(fee_min=300, fee_max=400, last_fee=280, last_remarks='Another preparer', details='1099-INT from Chase')
        self.assertEqual(r.status_code, 200, r.content)
        d = r.json()
        self.assertEqual(d['status'], 'billing')
        self.assertEqual(d['quote']['total'], 350.0)
        v = d['est']['versions']
        self.assertEqual(len(v), 1)
        self.assertEqual((v[0]['v'], v[0]['fee'], v[0]['feeMin'], v[0]['feeMax'], v[0]['lastFee'], v[0]['details']), (1, 350.0, 300.0, 400.0, 280.0, '1099-INT from Chase'))
        self.assertEqual(v[0]['tables'][0]['rows'][1], {'p': 'State (TX)', 'a': 320.5})
        self.assertEqual(v[0]['tables'][1]['rows'][0]['a'], -4200.0)  # amounts due stay negative
        self.assertTrue(Task.objects.filter(role=Role.BILLING, title__startswith='Review invoice').exists())
        self.assertEqual(list(Notification.objects.filter(recipient=self.billing).values_list('text', flat=True)), ['Quotation for Ravi Kumar ready for billing review'])

    def test_estimate_checks(self):
        bad = [({'tables': []}, 'at least one estimate'), ({'tables': TABLES * 4}, 'At most 6'), ({'fee': 0}, 'estimation fee'), ({'fee': ''}, 'estimation fee'),
               ({'tables': [{'rows': [{'p': 'Federal', 'a': ''}]}]}, 'amount on every row'), ({'tables': [{'rows': [{'p': '', 'a': 5}]}]}, 'needs a particular'),
               ({'tables': [{'rows': [{'p': 'Federal', 'a': 'lots'}]}]}, 'amount on every row'), ({'tables': [{'rows': [{'p': ' ', 'a': ''}]}]}, 'at least one row'),
               ({'fee_min': 400, 'fee_max': 300}, 'more than'), ({'fee_min': 360}, 'below the minimum'), ({'fee_max': 340}, 'above the maximum')]
        for extra, part in bad:
            r = self.send(**extra)
            self.assertEqual(r.status_code, 400, extra)
            self.assertIn(part, r.json()['detail'], extra)
        self.assertFalse(CaseEstimate.objects.exists())
        self.assertFalse(CaseQuote.objects.exists())

    def test_only_the_quoting_cpa_or_owner_can_send_the_first_estimate(self):
        for who in (self.other_cpa, self.billing, self.agent, self.process):
            self.assertIn(self.send(who).status_code, (403, 404), who.role)  # 404: this CPA can't even see the file
        self.assertEqual(self.send(self.owner).status_code, 200)

    def test_a_revision_is_a_new_version_billing_is_told_about_and_the_fee_follows_it(self):
        self.send()
        Notification.objects.all().delete()
        r = self.send(fee=425, change='Client sent a corrected W-2', tables=[TABLES[0]])
        self.assertEqual(r.status_code, 200, r.content)
        d = r.json()
        self.assertEqual([x['v'] for x in d['est']['versions']], [1, 2])
        self.assertEqual((d['est']['versions'][1]['fee'], d['est']['versions'][1]['chg'], d['est']['versions'][1]['note']), (425.0, 'Client sent a corrected W-2', 'Based on the approved documents.'))
        self.assertEqual(d['est']['versions'][0]['fee'], 350.0)  # the first version is kept
        self.assertEqual(d['quote']['total'], 425.0)  # Billing hasn't invoiced yet, so its fee follows
        self.assertTrue(any('Estimate revised to v2' in h['text'] and '$350.00 → $425.00' in h['text'] for h in d['history']))
        self.assertEqual(Notification.objects.get(recipient=self.billing).text, 'Revised estimate v2 for Ravi Kumar · share it with the client')
        self.assertTrue(Task.objects.filter(role=Role.BILLING, title='Send revised estimate to Ravi Kumar').exists())

    def test_a_revision_needs_to_say_what_changed_and_only_the_cpa_on_the_file_owner_or_billing_may_do_it(self):
        self.send()
        self.assertIn('what changed', self.send(fee=360).json()['detail'])
        self.assertIn(self.send(self.other_cpa, fee=360, change='x').status_code, (403, 404))
        self.assertEqual(self.send(self.owner, fee=360, change='Owner fix').status_code, 200)

    def test_billing_may_change_the_amounts_but_not_the_fee_when_the_owner_turns_fee_changes_off(self):
        from cases.models import CaseRules
        CaseRules.objects.update_or_create(pk=1, defaults={'billing_fee_edit': False})
        self.send(fee_min=300, fee_max=400)
        tables = [{**TABLES[0], 'rows': [{**r, 'a': r['a'] + 100} for r in TABLES[0]['rows']]}] + TABLES[1:]
        r = self.send(self.billing, tables=tables, fee=999, fee_min=1, fee_max=5000, change='Client sent a corrected W-2')
        self.assertEqual(r.status_code, 200, r.content)
        latest = self.case.estimates.order_by('-version').first()
        self.assertEqual((latest.version, float(latest.fee), float(latest.fee_min), float(latest.fee_max)), (2, 350.0, 300.0, 400.0))
        self.assertEqual(latest.tables[0]['rows'][0]['a'], TABLES[0]['rows'][0]['a'] + 100)
        self.assertTrue(Notification.objects.filter(recipient=self.cpa, text__startswith='Billing revised the estimate').exists())
        self.assertFalse(self.call(self.billing, 'get', f'/api/cases/{self.case.case_id}').json()['est']['can']['revise_fee'])

    def test_by_default_billing_may_change_the_fee_but_not_the_range_or_notes(self):
        self.send(fee_min=300, fee_max=400, last_remarks='Another preparer')
        r = self.send(self.billing, fee=380, fee_min=1, fee_max=5000, last_remarks='changed', change='Agreed $380 with the client')
        self.assertEqual(r.status_code, 200, r.content)
        latest = self.case.estimates.order_by('-version').first()
        self.assertEqual((float(latest.fee), float(latest.fee_min), float(latest.fee_max), latest.last_remarks), (380.0, 300.0, 400.0, 'Another preparer'))
        self.assertEqual(self.send(self.billing, fee=250, change='too low').status_code, 400)  # still inside the CPA's range

    def test_no_revision_once_the_case_is_closed(self):
        self.send()
        self.case.refresh_from_db()
        self.case.status = 'closed'
        self.case.save()
        self.assertEqual(self.send(fee=360, change='late').status_code, 403)

    def test_teams_who_may_not_see_fees_get_the_tables_but_no_fee(self):
        from visibility import rules
        self.send(fee_min=300, fee_max=400, last_fee=280, last_remarks='Another preparer')
        rules.save_fees({'billing': {'cur': True}, 'caller': {'cur': False, 'prev': False}}, self.owner)
        est = self.call(self.agent, 'get', f'/api/cases/{self.case.case_id}').json()['est']['versions'][0]
        self.assertEqual((est['fee'], est['lastFee'], est['lastRemarks']), (None, None, ''))
        self.assertEqual(est['tables'][0]['rows'][0]['a'], 1500.0)  # the refund tables are not fees
        self.assertEqual(est['feeMin'], 300.0)  # the range is for negotiating, so it stays
        self.assertEqual(self.call(self.billing, 'get', f'/api/cases/{self.case.case_id}').json()['est']['versions'][0]['fee'], 350.0)
        # Process never sees the estimate at all
        self.assertIsNone(self.call(self.process, 'get', f'/api/cases/{self.case.case_id}').json()['est'])

    def test_billing_may_revise_the_amounts_and_the_agent_only_sees_the_estimate(self):
        self.send()
        for who, send in ((self.billing, True), (self.agent, False)):
            est = self.call(who, 'get', f'/api/cases/{self.case.case_id}').json()['est']
            self.assertEqual(len(est['versions']), 1, who.role)
            self.assertEqual(est['can'], {'prepare': False, 'revise': send, 'send': send, 'revise_fee': True, 'billing_revise': send}, who.role)
        self.assertEqual(self.call(self.cpa, 'get', f'/api/cases/{self.case.case_id}').json()['est']['can'], {'prepare': False, 'revise': True, 'send': False, 'revise_fee': True, 'billing_revise': False})

    def test_the_cpa_waiting_to_quote_is_told_they_can_prepare(self):
        est = self.call(self.cpa, 'get', f'/api/cases/{self.case.case_id}').json()['est']
        self.assertEqual((est['can'], est['versions']), ({'prepare': True, 'revise': False, 'send': False, 'revise_fee': True, 'billing_revise': False}, []))
        self.assertIsNone(self.call(self.billing, 'get', f'/api/cases/{self.case.case_id}').json()['est'])  # nothing to show yet


class SendEstimateTests(EstimateBase):
    """Billing sends the estimate to the client (the usual messaging rules apply) and it is logged."""

    def setUp(self):
        super().setUp()
        on = {c: {'connected': True, 'name': c, 'account': ''} for c in ('email', 'whatsapp', 'sms')}
        mock.patch('messaging.services.channel_status', return_value=on).start()
        self.email = mock.patch('messaging.conversations.deliver_email').start()
        mock.patch('messaging.conversations.deliver_whatsapp', return_value='wamid.T1').start()
        self.addCleanup(mock.patch.stopall)
        self.send()  # the CPA's first estimate: the case is with Billing now
        self.go = f'/api/cases/{self.case.case_id}/estimate/send'

    def test_billing_sends_it_by_email_and_the_send_is_logged_on_the_estimate_and_the_case(self):
        r = self.call(self.billing, 'post', self.go, {'channel': 'email', 'subject': 'Your tax planning estimate', 'body': 'Hi Ravi, here is your estimate.'})
        self.assertEqual(r.status_code, 200, r.content)
        d = r.json()
        self.assertEqual([(s['v'], s['ch'], s['by']) for s in d['est']['sent']], [(1, 'Email', 'Bill')])
        self.assertTrue(any(h['text'] == 'Estimate v1 sent to client by Bill · Email' for h in d['history']))
        self.email.assert_called_once()
        from messaging.models import ClientMessage
        self.assertEqual(ClientMessage.objects.get().body, 'Hi Ravi, here is your estimate.')

    def test_a_revision_clears_the_send_task_and_the_new_version_is_logged_separately(self):
        self.send(fee=425, change='Corrected W-2')
        self.assertTrue(Task.objects.filter(title='Send revised estimate to Ravi Kumar', done=False).exists())
        r = self.call(self.billing, 'post', self.go, {'channel': 'whatsapp', 'body': 'Updated estimate for you.'})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual([(s['v'], s['ch']) for s in r.json()['est']['sent']], [(2, 'WhatsApp')])
        self.assertFalse(Task.objects.filter(title='Send revised estimate to Ravi Kumar', done=False).exists())

    def test_only_billing_and_the_owner_send_and_a_blocked_channel_is_refused(self):
        body = {'channel': 'email', 'subject': 's', 'body': 'hello'}
        for who in (self.cpa, self.agent, self.process):
            self.assertEqual(self.call(who, 'post', self.go, body).status_code, 403, who.role)
        self.assertEqual(self.call(self.owner, 'post', self.go, body).status_code, 200)
        self.assertEqual(self.call(self.billing, 'post', self.go, {'channel': 'email', 'subject': '', 'body': 'x'}).status_code, 400)  # an email needs a subject
        self.assertEqual(self.call(self.billing, 'post', self.go, {'channel': 'email', 'subject': 's', 'body': 'My SSN is 123-45-6789'}).status_code, 400)
        self.assertEqual(len(self.call(self.billing, 'get', f'/api/cases/{self.case.case_id}').json()['est']['sent']), 1)  # only the Owner's send counted


class CpaFlagsTests(EstimateBase):
    def get(self, who):
        return self.call(who, 'get', '/api/cases/cpa-flags')

    def test_flags_say_which_files_lack_bank_details_and_whether_support_has_them(self):
        r = self.get(self.cpa)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()[self.case.case_id], {'bank_missing': True, 'cheque': False, 'support_ticket': None})
        r = self.call(self.cpa, 'post', f'/api/cases/{self.case.case_id}/assign-support', {'kind': 'bank', 'note': 'Please call Ravi.'})
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(self.get(self.cpa).json()[self.case.case_id]['support_ticket'], r.json()['ticket_id'])
        from tickets.models import Ticket
        t = Ticket.objects.get()
        self.assertEqual((t.subject, t.source, t.priority, t.status), ('Collect bank details · Ravi Kumar', 'cpa', 'High', 'open'))
        self.assertTrue(any('Assigned to Support' in h['text'] for h in self.call(self.cpa, 'get', f'/api/cases/{self.case.case_id}').json()['history']))
        self.assertEqual(self.call(self.billing, 'post', f'/api/cases/{self.case.case_id}/assign-support', {'kind': 'bank'}).status_code, 403)
        self.assertEqual(self.call(self.cpa, 'post', f'/api/cases/{self.case.case_id}/assign-support', {'kind': 'nope'}).status_code, 400)

    def test_a_paper_cheque_counts_as_settled_and_only_cpa_and_owner_may_ask(self):
        from securedata.models import ProtectedDetails as LeadProtected
        LeadProtected.objects.create(lead=self.case.lead, refund_by_cheque=True)
        self.assertEqual(self.get(self.cpa).json()[self.case.case_id]['bank_missing'], False)
        self.assertEqual(self.get(self.cpa).json()[self.case.case_id]['cheque'], True)
        self.assertEqual(self.get(self.billing).status_code, 200)  # Billing collects the bank details
        self.assertEqual(self.get(self.process).status_code, 403)
        self.assertEqual(self.get(self.agent).status_code, 403)
        self.assertEqual(self.get(self.owner).status_code, 200)
