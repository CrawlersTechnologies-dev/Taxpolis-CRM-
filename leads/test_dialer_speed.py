from django.db import connection
from django.test.utils import CaptureQueriesContext

from .models import Lead, LeadCall
from .test_api import LeadApiTestCase


class DialerSpeedTests(LeadApiTestCase):
    def test_the_dialer_uses_a_handful_of_queries_however_long_the_list(self):
        for i in range(150):
            lead = Lead.objects.create(name=f'Client {i}', phone=f'21455{i:05d}', source=self.mt, owner=self.anita)
            LeadCall.objects.create(lead=lead, by=self.anita, outcome='no_answer')
            LeadCall.objects.create(lead=lead, by=self.anita, outcome='no_answer')
        with CaptureQueriesContext(connection) as ctx:
            r = self.as_(self.anita).get('/api/leads/dialer')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.json()['queue']), 100)  # the next 100 only
        self.assertLessEqual(len(ctx), 25, f'{len(ctx)} queries')
