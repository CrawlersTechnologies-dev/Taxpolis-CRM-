from audit.models import AuditEntry
from accounts.models import Profile, Role

from .test_take import UnassignedCpaFileTests


class BillingNoteTests(UnassignedCpaFileTests):
    """Billing records the client's answer and remarks on a file; nobody else can."""

    def setUp(self):
        super().setUp()
        self.billing = Profile.objects.create(email='kiran@firm.test', role=Role.BILLING, full_name='Kiran B.', status='active')

    def note(self, who, body):
        return self.call(who, 'post', f'/api/cases/{self.id}/billing-note', body)

    def test_billing_sets_the_outcome_and_adds_remarks(self):
        r = self.note(self.billing, {'disposition': 'willpay'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['billDisposition'], 'willpay')
        r = self.note(self.billing, {'remark': 'Sent estimate on WhatsApp'})
        self.assertEqual(r.json()['billRemarks'][-1]['text'], 'Sent estimate on WhatsApp')
        self.assertEqual(r.json()['billRemarks'][-1]['by'], 'Kiran B.')
        self.assertEqual(AuditEntry.objects.filter(action='case.billing_note').count(), 2)
        self.assertEqual(self.note(self.billing, {'disposition': ''}).json()['billDisposition'], '')

    def test_bad_input_is_refused(self):
        self.assertEqual(self.note(self.billing, {'disposition': 'nonsense'}).status_code, 400)
        self.assertEqual(self.note(self.billing, {'remark': '   '}).status_code, 400)
        self.assertEqual(self.note(self.billing, {'remark': 'x' * 301}).status_code, 400)
        self.assertEqual(self.note(self.billing, {}).status_code, 400)

    def test_only_billing_and_the_owner_can_write_it(self):
        for who in (self.agent, self.process, self.meera):
            self.assertEqual(self.note(who, {'disposition': 'dnd'}).status_code, 403, who.role)
        self.assertEqual(self.note(self.owner, {'disposition': 'dnd'}).status_code, 200)
