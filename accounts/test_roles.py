from rest_framework.test import APIClient

from audit.models import AuditEntry
from leads.models import Lead, LeadSource
from leads.permissions import can, channels_of, scope, visible_leads
from securedata.permissions import can_use_full_details

from . import permcatalog
from .models import Profile, Role, RolePermissions
from .navigation import HOME_SCREEN, ROLE_NAV, nav_for, sidebar_for
from .tests import SignedInTestCase, sign_in

EDITABLE = permcatalog.EDITABLE_ROLES


def make_lead(lead_id, name):
    source = LeadSource.objects.first() or LeadSource.objects.create(name='Meta Ads', prefix='MT')
    return Lead.objects.create(lead_id=lead_id, name=name, phone='+1 (703) 555-0101', email=f'{lead_id.lower()}@x.test', source=source)


def person(role):
    return Profile.objects.create(email=f'{role}@test.local', full_name=f'Test {role}', role=role)


class NothingChangesByDefaultTests(SignedInTestCase):
    """With no changes saved, the server behaves exactly as it did before the screen was real."""

    def test_sidebar_is_the_shipped_one_for_every_role(self):
        for role in Role:
            expected = [(t, list(s)) for t, s in ROLE_NAV[role]]
            self.assertEqual([(t, list(s)) for t, s in nav_for(Profile(role=role))], expected, role)

    def test_lead_rules_match_the_shipped_table(self):
        from leads.permissions import LEAD_RULES, MESSAGE_CHANNELS, rules_of
        for role in Role:
            sc, actions = LEAD_RULES.get(role, ('none', set()))
            self.assertEqual(rules_of(Profile(role=role)), (sc, actions), role)
            if role in EDITABLE:
                self.assertEqual(channels_of(Profile(role=role)), MESSAGE_CHANNELS.get(role, []), role)

    def test_full_details_default_is_owner_process_cpa(self):
        allowed = {r for r in Role if can_use_full_details(Profile(role=r))}
        self.assertEqual(allowed, {Role.OWNER, Role.PROCESS, Role.CPA})

    def test_every_role_still_has_a_home(self):
        from .navigation import home_screen
        for role in Role:
            self.assertEqual(home_screen(Profile(role=role)), HOME_SCREEN[role])


