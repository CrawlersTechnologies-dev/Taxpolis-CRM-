from datetime import timedelta

from django.test import override_settings
from django.utils import timezone

from audit.models import AuditEntry
from leads.models import Lead
from leads.test_api import LeadApiTestCase

from .models import TelCall


@override_settings(TWILIO_MODE='fake', DEBUG=True)
class CallTestCase(LeadApiTestCase):
    def start(self, who, lead=None, **over):
        return self.as_(who).post('/api/telephony/calls', {'lead_id': (lead or self.lead_a).lead_id, **over}, format='json')

    def answer(self, who, call_id):
        return self.as_(who).post(f'/api/telephony/calls/{call_id}/answered', {}, format='json')

    def end(self, who, call_id):
        return self.as_(who).post(f'/api/telephony/calls/{call_id}/end', {}, format='json')


class StartingACallTests(CallTestCase):
    def test_an_agent_calls_their_own_lead_and_the_call_is_recorded_without_the_number(self):
        r = self.start(self.anita)
        self.assertEqual(r.status_code, 201, r.content)
        c = TelCall.objects.get()
        self.assertEqual((c.by_id, c.lead_id, c.status, c.simulated, c.last4), (self.anita.pk, self.lead_a.pk, 'ringing', True, '0101'))
        self.assertNotIn('5550101', ''.join(str(v) for v in r.json().values()))  # the response never carries the number

    def test_an_agent_cannot_call_another_agents_lead(self):
        self.assertEqual(self.start(self.anita, self.lead_d).status_code, 400)
        self.assertEqual(TelCall.objects.count(), 0)

    def test_a_do_not_call_or_no_consent_lead_is_refused(self):
        Lead.objects.filter(pk=self.lead_a.pk).update(consent_call=False)
        self.assertEqual(self.start(self.anita).status_code, 400)
        Lead.objects.filter(pk=self.lead_a.pk).update(consent_call=True, status='dnc')
        self.assertEqual(self.start(self.anita).status_code, 400)

    def test_roles_that_do_not_use_the_dialer_are_refused(self):
        for who in (self.cpa, self.compliance):
            self.assertIn(self.start(who).status_code, (400, 403), who.role)
        self.assertEqual(TelCall.objects.count(), 0)

    def test_the_alternate_number_is_used_only_when_there_is_one(self):
        self.assertEqual(self.start(self.anita, which='alt').status_code, 400)
        Lead.objects.filter(pk=self.lead_a.pk).update(alt_phone='4155550177')
        r = self.start(self.anita, which='alt')
        self.assertEqual(r.status_code, 201)
        self.assertEqual(TelCall.objects.get().last4, '0177')

    @override_settings(TWILIO_MODE='off')
    def test_without_a_provider_the_call_cannot_start(self):
        r = self.start(self.anita)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(TelCall.objects.count(), 0)

    def test_the_start_and_end_are_audited(self):
        cid = self.start(self.anita).json()['id']
        self.end(self.anita, cid)
        actions = set(AuditEntry.objects.values_list('action', flat=True))
        self.assertTrue({'call.start', 'call.end'} <= actions)


class HiddenNumbersTests(CallTestCase):
    def test_a_team_that_may_not_see_the_full_number_cannot_call_it_either(self):
        from accounts.models import PhoneVisibility
        PhoneVisibility.objects.update_or_create(role='caller', defaults={'mode': 'last4'})
        r = self.start(self.anita)
        self.assertEqual(r.status_code, 400)
        self.assertIn('hidden', str(r.json()))
        self.assertEqual(TelCall.objects.count(), 0)


class AnsweringAndEndingTests(CallTestCase):
    def test_the_length_is_measured_by_the_server_from_when_it_was_answered(self):
        cid = self.start(self.anita).json()['id']
        self.assertEqual(self.answer(self.anita, cid).json()['status'], 'connected')
        TelCall.objects.filter(pk=cid).update(answered_at=timezone.now() - timedelta(seconds=95))
        r = self.end(self.anita, cid).json()
        self.assertEqual((r['status'], r['minutes']), ('ended', 2))  # 95 seconds is 2 whole minutes, rounded up
        self.assertGreaterEqual(r['seconds'], 95)

    def test_a_call_never_answered_is_no_answer_with_zero_minutes(self):
        cid = self.start(self.anita).json()['id']
        r = self.end(self.anita, cid).json()
        self.assertEqual((r['status'], r['seconds'], r['minutes']), ('no_answer', 0, 0))

    def test_ending_twice_changes_nothing(self):
        cid = self.start(self.anita).json()['id']
        self.answer(self.anita, cid)
        first = self.end(self.anita, cid).json()
        self.assertEqual(self.end(self.anita, cid).json()['seconds'], first['seconds'])

    def test_the_browser_cannot_set_the_length(self):
        cid = self.start(self.anita).json()['id']
        self.answer(self.anita, cid)
        r = self.as_(self.anita).post(f'/api/telephony/calls/{cid}/end', {'seconds': 5000, 'minutes': 99}, format='json').json()
        self.assertLess(r['seconds'], 5)

    def test_nobody_else_can_touch_someones_call(self):
        cid = self.start(self.anita).json()['id']
        self.assertEqual(self.answer(self.dev, cid).status_code, 404)
        self.assertEqual(self.end(self.owner, cid).status_code, 404)
        self.assertEqual(TelCall.objects.get().status, 'ringing')

    def test_a_call_cannot_be_answered_twice(self):
        cid = self.start(self.anita).json()['id']
        self.answer(self.anita, cid)
        self.assertEqual(self.answer(self.anita, cid).status_code, 400)


class StatusTests(CallTestCase):
    def test_the_phone_panel_is_offered_only_in_simulator_mode_for_now(self):
        self.assertTrue(self.as_(self.anita).get('/api/telephony/status').json()['softphone'])
        with override_settings(TWILIO_MODE='off'):
            self.assertFalse(self.as_(self.anita).get('/api/telephony/status').json()['softphone'])
