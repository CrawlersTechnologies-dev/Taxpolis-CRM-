from datetime import timedelta

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import Profile, Role
from leads.models import Lead, LeadSource
from signin.tokens import issue_token

from .models import Case, CaseStatus


class CaseListPagingTests(APITestCase):
    """The case list is narrowed, counted and paged in the database."""

    def setUp(self):
        mk = lambda e, r, n: Profile.objects.create(email=e, role=r, full_name=n, status='active')
        self.owner = mk('boss@list.test', Role.OWNER, 'Boss')
        self.anita = mk('anita@list.test', Role.CALLER, 'Anita K.')
        self.dev = mk('dev@list.test', Role.CALLER, 'Dev S.')
        self.meera = mk('meera@list.test', Role.CPA, 'Meera Rao')
        self.suresh = mk('suresh@list.test', Role.CPA, 'Suresh Iyer')
        self.source = LeadSource.objects.filter(prefix='MT').first() or LeadSource.objects.create(name='Meta Ads', prefix='MT', next_number=1000)
        self.n = 0

    def make(self, status, agent=None, name=None, days_in_stage=0, **over):
        self.n += 1
        lead = Lead.objects.create(lead_id=f'MT-{3000 + self.n}', name=name or f'Client {self.n:02d}', email=f'c{self.n}@example.com', phone=f'214555{self.n:04d}', source=self.source, owner=agent or self.anita)
        case = Case.objects.create(case_id=f'TX-{7000 + self.n}', lead=lead, status=status, agent=agent or self.anita, **over)
        Case.objects.filter(pk=case.pk).update(status_since=timezone.now() - timedelta(days=days_in_stage, hours=self.n))
        return case

    def get(self, who, query=''):
        r = self.client.get('/api/cases' + query, HTTP_AUTHORIZATION='Bearer ' + issue_token(who)[0])
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def test_pages_have_a_size_a_total_and_clamp_to_the_last_page(self):
        for _ in range(23):
            self.make('billing')
        d = self.get(self.owner, '?page=1&page_size=10')
        self.assertEqual((len(d['results']), d['total'], d['pages'], d['page']), (10, 23, 3, 1))
        self.assertEqual(len(self.get(self.owner, '?page=3&page_size=10')['results']), 3)
        self.assertEqual(self.get(self.owner, '?page=99&page_size=10')['page'], 3)
        ids = [c['id'] for p in (1, 2, 3) for c in self.get(self.owner, f'?page={p}&page_size=10')['results']]
        self.assertEqual((len(ids), len(set(ids))), (23, 23))  # every case once, none repeated across pages
        self.assertEqual(self.get(self.owner)['total'], 23)  # no page asked for: everything, as before
        self.assertLessEqual(len(self.get(self.owner, '?page=1&page_size=9999')['results']), 200)

    def test_status_exclude_chips_and_counts(self):
        for s in ('billing', 'billing', 'invoiced', 'cpa_review', 'closed', 'link_shared'):
            self.make(s)
        self.make('cpa_review', days_in_stage=5)  # past its 2 days
        d = self.get(self.owner, '?counts=1')
        self.assertEqual(d['by_status']['billing'], 2)
        self.assertEqual((d['chips']['open'], d['chips']['closed'], d['chips']['late'], d['chips']['billing'], d['chips']['client']), (6, 1, 1, 2, 1))
        self.assertEqual(self.get(self.owner, '?status=billing,invoiced')['total'], 3)
        self.assertEqual(self.get(self.owner, '?exclude=link_shared,closed')['total'], 5)
        self.assertEqual(self.get(self.owner, '?chip=late')['total'], 1)
        self.assertEqual(self.get(self.owner, '?chip=closed')['total'], 1)

    def test_mine_follows_who_may_act(self):
        mine = self.make('cpa_review', review_cpa=self.meera)
        self.make('cpa_review', review_cpa=self.suresh)
        self.make('in_progress', exec_cpa=self.meera)
        self.make('billing')
        self.assertEqual(self.get(self.meera, '?chip=mine')['total'], 2)
        self.assertIn(mine.case_id, [c['id'] for c in self.get(self.meera, '?chip=mine')['results']])
        self.assertEqual(self.get(self.meera, '?counts=1')['chips']['mine'], 2)

    def test_search_and_paging_work_together_and_each_person_sees_only_their_cases(self):
        for i in range(12):
            self.make('billing', name=f'Priya Match {i:02d}')
        for _ in range(3):
            self.make('billing', agent=self.dev, name='Other Person')
        d = self.get(self.owner, '?q=priya&page=2&page_size=5')
        self.assertEqual((d['total'], len(d['results']), d['pages']), (12, 5, 3))
        self.assertEqual(self.get(self.dev, '?counts=1')['chips']['open'], 3)  # an agent's counts are about their own cases only
        self.assertEqual(self.get(self.dev)['total'], 3)

    def test_file_type_returning_and_year_filters(self):
        self.make('billing', file_types=['Standard'])
        self.make('billing', file_types=['Itemized', 'Schedule E (rental)'], old_file_nos='TP-0100')
        self.make('billing', file_types=[])
        self.assertEqual(self.get(self.owner, '?file_type=Standard')['total'], 1)
        self.assertEqual(self.get(self.owner, '?file_type=Schedule E (rental)')['total'], 1)
        self.assertEqual(self.get(self.owner, '?file_type=__none')['total'], 1)
        self.assertEqual((self.get(self.owner, '?returning=yes')['total'], self.get(self.owner, '?returning=no')['total']), (1, 2))
        self.assertEqual(self.get(self.owner, '?year=1999')['total'], 0)

    def test_file_type_counts_and_the_business_group(self):
        self.make('billing', file_types=['Standard'])
        self.make('billing', file_types=['Standard', 'Business · LLC'])
        self.make('billing', file_types=['Schedule C'])
        self.make('billing', file_types=[])
        self.make('link_shared', file_types=['Standard'])  # still waiting for documents: not on the tracker, so not counted
        d = self.get(self.owner, '?exclude=link_shared&counts=1&type_counts=1')
        c = d['file_type_counts']
        self.assertEqual((c['Standard'], c['Business · LLC'], c['Schedule C'], c['__biz'], c['__none']), (2, 1, 1, 2, 1))
        self.assertNotIn('file_type_counts', self.get(self.owner, '?counts=1'))  # only when asked
        self.assertEqual(self.get(self.owner, '?exclude=link_shared&file_type=__biz')['total'], 2)
        # an agent's numbers are about their own cases only
        self.make('billing', agent=self.dev, file_types=['Standard'])
        self.assertEqual(self.get(self.dev, '?counts=1&type_counts=1')['file_type_counts']['Standard'], 1)

    def test_the_number_of_database_queries_does_not_grow_with_the_number_of_cases(self):
        for _ in range(3):
            self.make('invoiced')
        with CaptureQueriesContext(connection) as small:
            self.get(self.owner)
        for _ in range(20):
            self.make('invoiced')
        with CaptureQueriesContext(connection) as big:
            self.get(self.owner)
        self.assertLessEqual(len(big), len(small) + 3)

    def test_since_days_keeps_recent_stage_changes_only(self):
        self.make('verified', days_in_stage=2)
        self.make('verified', days_in_stage=30)
        self.assertEqual(self.get(self.owner, '?status=verified&since_days=14')['total'], 1)

    def test_review_stats_and_billing_summary_are_single_numbers_for_their_team(self):
        from billing.models import Invoice
        from decimal import Decimal
        from .models import CaseReview
        case = self.make('invoiced')
        CaseReview.objects.create(case=case, round=1, by=self.owner, result='returned', remarks='x')
        CaseReview.objects.create(case=case, round=2, by=self.owner, result='approved', remarks='y')
        r = self.client.get('/api/cases/review-stats', HTTP_AUTHORIZATION='Bearer ' + issue_token(self.owner)[0])
        self.assertEqual((r.json()['reviews'], r.json()['return_rate']), (2, 50))
        self.assertEqual(self.client.get('/api/cases/review-stats', HTTP_AUTHORIZATION='Bearer ' + issue_token(self.anita)[0]).status_code, 403)
        Invoice.objects.create(case=case, number='INV-9001', fee=Decimal('300'), discount=Decimal('20'), shared_at=timezone.now())
        b = self.client.get('/api/billing/summary', HTTP_AUTHORIZATION='Bearer ' + issue_token(self.owner)[0]).json()
        self.assertEqual((b['outstanding'], b['outstanding_count'], b['discounts']), (280.0, 1, 20.0))
        self.assertEqual(self.client.get('/api/billing/summary', HTTP_AUTHORIZATION='Bearer ' + issue_token(self.anita)[0]).status_code, 403)

    def test_the_filed_returns_chips_filter_and_count_in_the_database(self):
        from filing.models import CaseFiling, ClientInformed
        now = timezone.now()
        old = self.make('filed', refund_status='refund')
        CaseFiling.objects.create(case=old, filed_at=now - timedelta(days=9), fed_status='filed', method='Paper filing')
        informed = self.make('filed', refund_status='due_f')
        f = CaseFiling.objects.create(case=informed, filed_at=now - timedelta(days=1), fed_status='accepted')
        ClientInformed.objects.create(filing=f, by=self.owner)
        rejected = self.make('closed')
        CaseFiling.objects.create(case=rejected, filed_at=now - timedelta(days=20), fed_status='rejected', state_status='accepted')
        c = self.get(self.owner, '?status=filed,closed&counts=1&filed_counts=1')['chips']
        self.assertEqual((c['irs_check'], c['not_informed'], c['refund'], c['due'], c['rejected'], c['paper']), (1, 2, 1, 1, 1, 1))
        ids = lambda chip: [x['id'] for x in self.get(self.owner, f'?status=filed,closed&chip={chip}')['results']]
        self.assertEqual(ids('irs_check'), [old.case_id])
        self.assertEqual(ids('due'), [informed.case_id])
        self.assertEqual(ids('rejected'), [rejected.case_id])
        self.assertEqual(sorted(ids('not_informed')), sorted([old.case_id, rejected.case_id]))
        self.assertEqual(self.get(self.owner, '?status=filed,closed&sort=filed')['results'][0]['id'], informed.case_id)  # newest filing first


