from django.db import connection
from django.test.utils import CaptureQueriesContext

from accounts.models import Role
from cases import services as case_services
from leads.models import Lead
from leads.test_api import LeadApiTestCase

from . import rules


class RuleCacheTests(LeadApiTestCase):
    def setUp(self):
        super().setUp()
        self.billing = self.person(Role.BILLING, 'Bina L.')
        for i in range(30):
            lead = Lead.objects.create(name=f'Client {i}', phone=f'21455{i:05d}', source=self.mt, owner=self.anita)
            case, _ = case_services.get_or_create_case(lead, self.anita, '1040')

    def test_a_long_case_list_reads_the_rules_once_not_once_per_case(self):
        with CaptureQueriesContext(connection) as ctx:
            r = self.as_(self.billing).get('/api/cases')
        self.assertEqual(r.status_code, 200)
        rule_reads = [q for q in ctx.captured_queries if 'visibility_rule' in q['sql']]
        self.assertLessEqual(len(rule_reads), 3, f'{len(rule_reads)} rule reads for {len(r.json()["results"])} cases')

    def test_a_changed_rule_applies_to_the_very_next_request(self):
        case = self.as_(self.anita).get('/api/cases').json()['results'][0]
        self.assertTrue(case['feeHidden'])  # agents don't see fees by default
        rules.save_fees({'caller': {'cur': True, 'prev': True}}, self.owner)
        case = self.as_(self.anita).get('/api/cases').json()['results'][0]
        self.assertFalse(case['feeHidden'])

    def test_nothing_is_kept_outside_a_request(self):
        rules.save_fees({'caller': {'cur': True}}, self.owner)
        self.assertTrue(rules.fee_settings()['caller']['cur'])
        rules.save_fees({'caller': {'cur': False}}, self.owner)
        self.assertFalse(rules.fee_settings()['caller']['cur'])