class ChangesTakeEffectTests(SignedInTestCase):
    def owner_changes(self, role, **changes):
        owner = Profile.objects.get_or_create(email='owner@test.local', defaults={'full_name': 'Owner', 'role': Role.OWNER})[0]
        owner_client = APIClient()
        sign_in(owner_client, owner)
        return owner_client.put(f'/api/admin/roles/{role}', {'changes': changes}, format='json')

    def test_turning_on_full_details_for_support_takes_effect_at_once(self):
        support = person(Role.SUPPORT)
        self.assertFalse(can_use_full_details(support))
        self.assertEqual(self.owner_changes('support', **{'data.ssn': True}).status_code, 200)
        self.assertTrue(can_use_full_details(Profile.objects.get(pk=support.pk)))

    def test_turning_off_full_details_for_cpa(self):
        self.owner_changes('cpa', **{'data.ssn': False})
        self.assertFalse(can_use_full_details(person(Role.CPA)))

    def test_lead_switches_change_what_the_role_can_do(self):
        agent = person(Role.CALLER)
        self.assertTrue(can(agent, 'call'))
        self.owner_changes('caller', **{'lead.call': False, 'lead.assign': True})
        agent = Profile.objects.get(pk=agent.pk)
        self.assertFalse(can(agent, 'call'))
        self.assertTrue(can(agent, 'assign'))

    def test_lead_scope_changes_which_leads_are_visible(self):
        make_lead('L-9001', 'A Client')
        billing = person(Role.BILLING)
        self.assertEqual(scope(billing), 'all')
        self.owner_changes('billing', **{'lead.scope': 'none'})
        billing = Profile.objects.get(pk=billing.pk)
        self.assertEqual(visible_leads(billing, Lead.objects.all()).count(), 0)

    def test_message_channels_follow_the_switches(self):
        self.owner_changes('process', **{'comm.sms': True})
        self.assertEqual(channels_of(person(Role.PROCESS)), ['email', 'SMS'])

    def test_module_off_removes_screens_and_the_server_refuses_them(self):
        self.owner_changes('caller', **{'mod.dialer': False})
        agent = person(Role.CALLER)
        sign_in(self.client, agent)
        keys = {i['key'] for sec in self.client.get('/api/me').json()['sidebar'] for i in sec['items']}
        self.assertNotIn('dialer', keys)
        self.assertIn('leads', keys)
        self.assertEqual(self.client.get('/api/screens/dialer').status_code, 403)

    def test_module_on_adds_screens(self):
        self.owner_changes('process', **{'mod.billing': True})
        process = person(Role.PROCESS)
        sign_in(self.client, process)
        self.assertEqual(self.client.get('/api/screens/billing').status_code, 200)
        keys = {i['key'] for s in sidebar_for(process) for i in s['items']}
        self.assertTrue({'billing', 'billdial', 'refpay'} <= keys)

    def test_home_moves_when_the_usual_home_is_switched_off(self):
        self.owner_changes('process', **{'mod.process': False})
        sign_in(self.client, person(Role.PROCESS))
        home = self.client.get('/api/me').json()['home']
        self.assertNotEqual(home, 'review')
        self.assertEqual(self.client.get(f'/api/screens/{home}').status_code, 200)

    def test_changes_are_stored_as_differences_only(self):
        self.owner_changes('support', **{'data.ssn': True})
        self.assertEqual(RolePermissions.objects.get(role='support').changes, {'data.ssn': True})
        self.owner_changes('support', **{'data.ssn': False})  # back to shipped
        self.assertEqual(RolePermissions.objects.get(role='support').changes, {})

    def test_bad_stored_values_are_ignored(self):
        RolePermissions.objects.create(role='support', changes={'lead.scope': 'everything', 'nope': True, 'data.ssn': 'yes'})
        support = person(Role.SUPPORT)
        self.assertEqual(scope(support), 'all')
        self.assertFalse(can_use_full_details(support))

    def test_other_roles_are_not_affected(self):
        self.owner_changes('support', **{'data.ssn': True})
        self.assertFalse(can_use_full_details(person(Role.BILLING)))


