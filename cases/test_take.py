from rest_framework.test import APITestCase

from accounts.models import Profile, Role
from audit.models import AuditEntry
from leads.models import Lead, LeadSource
from signin.tokens import issue_token

from . import services
from .models import CaseDocument


class UnassignedCpaFileTests(APITestCase):
    """A file waiting for a quote whose CPA no longer exists must not disappear: every CPA sees it and one takes it."""

    def setUp(self):
        mk = lambda e, r, n: Profile.objects.create(email=e, role=r, full_name=n, status='active')
        self.owner = mk('boss@firm.test', Role.OWNER, 'Boss')
        self.agent = mk('anita@firm.test', Role.CALLER, 'Anita K.')
        self.process = mk('nandini@firm.test', Role.PROCESS, 'Nandini P.')
        self.meera = mk('meera@firm.test', Role.CPA, 'Meera Rao')
        self.suresh = mk('suresh@firm.test', Role.CPA, 'Suresh Iyer')
        source = LeadSource.objects.filter(prefix='MT').first() or LeadSource.objects.create(name='Meta Ads', prefix='MT', next_number=1000)
        lead = Lead.objects.create(lead_id='MT-2601', name='Priya N', email='p@example.com', phone='2145550111', source=source, owner=self.agent, created_by=self.owner)
        self.case, _ = services.get_or_create_case(lead, self.agent, '1040')
        CaseDocument.objects.filter(case=self.case).update(status='approved')
        self.case.status = 'submitted'
        self.case.save()
        services.approve_case(self.case, self.meera, self.process, file_no='TP-0901')
        self.id = self.case.case_id

    def call(self, who, method, path, body=None):
        return getattr(self.client, method)(path, body or {}, format='json', HTTP_AUTHORIZATION='Bearer ' + issue_token(who)[0])

    def ids(self, who):
        return {c['id'] for c in self.call(who, 'get', '/api/cases').json()['results']}

    def test_a_forwarded_file_shows_for_that_cpa_only(self):
        self.assertIn(self.id, self.ids(self.meera))
        self.assertNotIn(self.id, self.ids(self.suresh))

    def test_a_file_with_no_cpa_shows_for_every_cpa_and_one_takes_it(self):
        self.meera.delete()  # the CPA it was given to is removed
        self.case.refresh_from_db()
        self.assertIsNone(self.case.review_cpa_id)
        self.assertIn(self.id, self.ids(self.suresh))
        r = self.call(self.suresh, 'post', f'/api/cases/{self.id}/take')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['reviewCpaId'], self.suresh.pk)
        self.assertTrue(AuditEntry.objects.filter(action='case.cpa_take').exists())
        self.assertEqual(self.call(self.suresh, 'post', f'/api/cases/{self.id}/take').status_code, 400)  # already taken

    def test_only_a_cpa_can_take_and_a_file_with_a_cpa_cannot_be_taken(self):
        self.assertEqual(self.call(self.suresh, 'post', f'/api/cases/{self.id}/take').status_code, 404)  # not unassigned, so not even visible to him
        self.meera.delete()
        for who in (self.agent, self.process):
            self.assertIn(self.call(who, 'post', f'/api/cases/{self.id}/take').status_code, (403, 404))
        self.case.refresh_from_db()
        self.assertIsNone(self.case.review_cpa_id)

    def test_other_stages_without_a_cpa_stay_hidden_from_cpas(self):
        self.case.review_cpa = None
        self.case.status = 'billing'
        self.case.save()
        self.assertNotIn(self.id, self.ids(self.suresh))
