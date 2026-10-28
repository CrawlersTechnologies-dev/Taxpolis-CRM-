from datetime import datetime, timedelta, timezone as tz

from audit.models import AuditEntry
from leads.test_api import LeadApiTestCase
from signin.models import AuthEvent

from .models import Incident

WIN = 'Mozilla/5.0 (Windows NT 10.0) Chrome/120.0 Safari/537.36'
ANDROID = 'Mozilla/5.0 (Linux; Android 13) Chrome/120.0 Mobile Safari/537.36'
DAY = timedelta(days=1)


def at_ist(days_ago, hour):
    """A moment at this India-time hour, some days ago."""
    ist = tz(timedelta(hours=5, minutes=30))
    base = datetime.now(ist) - days_ago * DAY
    return base.replace(hour=hour, minute=0, second=0, microsecond=0)


class SigninMonitorTests(LeadApiTestCase):
    def ev(self, kind, when, who=None, ip='103.1.1.1', ua=WIN, email=None):
        who = who or self.anita
        e = AuthEvent.objects.create(kind=kind, email=email or who.email, profile=None if kind != 'signed_in' else who, ip=ip, user_agent=ua)
        AuthEvent.objects.filter(pk=e.pk).update(at=when)
        return e

    def get(self, who=None, **params):
        return self.as_(who or self.compliance).get('/api/compliance/signins', params)

    def test_first_sign_in_is_not_flagged_but_new_device_network_and_hours_are(self):
        self.ev('signed_in', at_ist(3, 10))
        self.ev('signed_in', at_ist(1, 23), ip='49.36.1.1', ua=ANDROID)
        rows = self.get(filter='all').json()['rows']
        self.assertEqual(rows[0]['flags'], ['New device', 'New network address', 'Outside working hours (11:00 PM IST)'])
        self.assertEqual(rows[1]['flags'], [])
        self.assertEqual(rows[0]['device'], 'Android · Chrome')

    def test_failed_attempts_before_a_success(self):
        base = at_ist(1, 12)
        for i in range(3):
            self.ev('otp_wrong', base - timedelta(minutes=30 - i), email=self.anita.email)
        self.ev('signed_in', base)
        d = self.get().json()
        self.assertEqual(d['rows'][0]['flags'], ['3 failed attempts before'])
        self.assertEqual(d['counts']['fail'], 3)

    def test_ok_review_and_escalation_create_incident(self):
        a = self.ev('signed_in', at_ist(3, 10))
        b = self.ev('signed_in', at_ist(2, 3))
        c = self.ev('signed_in', at_ist(1, 2))
        self.assertEqual(self.get().json()['kpis']['to_review'], 2)
        r = self.as_(self.compliance).post(f'/api/compliance/signins/{b.pk}/review', {'action': 'ok'}, format='json')
        self.assertEqual(r.status_code, 204)
        r = self.as_(self.compliance).post(f'/api/compliance/signins/{c.pk}/review', {'action': 'escalate', 'note': 'Not me, says Anita'}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(Incident.objects.get().category, 'Suspicious access')
        self.assertEqual(self.get().json()['kpis']['to_review'], 0)
        self.assertEqual(self.get(filter='rev').json()['counts']['rev'], 2)
        self.assertTrue(AuditEntry.objects.filter(action='compliance.signin.escalate').exists())
        again = self.as_(self.compliance).post(f'/api/compliance/signins/{b.pk}/review', {'action': 'ok'}, format='json')
        self.assertEqual(again.status_code, 400)
        self.assertEqual(self.as_(self.compliance).post(f'/api/compliance/signins/{a.pk + 999}/review', {'action': 'ok'}, format='json').status_code, 404)

    def test_others_refused(self):
        for who in (self.anita, self.support, self.cpa):
            self.assertEqual(self.get(who).status_code, 403)
