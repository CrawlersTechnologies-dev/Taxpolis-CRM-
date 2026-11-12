from audit.models import AuditEntry
from leads.models import LeadEvent
from leads.test_api import LeadApiTestCase
from messaging.models import ClientMessage


class ReviewTests(LeadApiTestCase):
    def setUp(self):
        super().setUp()
        self.bad = ClientMessage.objects.create(lead=self.lead_a, channel='email', direction='out', subject='Refund', body='We guarantee your refund.', by=self.anita)
        self.ok = ClientMessage.objects.create(lead=self.lead_a, channel='email', direction='out', subject='Hello', body='Please send the W-2.', by=self.anita)
        self.note = LeadEvent.objects.create(lead=self.lead_a, kind='remark', text='Client wants to pay me directly on PayPal', by=self.anita)

    def test_scans_emails_and_notes(self):
        d = self.as_(self.compliance).get('/api/compliance/review').json()
        by_ref = {(i['kind'], i['ref']): i for i in d['items']}
        self.assertEqual(by_ref[('email', self.bad.pk)]['hits'], ['Guaranteed refund promise'])
        self.assertEqual(by_ref[('email', self.ok.pk)]['hits'], [])
        self.assertEqual(by_ref[('note', self.note.pk)]['hits'], ['Off-platform payment'])
        self.assertEqual(d['kpis']['open'], 2)

    def test_verdict_is_saved_and_audited(self):
        r = self.as_(self.compliance).post(f'/api/compliance/review/email/{self.bad.pk}', {'status': 'violation', 'note': 'Coached'}, format='json')
        self.assertEqual(r.status_code, 204)
        d = self.as_(self.compliance).get('/api/compliance/review').json()
        self.assertEqual(d['kpis']['violations'], 1)
        self.assertEqual(d['kpis']['open'], 1)
        self.as_(self.compliance).post(f'/api/compliance/review/email/{self.bad.pk}', {'status': 'clean'}, format='json')
        self.assertEqual(AuditEntry.objects.filter(action='compliance.review').count(), 2)

    def test_others_refused_and_unknown_item(self):
        self.assertEqual(self.as_(self.anita).get('/api/compliance/review').status_code, 403)
        self.assertEqual(self.as_(self.support).post(f'/api/compliance/review/email/{self.bad.pk}', {'status': 'clean'}, format='json').status_code, 403)
        self.assertEqual(self.as_(self.compliance).post('/api/compliance/review/email/99999', {'status': 'clean'}, format='json').status_code, 404)
        self.assertEqual(self.as_(self.compliance).post(f'/api/compliance/review/sms/{self.bad.pk}', {'status': 'clean'}, format='json').status_code, 404)


class DialerCallReviewTests(LeadApiTestCase):
    """Calls logged in the Dialer are listed for Compliance, scanned for risky wording and can be reviewed like the rest."""

    def setUp(self):
        super().setUp()
        from leads.models import LeadCall
        self.call = LeadCall.objects.create(lead=self.lead_a, by=self.anita, outcome='interested', minutes=5, notes='He will pay me directly on PayPal')
        self.quiet = LeadCall.objects.create(lead=self.lead_a, by=self.anita, outcome='no_answer')

    def test_calls_are_listed_with_outcome_and_minutes_and_scanned(self):
        d = self.as_(self.compliance).get('/api/compliance/review').json()
        by_ref = {(i['kind'], i['ref']): i for i in d['items']}
        self.assertEqual((by_ref[('call', self.call.pk)]['minutes'], by_ref[('call', self.call.pk)]['outcome']), (5, 'Interested'))
        self.assertEqual(by_ref[('call', self.call.pk)]['hits'], ['Off-platform payment'])
        self.assertEqual(by_ref[('call', self.quiet.pk)]['hits'], [])
        self.assertEqual(d['kpis']['calls'], 2)

    def test_a_call_can_be_reviewed(self):
        r = self.as_(self.compliance).post(f'/api/compliance/review/call/{self.call.pk}', {'status': 'violation', 'note': 'Coached'}, format='json')
        self.assertEqual(r.status_code, 204)
        self.assertEqual(self.as_(self.compliance).post('/api/compliance/review/call/99999', {'status': 'clean'}, format='json').status_code, 404)
