from datetime import timedelta

from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import Profile, Role
from audit.models import AuditEntry
from billing.models import Invoice
from cases import services
from cases.models import Case, CaseEvent, CaseQuote
from filing.models import CaseFiling
from leads.models import Lead, LeadSource
from signin.tokens import issue_token


class VisibilityTests(APITestCase):
    def setUp(self):
        mk = lambda e, r, n: Profile.objects.create(email=e, role=r, full_name=n, status='active')
        self.owner = mk('boss@firm.test', Role.OWNER, 'Boss')
        self.agent = mk('anita@firm.test', Role.CALLER, 'Anita K.')
        self.process = mk('nandini@firm.test', Role.PROCESS, 'Nandini P.')
        self.cpa = mk('meera@firm.test', Role.CPA, 'Meera Rao')
        self.billing = mk('bill@firm.test', Role.BILLING, 'Bill')
        self.support = mk('sam@firm.test', Role.SUPPORT, 'Sam')
        self.source = LeadSource.objects.filter(prefix='MT').first() or LeadSource.objects.create(name='Meta Ads', prefix='MT', next_number=1000)
        lead = Lead.objects.create(lead_id='MT-2301', name='Ravi Kumar', email='r@example.com', phone='2145550101', source=self.source, owner=self.agent, created_by=self.owner)
        self.case, _ = services.get_or_create_case(lead, self.agent, '1040')
        self.case.review_cpa = self.cpa
        self.case.exec_cpa = self.cpa
        self.case.file_no = 'TP-0756'
        self.case.save()
        CaseQuote.objects.create(case=self.case, by=self.cpa, lines=[{'svc': 'Federal', 'amt': 200}], total_amount=200)

    def call(self, who, method, path, body=None):
        return getattr(self.client, method)(path, body or {}, format='json', HTTP_AUTHORIZATION='Bearer ' + issue_token(who)[0])

    def detail(self, who):
        return self.call(who, 'get', f'/api/cases/{self.case.case_id}')

    def set_rule(self, **body):
        r = self.call(self.owner, 'put', '/api/admin/visibility', body)
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    # ---- fees
    def test_fee_amounts_are_not_sent_to_teams_that_may_not_see_them(self):
        r = self.detail(self.process).json()  # Process default: no fees
        self.assertTrue(r['feeHidden'])
        self.assertEqual((r['quote']['total'], r['quote']['lines'][0]['amt']), (None, None))
        numbers = []

        def walk(x):  # every number in the reply: the fee must not be among them (a text search for "200" also matches ids and dates)
            if isinstance(x, dict):
                [walk(v) for v in x.values()]
            elif isinstance(x, list):
                [walk(v) for v in x]
            elif isinstance(x, (int, float)) and not isinstance(x, bool):
                numbers.append(x)
        walk(self.detail(self.process).json())
        self.assertNotIn(200, numbers)
        r = self.detail(self.cpa).json()
        self.assertEqual((r['feeHidden'], r['quote']['total']), (False, 200.0))
        self.assertEqual(self.detail(self.owner).json()['quote']['total'], 200.0)

    def test_owner_changes_fee_visibility_and_billing_always_keeps_the_current_fee(self):
        cfg = self.set_rule(fee={'caller': {'cur': True, 'prev': False}, 'billing': {'cur': False, 'prev': False}})
        self.assertTrue(cfg['fee']['settings']['caller']['cur'])
        self.assertTrue(cfg['fee']['settings']['billing']['cur'])  # locked on
        self.assertEqual(self.detail(self.agent).json()['quote']['total'], 200.0)
        self.assertEqual(self.detail(self.billing).json()['quote']['total'], 200.0)
        self.assertEqual(self.detail(self.cpa).json()['quote']['total'], None)  # not listed in the save: switched off
        self.assertEqual(AuditEntry.objects.filter(action='admin.visibility').count(), 1)

    def test_only_the_owner_can_change_the_rules(self):
        for who in (self.agent, self.billing, self.cpa):
            self.assertIn(self.call(who, 'put', '/api/admin/visibility', {'fee': {}}).status_code, (401, 403))
            self.assertIn(self.call(who, 'get', '/api/admin/visibility').status_code, (401, 403))

    def test_previous_fee_comes_from_the_linked_old_file(self):
        lead = Lead.objects.create(lead_id='MT-2302', name='Ravi Kumar', email='r@example.com', phone='2145550101', source=self.source, owner=self.agent, created_by=self.owner)
        old, _ = services.get_or_create_case(lead, self.agent, '1040')
        old.file_no, old.tax_year, old.status = 'TP-0310', 2024, 'closed'
        old.save()
        CaseQuote.objects.create(case=old, by=self.cpa, lines=[{'svc': 'Federal', 'amt': 150}], total_amount=150)
        Invoice.objects.create(case=old, number='INV-1', fee=150, discount=10)
        self.case.old_file_nos = 'TP-0310'
        self.case.save()
        self.assertEqual(self.detail(self.cpa).json()['prevFee'], {'amt': 140.0, 'src': 'TY2024 · TP-0310'})
        self.assertIsNone(self.detail(self.support).json()['prevFee'])  # Support: current only by default

    # ---- closed cases
    def close(self, days_ago):
        self.case.status = 'closed'
        self.case.closed_at = timezone.now() - timedelta(days=days_ago)
        self.case.save()

    def listed(self, who):
        return [c['id'] for c in self.call(who, 'get', '/api/cases').json()['results']]

    def test_closed_cases_follow_the_team_rule_and_the_grace_period(self):
        self.close(10)
        self.assertEqual(self.listed(self.process), [])  # Process: only their own, and they did nothing on it
        self.assertEqual(self.listed(self.support), [self.case.case_id])  # Support: all closed
        self.assertEqual(self.listed(self.owner), [self.case.case_id])
        self.assertEqual(self.listed(self.cpa), [self.case.case_id])  # their own file
        self.assertEqual(self.detail(self.process).status_code, 404)
        self.close(3)
        self.assertEqual(self.listed(self.process), [self.case.case_id])  # inside the 7 day grace period
        self.set_rule(closed={'teams': {t: 'none' for t in ('caller', 'process', 'cpa', 'billing', 'support', 'compliance', 'hr')}, 'users': {}, 'grace': 0})
        self.assertEqual((self.listed(self.process), self.listed(self.support), self.listed(self.cpa)), ([], [], []))
        self.assertEqual(self.listed(self.owner), [self.case.case_id])

    def test_work_on_the_file_counts_as_own_and_a_person_exception_wins(self):
        self.close(20)
        CaseEvent.objects.create(case=self.case, kind='review', text='Verified', by=self.process, at=timezone.now())
        self.assertEqual(self.listed(self.process), [self.case.case_id])
        self.assertEqual(self.listed(self.billing), [])
        teams = {t: 'none' for t in ('caller', 'process', 'cpa', 'billing', 'support', 'compliance', 'hr')}
        self.set_rule(closed={'teams': teams, 'users': {str(self.billing.pk): 'all', '99999': 'all'}, 'grace': 0})
        self.assertEqual(self.listed(self.billing), [self.case.case_id])
        self.assertEqual(self.listed(self.support), [])
        self.assertNotIn('99999', self.call(self.owner, 'get', '/api/admin/visibility').json()['closed']['users'])  # unknown person dropped

    def test_bad_values_are_refused(self):
        r = self.call(self.owner, 'put', '/api/admin/visibility', {'closed': {'teams': {t: 'sometimes' for t in ('caller',)}, 'users': {}, 'grace': 7}})
        self.assertEqual(r.status_code, 400)
        r = self.call(self.owner, 'put', '/api/admin/visibility', {'irs': {'caller': 'edit', 'process': 'lots'}})
        self.assertEqual(r.status_code, 400)

    # ---- IRS
    def test_irs_status_can_be_hidden_viewed_or_updated_per_team(self):
        CaseFiling.objects.create(case=self.case)
        self.case.status = 'filed'
        self.case.save()
        self.assertIsNotNone(self.detail(self.cpa).json()['irs'])
        self.assertEqual(self.detail(self.cpa).json()['irsMode'], 'edit')
        self.assertEqual(self.detail(self.process).json()['irsMode'], 'view')
        base = {'caller': 'view', 'process': 'view', 'cpa': 'edit', 'billing': 'view', 'support': 'edit', 'compliance': 'edit', 'hr': 'none'}
        cfg = self.set_rule(irs={**base, 'process': 'none', 'cpa': 'view'})
        self.assertIsNone(self.detail(self.process).json()['irs'])  # hidden: not sent
        r = self.call(self.cpa, 'post', f'/api/filing/{self.case.case_id}/irs', {'part': 'fed', 'status': 'accepted'})
        self.assertEqual(r.status_code, 403)  # view only now
        self.set_rule(irs=base)
        r = self.call(self.cpa, 'post', f'/api/filing/{self.case.case_id}/irs', {'part': 'fed', 'status': 'accepted'})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(cfg['irs']['settings']['compliance'], 'edit')  # stored as chosen, but Compliance is always read-only
        comp = Profile.objects.create(email='c@firm.test', role=Role.COMPLIANCE, full_name='Comp', status='active')
        self.assertEqual(self.detail(comp).json()['irsMode'], 'view')
