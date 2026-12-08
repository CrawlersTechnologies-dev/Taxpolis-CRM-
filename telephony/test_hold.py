from datetime import timedelta

from django.test import override_settings
from django.utils import timezone

from audit.models import AuditEntry

from .models import TelCall
from .test_calls import CallTestCase as _Base


class HoldAndKeypadTests(_Base):
    """Hold / Resume and the keypad on a connected call. The server keeps the time on hold; keypad digits are never saved or logged."""

    def connected(self):
        cid = self.start(self.anita).json()['id']
        self.answer(self.anita, cid)
        return cid

    def hold(self, cid, on, who=None):
        return self.as_(who or self.anita).post(f'/api/telephony/calls/{cid}/hold', {'on': on}, format='json')

    def digits(self, cid, d, who=None):
        return self.as_(who or self.anita).post(f'/api/telephony/calls/{cid}/digits', {'digits': d}, format='json')

    def test_hold_and_resume_count_the_time_on_hold(self):
        cid = self.connected()
        r = self.hold(cid, True)
        self.assertEqual((r.status_code, r.json()['on_hold']), (200, True))
        TelCall.objects.filter(pk=cid).update(held_at=timezone.now() - timedelta(seconds=30))
        r = self.hold(cid, False)
        self.assertEqual((r.json()['on_hold'], r.json()['hold_seconds']), (False, 30))
        self.hold(cid, True)
        TelCall.objects.filter(pk=cid).update(held_at=timezone.now() - timedelta(seconds=10))
        r = self.end(self.anita, cid)
        self.assertEqual((r.json()['on_hold'], r.json()['hold_seconds']), (False, 40))  # hanging up while on hold closes it

    def test_only_on_a_connected_call_of_your_own(self):
        cid = self.start(self.anita).json()['id']
        self.assertEqual(self.hold(cid, True).status_code, 400)  # still ringing
        self.assertEqual(self.digits(cid, '1').status_code, 400)
        self.answer(self.anita, cid)
        self.assertEqual(self.hold(cid, True, who=self.dev).status_code, 404)
        self.assertEqual(self.digits(cid, '1', who=self.owner).status_code, 404)
        self.end(self.anita, cid)
        self.assertEqual(self.hold(cid, True).status_code, 400)  # ended

    def test_keypad_takes_only_keypad_keys_and_saves_nothing(self):
        cid = self.connected()
        self.assertEqual(self.digits(cid, '1').status_code, 200)
        self.assertEqual(self.digits(cid, '*#90').status_code, 200)
        for bad in ('', 'a', '1-2', '1' * 21):
            self.assertEqual(self.digits(cid, bad).status_code, 400, bad)
        self.hold(cid, True)
        self.assertEqual(self.digits(cid, '1').status_code, 400)  # not while on hold
        self.assertFalse(AuditEntry.objects.filter(event__contains='*#90').exists())
        self.assertFalse(AuditEntry.objects.filter(record__contains='*#90').exists())

    @override_settings(TWILIO_MODE='live')
    def test_a_real_call_says_it_is_not_connected_yet(self):
        call = TelCall.objects.create(lead=self.lead_a, by=self.anita, simulated=False, status='connected', answered_at=timezone.now())
        r = self.hold(call.pk, True)
        self.assertEqual(r.status_code, 400)
        self.assertIn('Twilio', str(r.json()))
        self.assertEqual(self.digits(call.pk, '1').status_code, 400)
