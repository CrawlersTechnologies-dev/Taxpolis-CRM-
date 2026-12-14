from audit.models import AuditEntry

from .models import LeadEvent
from .test_api import LeadApiTestCase


class OutsideHoursTests(LeadApiTestCase):
    """"Call anyway" outside 8 AM to 9 PM in the client's time zone is written to the audit log and the lead's history."""

    def test_call_anyway_is_logged_with_who_which_lead_and_the_clients_time(self):
        r = self.as_(self.anita).post(f'/api/leads/{self.lead_a.lead_id}/outside-hours', {'local': '10:35 PM PST'}, format='json')
        self.assertEqual(r.status_code, 200)
        e = AuditEntry.objects.get(action='call.outside_hours')
        self.assertEqual(e.event, 'Call outside calling hours')
        self.assertIn(self.lead_a.lead_id, e.record)
        self.assertIn('10:35 PM PST', e.record)
        self.assertEqual((e.user_id, e.result), (self.anita.pk, 'alert'))
        self.assertTrue(LeadEvent.objects.filter(lead=self.lead_a, text__contains='outside calling hours').exists())

    def test_a_person_who_cannot_see_the_lead_cannot_log_for_it(self):
        self.assertEqual(self.as_(self.dev).post(f'/api/leads/{self.lead_a.lead_id}/outside-hours', {}, format='json').status_code, 404)
        self.assertFalse(AuditEntry.objects.filter(action='call.outside_hours').exists())

    def test_odd_characters_in_the_time_text_are_not_kept(self):
        self.as_(self.anita).post(f'/api/leads/{self.lead_a.lead_id}/outside-hours', {'local': '<b>9:00 PM</b>' + 'x' * 50}, format='json')
        self.assertNotIn('<', AuditEntry.objects.get(action='call.outside_hours').record)
