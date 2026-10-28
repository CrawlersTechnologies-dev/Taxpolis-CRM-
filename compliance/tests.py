from datetime import timedelta

from django.utils import timezone

from audit.models import AuditEntry
from leads.test_api import LeadApiTestCase

from .models import Warning

BODY = 'Promised a guaranteed refund on a recorded call.'


class WarningTests(LeadApiTestCase):
    def issue(self, who, person, severity='Warning', **extra):
        data = {'person_id': person.id, 'severity': severity, 'category': 'Risky language', 'reason': BODY, **extra}
        return self.as_(who).post('/api/compliance/warnings', data, format='json')

    def test_compliance_issues_and_lists(self):
        r = self.issue(self.compliance, self.anita)
        self.assertEqual(r.status_code, 201, r.content)
        w = Warning.objects.get()
        self.assertEqual(r.json()['id'], f'W-{100 + w.pk}')
        listing = self.as_(self.compliance).get('/api/compliance/warnings').json()
        self.assertEqual(len(listing['warnings']), 1)
        self.assertEqual(listing['warnings'][0]['person']['name'], 'Anita K.')
        self.assertTrue(AuditEntry.objects.filter(action='compliance.warning').exists())

    def test_other_roles_cannot_issue_or_list(self):
        for who in (self.anita, self.support, self.cpa):
            self.assertEqual(self.issue(who, self.dev).status_code, 403)
            self.assertEqual(self.as_(who).get('/api/compliance/warnings').status_code, 403)
        self.assertEqual(Warning.objects.count(), 0)

    def test_short_reason_and_self_warning_refused(self):
        self.assertEqual(self.issue(self.compliance, self.anita, reason='bad').status_code, 400)
        self.assertEqual(self.issue(self.compliance, self.compliance).status_code, 404)

    def test_person_sees_only_their_own_and_acknowledges(self):
        self.issue(self.compliance, self.anita)
        self.assertEqual(len(self.as_(self.dev).get('/api/compliance/warnings/mine').json()), 0)
        mine = self.as_(self.anita).get('/api/compliance/warnings/mine').json()
        self.assertEqual(len(mine), 1)
        wid = mine[0]['id']
        self.assertEqual(self.as_(self.dev).post(f'/api/compliance/warnings/{wid}/ack', {}, format='json').status_code, 404)
        r = self.as_(self.anita).post(f'/api/compliance/warnings/{wid}/ack', {'reply': 'Understood.'}, format='json')
        self.assertEqual(r.status_code, 204)
        self.assertEqual(Warning.objects.get().reply, 'Understood.')
        self.assertEqual(len(self.as_(self.anita).get('/api/compliance/warnings/mine').json()), 0)
        self.assertTrue(AuditEntry.objects.filter(action='compliance.ack').exists())

    def test_third_warning_in_90_days_alerts(self):
        old = Warning.objects.create(person=self.anita, severity='Warning', category='Other', reason=BODY, issued_by=self.compliance)
        Warning.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=120))
        self.issue(self.compliance, self.anita)
        self.issue(self.compliance, self.anita, 'Notice')  # a notice does not count
        self.assertFalse(AuditEntry.objects.filter(action='compliance.warning.repeat').exists())
        self.issue(self.compliance, self.anita)
        r = self.issue(self.compliance, self.anita, 'Final warning')
        self.assertTrue(r.json()['alerted'])
        self.assertTrue(AuditEntry.objects.filter(action='compliance.warning.repeat').exists())


class IncidentTests(LeadApiTestCase):
    def log(self, who, **extra):
        data = {'category': 'Suspicious access', 'notes': 'Sign-in from a new country.', 'owner_id': self.compliance.id, **extra}
        return self.as_(who).post('/api/compliance/incidents', data, format='json')

    def test_log_list_and_change_status(self):
        r = self.log(self.compliance)
        self.assertEqual(r.status_code, 201, r.content)
        iid = r.json()['id']
        self.assertEqual(self.as_(self.owner).get('/api/compliance/incidents').json()['incidents'][0]['id'], iid)
        r = self.as_(self.compliance).post(f'/api/compliance/incidents/{iid}/status', {'status': 'Resolved'}, format='json')
        self.assertEqual(r.status_code, 200)
        self.assertIsNotNone(r.json()['closed_at'])
        r = self.as_(self.compliance).post(f'/api/compliance/incidents/{iid}/status', {'status': 'Investigating'}, format='json')
        self.assertIsNone(r.json()['closed_at'])
        self.assertTrue(AuditEntry.objects.filter(action='compliance.incident').exists())
        self.assertEqual(AuditEntry.objects.filter(action='compliance.incident.status').count(), 2)

    def test_others_refused_and_bad_input(self):
        for who in (self.anita, self.support, self.cpa):
            self.assertEqual(self.log(who).status_code, 403)
            self.assertEqual(self.as_(who).get('/api/compliance/incidents').status_code, 403)
        self.assertEqual(self.log(self.compliance, owner_id=self.anita.id).status_code, 400)
        self.assertEqual(self.log(self.compliance, category='Nonsense').status_code, 400)
        self.assertEqual(self.as_(self.compliance).post('/api/compliance/incidents/INC-999/status', {'status': 'Closed'}, format='json').status_code, 404)