class ReturningChipsAndMessageAllTests(CaseListPagingTests):
    """Case tracker: ↺ Returning and New clients chips (old file numbers decide), and Message all's list of every client."""

    def test_returning_and_new_chips_count_and_filter(self):
        self.make('billing', old_file_nos='TP-0117')
        self.make('cpa_review', old_file_nos='TP-0220,TP-0118')
        self.make('billing')
        d = self.get(self.owner, '?counts=1')
        self.assertEqual((d['chips']['ret'], d['chips']['newc']), (2, 1))
        self.assertEqual(self.get(self.owner, '?chip=ret')['total'], 2)
        self.assertEqual([c['oldFileNos'] for c in self.get(self.owner, '?chip=newc')['results']], [[]])

    def test_message_all_gets_every_client_of_the_list_not_one_page(self):
        for _ in range(7):
            self.make('billing')
        self.make('closed')
        d = self.get(self.owner, '?chip=open&page=1&page_size=5&lead_ids=1')
        self.assertEqual((len(d['lead_ids']), d['total'], d['max']), (7, 7, 200))
        self.assertTrue(self.get(self.owner, '?counts=1')['can_message_all'])

    def test_only_team_leads_and_the_owner_get_message_all(self):
        self.make('billing')
        self.assertFalse(self.get(self.anita, '?counts=1')['can_message_all'])
        r = self.client.get('/api/cases?lead_ids=1', HTTP_AUTHORIZATION='Bearer ' + issue_token(self.anita)[0])
        self.assertEqual(r.status_code, 403)