class RolesApiTests(SignedInTestCase):
    def setUp(self):
        super().setUp()
        self.owner = self.sign_in_as(Role.OWNER)

    def test_only_the_owner_can_see_or_change_roles(self):
        for role in (Role.CALLER, Role.COMPLIANCE, Role.HR, Role.CPA):
            client = APIClient()
            sign_in(client, person(role))
            self.assertEqual(client.get('/api/admin/roles').status_code, 403, role)
            self.assertEqual(client.put('/api/admin/roles/support', {'changes': {'data.ssn': True}}, format='json').status_code, 403, role)
            self.assertEqual(client.post('/api/admin/roles/support/reset').status_code, 403, role)
        self.assertFalse(RolePermissions.objects.exists())

    def test_staff_without_two_factor_are_refused(self):
        client = APIClient()
        sign_in(client, Profile.objects.get(pk=self.owner.pk), aal='aal1')
        self.assertEqual(client.get('/api/admin/roles').status_code, 403)

    def test_list_has_the_catalogue_and_every_role(self):
        data = self.client.get('/api/admin/roles').json()
        self.assertEqual([r['key'] for r in data['roles'] if not r['key'].endswith('_lead')], ['owner'] + [r.value for r in EDITABLE])  # the team lead roles sit under their teams
        owner = data['roles'][0]
        self.assertTrue(owner['locked'])
        self.assertEqual({i['key'] for g in data['catalog'] for i in g['items']}, set(owner['values']))
        support = next(r for r in data['roles'] if r['key'] == 'support')
        self.assertEqual(support['changed'], [])
        self.assertFalse(support['values']['data.ssn'])

    def test_the_owner_cannot_be_changed(self):
        r = self.client.put('/api/admin/roles/owner', {'changes': {'data.ssn': False}}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.client.post('/api/admin/roles/owner/reset').status_code, 400)

    def test_clients_and_unknown_roles_cannot_be_edited(self):
        for role in ('client', 'nobody'):
            r = self.client.put(f'/api/admin/roles/{role}', {'changes': {'data.ssn': True}}, format='json')
            self.assertEqual(r.status_code, 400, role)

    def test_bad_input_is_refused_and_nothing_is_saved(self):
        for changes in ({'lead.scope': 'everything'}, {'data.ssn': 'yes'}, {'mod.fake': True}, {'lead.call': 1}, {}):
            r = self.client.put('/api/admin/roles/support', {'changes': changes}, format='json')
            self.assertEqual(r.status_code, 400, changes)
        self.assertFalse(RolePermissions.objects.exclude(changes={}).exists())

    def test_cannot_leave_a_role_with_nothing_to_open(self):
        off = {f'mod.{m}': False for m in permcatalog.MODULES}
        r = self.client.put('/api/admin/roles/compliance', {'changes': off}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertFalse(RolePermissions.objects.exclude(changes={}).exists())

    def test_every_change_is_in_the_audit_log(self):
        self.client.put('/api/admin/roles/support', {'changes': {'data.ssn': True, 'lead.scope': 'own'}}, format='json')
        rows = list(AuditEntry.objects.filter(action='role.permission').values_list('record', flat=True))
        self.assertEqual(len(rows), 2)
        self.assertIn('Support team · See full SSN and bank details: off → on', rows)
        self.assertIn('Support team · Which leads: all → own', rows)
        # setting what it already is writes nothing
        self.client.put('/api/admin/roles/support', {'changes': {'data.ssn': True}}, format='json')
        self.assertEqual(AuditEntry.objects.filter(action='role.permission').count(), 2)

    def test_reset_goes_back_to_shipped_and_is_logged(self):
        self.client.put('/api/admin/roles/support', {'changes': {'data.ssn': True}}, format='json')
        r = self.client.post('/api/admin/roles/support/reset')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['changed'], [])
        self.assertFalse(RolePermissions.objects.filter(role='support').exists())
        self.assertTrue(AuditEntry.objects.filter(action='role.reset', record='Support team').exists())

    def test_members_are_counted(self):
        person(Role.CALLER)
        data = self.client.get('/api/admin/roles').json()
        self.assertEqual(next(r for r in data['roles'] if r['key'] == 'caller')['member_count'], 1)


class SsnSwitchEndToEndTests(SignedInTestCase):
    """The Roles screen's switch really decides who can reveal a protected value over the API."""

    def test_support_can_reveal_only_after_the_owner_allows_it(self):
        from securedata import services
        lead = make_lead('L-9100', 'Rita Rao')
        owner = person(Role.OWNER)
        services.save(lead, owner, None, {'ssn': '123-45-6789'})
        support = person(Role.SUPPORT)
        client = APIClient()
        sign_in(client, support)
        body = {'field': 'ssn', 'reason': 'checking a return'}
        self.assertEqual(client.post('/api/leads/L-9100/protected/reveal', body, format='json').status_code, 403)
        owner_client = APIClient()
        sign_in(owner_client, owner)
        owner_client.put('/api/admin/roles/support', {'changes': {'data.ssn': True}}, format='json')
        self.assertEqual(client.post('/api/leads/L-9100/protected/reveal', body, format='json').status_code, 200)
        owner_client.put('/api/admin/roles/support', {'changes': {'data.ssn': False}}, format='json')
        self.assertEqual(client.post('/api/leads/L-9100/protected/reveal', body, format='json').status_code, 403)
