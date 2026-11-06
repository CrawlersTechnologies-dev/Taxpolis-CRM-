from rest_framework.test import APITestCase

from accounts.models import Profile, Role
from audit.models import AuditEntry
from leads.models import Lead, LeadSource
from signin.tokens import issue_token

from . import services
from .models import CaseQuote


class ClientCopyTests(APITestCase):
    def setUp(self):
        mk = lambda e, r, n: Profile.objects.create(email=e, role=r, full_name=n, status='active')
        self.owner = mk('boss@firm.test', Role.OWNER, 'Boss')
        self.agent = mk('anita@firm.test', Role.CALLER, 'Anita K.')
        self.cpa = mk('meera@firm.test', Role.CPA, 'Meera Rao')
        self.billing = mk('bill@firm.test', Role.BILLING, 'Bill')
        source = LeadSource.objects.filter(prefix='MT').first() or LeadSource.objects.create(name='Meta Ads', prefix='MT', next_number=1000)
        lead = Lead.objects.create(lead_id='MT-2601', name='Ravi Kumar', email='r@example.com', phone='2145550101', source=source, owner=self.agent, created_by=self.owner)
        self.case, _ = services.get_or_create_case(lead, self.agent, '1040')
        self.case.review_cpa = self.cpa
        self.case.status = 'cpa_review'
        self.case.save()
        r = self.call(self.cpa, 'post', f'/api/cases/{self.case.case_id}/quote', {'lines': [{'svc': 'Federal 1040', 'amt': 200}, {'svc': 'State', 'amt': 100}], 'note': 'ok'})
        self.assertEqual(r.status_code, 200, r.content)
        self.url = f'/api/cases/{self.case.case_id}/client-copy'

    def call(self, who, method, path, body=None):
        return getattr(self.client, method)(path, body or {}, format='json', HTTP_AUTHORIZATION='Bearer ' + issue_token(who)[0])

    def edit(self, lines=None, **extra):
        body = {'lines': lines if lines is not None else [{'svc': 'Taxpolis fee (deducted from refund)', 'amt': 250}, {'svc': 'State return', 'amt': 50}], 'note': 'We take our fee from your refund.', 'from_refund': True, **extra}
        return self.call(self.billing, 'post', self.url, body)

    def test_billing_words_the_fee_and_the_cpa_version_is_kept(self):
        r = self.edit()
        self.assertEqual(r.status_code, 200, r.content)
        q = r.json()['quote']
        self.assertEqual([l['svc'] for l in q['lines']], ['Federal 1040', 'State'])  # the CPA's version is untouched
        self.assertEqual(q['total'], 300.0)
        c = q['client']
        self.assertEqual((c['fromRefund'], c['note'], [l['amt'] for l in c['lines']], c['stale']), (True, 'We take our fee from your refund.', [250.0, 50.0], False))
        self.assertTrue(any('added “Taxpolis fee' in x for x in c['log'][0]['changes']))
        self.assertEqual(c['log'][0]['by'], 'Bill')
        self.assertTrue(AuditEntry.objects.filter(action='billing.client_copy').exists())
        self.assertTrue(self.case.history.filter(text__startswith='Client version of the fee edited by Bill').exists())

    def test_the_total_cannot_be_changed_this_way(self):
        r = self.edit(lines=[{'svc': 'Taxpolis fee', 'amt': 200}])
        self.assertEqual(r.status_code, 400)
        self.assertIn('add up to $200.00', r.json()['detail'])
        for lines in ([], [{'svc': '', 'amt': 300}], [{'svc': 'x', 'amt': -300}, {'svc': 'y', 'amt': 600}], [{'svc': 'x', 'amt': 'lots'}]):
            self.assertEqual(self.edit(lines=lines).status_code, 400, lines)
        self.assertIsNone(CaseQuote.objects.get().client_lines)

    def test_only_billing_and_the_owner(self):
        for who in (self.agent, self.cpa):
            self.assertIn(self.call(who, 'post', self.url, {'lines': [{'svc': 'x', 'amt': 300}]}).status_code, (403, 404))
        self.assertEqual(self.call(self.owner, 'post', self.url, {'lines': [{'svc': 'Fee', 'amt': 300}], 'note': 'hi'}).status_code, 200)

    def test_the_client_portal_sees_the_client_version_after_the_invoice(self):
        from portal.data import invoice_json
        self.edit()
        r = self.call(self.billing, 'post', f'/api/cases/{self.case.case_id}/invoice', {'discount': 0, 'channel': 'Email + portal'})
        self.assertEqual(r.status_code, 200, r.content)
        self.case.refresh_from_db()
        inv = invoice_json(self.case)
        self.assertEqual([l['svc'] for l in inv['lines']], ['Taxpolis fee (deducted from refund)', 'State return'])
        self.assertEqual((inv['note'], inv['from_refund'], inv['total']), ('We take our fee from your refund.', True, 300.0))
        # still editable while waiting for payment, and the amount owed never moves
        self.assertEqual(self.edit(lines=[{'svc': 'Taxpolis service fee', 'amt': 300}]).status_code, 200)
        self.case.refresh_from_db()
        self.assertEqual(invoice_json(self.case)['total'], 300.0)

    def test_going_back_to_the_cpa_version(self):
        self.edit()
        r = self.call(self.billing, 'delete', self.url)
        self.assertEqual(r.status_code, 200, r.content)
        q = r.json()['quote']
        self.assertEqual(q['client']['lines'], None)
        self.assertEqual(q['client']['log'][0]['changes'], ['went back to the CPA version'])
        self.assertEqual(self.call(self.billing, 'delete', self.url).status_code, 400)

    def test_a_later_cpa_change_marks_the_client_version_stale(self):
        self.edit()
        CaseQuote.objects.filter(case=self.case).update(lines=[{'svc': 'Federal 1040', 'amt': 200}, {'svc': 'State', 'amt': 100}, {'svc': 'FBAR', 'amt': 0.01}])
        self.assertTrue(self.call(self.billing, 'get', f'/api/cases/{self.case.case_id}').json()['quote']['client']['stale'])

    def test_not_available_after_payment(self):
        self.case.status = 'paid'
        self.case.save()
        self.assertEqual(self.edit().status_code, 400)
