from accounts.models import Profile, Role
from audit.models import AuditEntry
from leads.test_api import LeadApiTestCase
from work.models import Notification


class ManageStaffTests(LeadApiTestCase):
    """The Owner edits a person's name or role, switches their access off and back on."""

    def api(self, method, who, path, body=None):
        return getattr(self.as_(who), method)(f'/api/staff/{path}', body or {}, format='json')

    def test_edit_name_and_role_is_audited_and_the_person_is_told(self):
        r = self.api('patch', self.owner, self.anita.pk, {'full_name': 'Anita Kumar', 'role': 'support'})
        self.assertEqual(r.status_code, 200, r.content)
        self.anita.refresh_from_db()
        self.assertEqual((self.anita.full_name, self.anita.role), ('Anita Kumar', 'support'))
        self.assertEqual(set(r.json()['holding']), {'leads', 'cases', 'tasks'})
        entry = AuditEntry.objects.get(action='staff.edit')
        self.assertIn('role', entry.event)
        self.assertTrue(Notification.objects.filter(recipient=self.anita, text__contains='Your role is now').exists())

    def test_changing_to_a_role_without_team_leads_removes_the_team_lead_flag(self):
        Profile.objects.filter(pk=self.anita.pk).update(team_lead=True)
        self.api('patch', self.owner, self.anita.pk, {'role': 'cpa'})
        self.anita.refresh_from_db()
        self.assertFalse(self.anita.team_lead)

    def test_bad_edits_are_refused(self):
        self.assertEqual(self.api('patch', self.owner, self.anita.pk, {}).status_code, 400)
        self.assertEqual(self.api('patch', self.owner, self.anita.pk, {'role': 'owner'}).status_code, 400)
        self.assertEqual(self.api('patch', self.owner, self.anita.pk, {'role': 'client'}).status_code, 400)
        self.assertEqual(self.api('patch', self.owner, self.anita.pk, {'full_name': 'A'}).status_code, 400)
        self.assertEqual(self.api('patch', self.owner, self.owner.pk, {'role': 'caller'}).status_code, 404)  # the Owner cannot change their own role
        self.assertEqual(self.api('patch', self.owner, 99999, {'full_name': 'Nobody Here'}).status_code, 404)

    def test_deactivate_blocks_sign_in_at_once_and_shows_what_they_hold(self):
        r = self.api('post', self.owner, f'{self.anita.pk}/deactivate', {'reason': 'Left the company'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['status'], 'deactivated')
        self.assertIn('leads', r.json()['holding'])
        self.assertEqual(self.as_(self.anita).get('/api/me').status_code, 403)           # the open session stops working
        self.assertEqual(self.api('post', self.owner, f'{self.anita.pk}/deactivate').status_code, 400)  # already off
        entry = AuditEntry.objects.get(action='staff.deactivate')
        self.assertEqual(entry.result, 'alert')
        self.assertIn('Left the company', entry.event)

    def test_nobody_can_deactivate_the_owner_or_themselves(self):
        self.assertEqual(self.api('post', self.owner, f'{self.owner.pk}/deactivate').status_code, 404)
        self.assertEqual(self.api('post', self.anita, f'{self.anita.pk}/deactivate').status_code, 403)

    def test_reactivate_restores_access(self):
        self.api('post', self.owner, f'{self.anita.pk}/deactivate')
        r = self.api('post', self.owner, f'{self.anita.pk}/reactivate')
        self.assertEqual(r.status_code, 200)
        self.assertIn(r.json()['status'], ('active', 'invited'))
        self.assertEqual(self.api('post', self.owner, f'{self.anita.pk}/reactivate').status_code, 400)  # not deactivated any more
        self.assertTrue(AuditEntry.objects.filter(action='staff.reactivate').exists())

    def test_only_the_owner_can_manage_staff(self):
        for who in (self.anita, self.support, self.compliance, self.process):
            self.assertEqual(self.api('patch', who, self.dev.pk, {'full_name': 'Someone Else'}).status_code, 403, who.role)
            self.assertEqual(self.api('post', who, f'{self.dev.pk}/deactivate').status_code, 403, who.role)
            self.assertEqual(self.api('post', who, f'{self.dev.pk}/reactivate').status_code, 403, who.role)
