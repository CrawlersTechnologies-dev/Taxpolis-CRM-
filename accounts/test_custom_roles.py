from rest_framework.test import APIClient

from audit.models import AuditEntry

from . import permcatalog, roleperms
from .models import CustomRole, Profile, Role, RolePermissions
from .tests import SignedInTestCase, sign_in


class CustomRoleTests(SignedInTestCase):
    """Roles & permissions → New role: a role based on a built-in one, with its own switches, given on Team accounts."""

    def setUp(self):
        super().setUp()
        self.owner = self.sign_in_as(Role.OWNER)
        self.anita = Profile.objects.create(email='anita@test.local', full_name='Anita K.', role=Role.CALLER, status='active')

    def new(self, label='Senior agent', base='caller', **extra):
        return self.client.post('/api/admin/roles', {'label': label, 'description': 'Agents who can assign', 'base': base, **extra}, format='json')

    def test_a_new_role_copies_the_base_roles_switches_as_they_are_now(self):
        RolePermissions.objects.create(role=Role.CALLER, changes={'data.ssn': True})
        r = self.new()
        self.assertEqual(r.status_code, 201)
        d = r.json()
        self.assertEqual((d['label'], d['base'], d['custom'], d['values']['data.ssn']), ('Senior agent', 'caller', True, True))
        self.assertTrue(AuditEntry.objects.filter(action='role.create').exists())
        roles = self.client.get('/api/admin/roles').json()
        self.assertIn(d['key'], [x['key'] for x in roles['roles']])
        self.assertIn('caller', [b['key'] for b in roles['bases']])

    def test_names_must_be_new_and_the_base_a_real_team(self):
        self.assertEqual(self.new(label='Agent').status_code, 400)  # a built-in name
        self.assertEqual(self.new(label='Agent team lead').status_code, 400)
        self.assertEqual(self.new(label='x').status_code, 400)
        self.assertEqual(self.new(base='owner').status_code, 400)
        self.assertEqual(self.new(base='client').status_code, 400)
        self.new()
        self.assertEqual(self.new(label='senior AGENT').status_code, 400)

    def test_a_person_with_the_custom_role_gets_its_switches_not_the_base_roles(self):
        key = self.new().json()['key']
        self.assertEqual(self.client.put(f'/api/admin/roles/{key}', {'changes': {'data.ssn': True}}, format='json').status_code, 200)
        r = self.client.patch(f'/api/staff/{self.anita.pk}', {'role': key}, format='json')
        self.assertEqual((r.status_code, r.json()['role'], r.json()['role_label']), (200, key, 'Senior agent'))
        anita = Profile.objects.get(pk=self.anita.pk)
        self.assertEqual((anita.role, anita.custom_role.label), (Role.CALLER, 'Senior agent'))  # still in the Agent team
        self.assertTrue(roleperms.has(anita, 'data.ssn'))
        self.assertFalse(roleperms.has(Profile(role=Role.CALLER), 'data.ssn'))  # plain agents unchanged
        # what they see about themselves
        c = APIClient()
        sign_in(c, anita)
        self.assertEqual(c.get('/api/me').json()['role_label'], 'Senior agent')
        # back to a built-in role
        self.client.patch(f'/api/staff/{self.anita.pk}', {'role': 'caller'}, format='json')
        self.assertIsNone(Profile.objects.get(pk=self.anita.pk).custom_role)

    def test_adding_staff_straight_into_a_custom_role(self):
        key = self.new(base='support').json()['key']
        r = self.client.post('/api/staff', {'email': 'new@test.local', 'full_name': 'New Person', 'role': key}, format='json')
        self.assertEqual(r.status_code, 201)
        p = Profile.objects.get(email='new@test.local')
        self.assertEqual((p.role, p.custom_role.key), (Role.SUPPORT, key))
        self.assertIn(key, [x['key'] for x in self.client.get('/api/staff').json()['roles']])
        self.assertEqual(self.client.post('/api/staff', {'email': 'x@test.local', 'full_name': 'X Y', 'role': 'custom999'}, format='json').status_code, 400)
        self.assertEqual(self.client.post('/api/staff', {'email': 'y@test.local', 'full_name': 'X Y', 'role': 'client'}, format='json').status_code, 400)

    def test_custom_roles_cannot_also_be_team_leads(self):
        key = self.new().json()['key']
        self.client.patch(f'/api/staff/{self.anita.pk}', {'role': key}, format='json')
        self.assertEqual(self.client.post(f'/api/staff/{self.anita.pk}/team-lead', {'on': True}, format='json').status_code, 400)

    def test_rename_reset_and_lockout_guard(self):
        key = self.new().json()['key']
        r = self.client.patch(f'/api/admin/roles/{key}', {'label': 'Lead agent', 'description': 'Assigns leads'}, format='json')
        self.assertEqual((r.status_code, r.json()['label']), (200, 'Lead agent'))
        self.assertEqual(self.client.patch('/api/admin/roles/caller', {'label': 'Callers'}, format='json').status_code, 400)  # built-in names stay
        self.client.put(f'/api/admin/roles/{key}', {'changes': {'data.ssn': True}}, format='json')
        r = self.client.post(f'/api/admin/roles/{key}/reset')
        self.assertEqual((r.status_code, r.json()['changed']), (200, []))
        audit_key = self.new(label='Auditor', base='compliance').json()['key']
        off = {f'mod.{m}': False for m in permcatalog.MODULES}
        self.assertEqual(self.client.put(f'/api/admin/roles/{audit_key}', {'changes': off}, format='json').status_code, 400)

    def test_deleting_moves_the_people_first(self):
        key = self.new().json()['key']
        other = self.new(label='Night agent').json()['key']
        self.client.patch(f'/api/staff/{self.anita.pk}', {'role': key}, format='json')
        self.assertEqual(self.client.delete(f'/api/admin/roles/{key}', {}, format='json').status_code, 400)  # where do they go?
        self.assertEqual(self.client.delete(f'/api/admin/roles/{key}', {'move_to': key}, format='json').status_code, 400)
        self.assertEqual(self.client.delete(f'/api/admin/roles/{key}', {'move_to': other}, format='json').status_code, 200)
        self.assertEqual(Profile.objects.get(pk=self.anita.pk).custom_role.key, other)
        self.assertFalse(CustomRole.objects.filter(label='Senior agent').exists())
        self.assertEqual(self.client.delete(f'/api/admin/roles/{other}', {'move_to': 'support'}, format='json').status_code, 200)
        anita = Profile.objects.get(pk=self.anita.pk)
        self.assertEqual((anita.role, anita.custom_role), (Role.SUPPORT, None))
        self.assertTrue(AuditEntry.objects.filter(action='role.delete').exists())
        self.assertEqual(self.client.delete('/api/admin/roles/caller', {}, format='json').status_code, 400)

    def test_only_the_owner(self):
        key = self.new().json()['key']
        c = APIClient()
        sign_in(c, self.anita)
        self.assertEqual(c.post('/api/admin/roles', {'label': 'Mine', 'base': 'caller'}, format='json').status_code, 403)
        self.assertEqual(c.delete(f'/api/admin/roles/{key}', {'move_to': 'caller'}, format='json').status_code, 403)
        self.assertEqual(c.patch(f'/api/admin/roles/{key}', {'label': 'Hacked'}, format='json').status_code, 403)
