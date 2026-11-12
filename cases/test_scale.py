import time

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import Profile, Role
from leads.models import Lead, LeadSource
from signin.tokens import issue_token

from .models import Case, CaseDocument

STATUSES = ['link_shared', 'submitted', 'returned', 'cpa_review', 'billing', 'invoiced', 'paid', 'in_progress', 'esign', 'verified', 'filed', 'closed']
N = 3000


class ThousandsOfCasesTests(APITestCase):
    """A busy season has thousands of cases. One page, the counts and the filters must stay quick and must not ask the database more
    questions as the number of cases grows."""

    @classmethod
    def setUpTestData(cls):
        cls.owner = Profile.objects.create(email='boss@scale.test', role=Role.OWNER, full_name='Boss', status='active')
        agent = Profile.objects.create(email='anita@scale.test', role=Role.CALLER, full_name='Anita K.', status='active')
        source = LeadSource.objects.filter(prefix='MT').first() or LeadSource.objects.create(name='Meta Ads', prefix='MT', next_number=1000)
        Lead.objects.bulk_create([Lead(lead_id=f'MT-{10000 + i}', name=f'Client {i:04d}', email=f'c{i}@example.com', phone=f'21455{i:05d}', source=source, owner=agent, created_by=cls.owner) for i in range(N)])
        leads = list(Lead.objects.filter(lead_id__startswith='MT-1').order_by('id')[:N])
        now = timezone.now()
        Case.objects.bulk_create([Case(case_id=f'TX-{20000 + i}', lead=l, agent=agent, status=STATUSES[i % len(STATUSES)], status_since=now) for i, l in enumerate(leads)])
        cases = list(Case.objects.all())
        CaseDocument.objects.bulk_create([CaseDocument(case=c, name=n) for c in cases for n in ('W-2', 'Passport')])

    def get(self, query):
        t = time.time()
        with CaptureQueriesContext(connection) as q:
            r = self.client.get('/api/cases' + query, HTTP_AUTHORIZATION='Bearer ' + issue_token(self.owner)[0])
        self.assertEqual(r.status_code, 200)
        return r.json(), len(q), time.time() - t

    def test_a_page_with_counts_is_quick_and_uses_a_fixed_number_of_queries(self):
        d, queries, secs = self.get('?page=1&page_size=50&counts=1&exclude=link_shared')
        self.assertEqual((len(d['results']), d['total']), (50, N - N // len(STATUSES)))
        self.assertEqual(sum(d['by_status'].values()), N)
        self.assertLess(queries, 60)
        self.assertLess(secs, 4, f'{secs:.1f}s for one page of {N} cases')

    def test_filters_and_search_stay_quick(self):
        for query in ('?chip=late&page=1&page_size=50', '?status=billing,invoiced,paid&page=1&page_size=50', '?q=Client 29&page=1&page_size=50', '?chip=mine&page=1&page_size=50'):
            d, queries, secs = self.get(query)
            self.assertLess(secs, 4, query)
            self.assertLess(queries, 60, query)

    def test_a_small_page_costs_about_the_same_queries_as_a_bigger_one(self):
        _, small, _ = self.get('?page=1&page_size=5')
        _, big, _ = self.get('?page=1&page_size=100')
        self.assertLessEqual(big, small + 2)
