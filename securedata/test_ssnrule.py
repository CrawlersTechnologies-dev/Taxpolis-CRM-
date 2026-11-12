from audit.models import AuditEntry
from cases.test_journey import WholeJourneyTests
from filing.tests import FileReturnTests
from securedata.models import ProtectedDetails


class SsnRuleTests(FileReturnTests):
    """No SSN on file blocks "finish filing work" and "mark filed". Only the Owner can go ahead, with a written reason that is audited."""

    def no_ssn(self):
        ProtectedDetails.objects.filter(lead=self.lead).update(ssn_last4='')

    def test_filing_is_blocked_without_an_ssn_and_the_reason_is_clear(self):
        self.no_ssn()
        r = self.file()
        self.assertEqual(r.status_code, 400)
        self.assertEqual((r.json()['ssn_missing'], r.json()['can_override']), ('yes', 'no'))
        self.assertIn('No SSN is on file', r.json()['detail'])
        self.case.refresh_from_db()
        self.assertEqual(self.case.status, 'verified')

    def test_a_client_with_no_protected_record_at_all_is_blocked_too(self):
        ProtectedDetails.objects.filter(lead=self.lead).delete()
        self.assertEqual(self.file().status_code, 400)

    def test_the_owner_can_override_with_a_reason_and_it_is_audited(self):
        self.no_ssn()
        self.assertEqual(self.file(who=self.owner).status_code, 400)                      # no reason
        self.assertEqual(self.file(who=self.owner, ssn_override='ok').status_code, 400)   # too short
        r = self.file(who=self.owner, ssn_override='Client has an ITIN being issued, SSN not needed')
        self.assertEqual(r.status_code, 200, r.content)
        self.case.refresh_from_db()
        self.assertEqual(self.case.status, 'filed')
        entry = AuditEntry.objects.get(action='ssn.override')
        self.assertEqual(entry.result, 'alert')
        self.assertIn('ITIN', entry.event)

    def test_the_cpa_cannot_override(self):
        self.no_ssn()
        self.assertEqual(self.file(ssn_override='Please let this through anyway').status_code, 400)
        self.assertFalse(AuditEntry.objects.filter(action='ssn.override').exists())

    def test_with_an_ssn_nothing_changes(self):
        self.assertEqual(self.file().status_code, 200)
        self.assertFalse(AuditEntry.objects.filter(action='ssn.override').exists())
