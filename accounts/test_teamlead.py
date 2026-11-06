from audit.models import AuditEntry
from leads.models import Lead, LeadSource
from leads.permissions import can, scope
from work.models import Notification

from . import permcatalog
from .models import Profile, Role, RolePermissions
from .roleperms import effective, has
from .tests import SignedInTestCase, sign_in


def mk(role, name, email=None, **kw):
    return Profile.objects.create(email=email or f'{name.lower().replace(" ", ".")}@tl.test', full_name=name, role=role, status='active', **kw)


class TeamLeadTests(SignedInTestCase):
    def setUp(self):
        super().setUp()
        self.owner = mk(Role.OWNER, 'Boss')
        self.anita = mk(Role.CALLER, 'Anita K.')
        self.rahul = mk(Role.CALLER, 'Rahul M.')
        self.kiran = mk(Role.BILLING, 'Kiran B.')
        self.nandini = mk(Role.PROCESS, 'Nandini P.')
        self.source = LeadSource.objects.first() or LeadSource.objects.create(name='Meta Ads', prefix='MT')

    def api(self, who):
        from rest_framework.test import APIClient
        c = APIClient()
        sign_in(c, who)
        return c

    def lead(self, owner=None, name='Test Lead', phone='2145550100'):
        return Lead.objects.create(name=name, phone=phone, source=self.source, owner=owner)

    def make_lead(self, person, on=True):
        return self.api(self.owner).post(f'/api/staff/{person.pk}/team-lead', {'on': on}, format='json')

    def test_a_normal_agent_sees_only_their_own_leads_and_cannot_assign(self):
        mine, theirs = self.lead(self.anita, 'Mine', '2145550101'), self.lead(self.rahul, 'Theirs', '2145550102')
        self.assertEqual(scope(self.anita), 'own')
        self.assertFalse(can(self.anita, 'assign'))
        self.assertTrue(can(self.anita, 'view', mine))
        self.assertFalse(can(self.anita, 'view', theirs))

    def test_the_owner_makes_a_team_lead_and_they_get_the_extras(self):
        r = self.make_lead(self.anita)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual((r.json()['team_lead'], r.json()['role_label']), (True, 'Agent team lead'))
        self.anita.refresh_from_db()
        theirs = self.lead(self.rahul, 'Theirs', '2145550102')
        self.assertEqual(scope(self.anita), 'all')
        self.assertTrue(can(self.anita, 'assign'))
        self.assertTrue(can(self.anita, 'view', theirs))
        self.assertTrue(has(self.anita, 'lead.refAdd') and has(self.anita, 'chat.groups') and has(self.anita, 'mod.analytics'))
        self.assertEqual(effective(self.rahul)['lead.scope'], 'own')  # the rest of the team is unchanged
        self.assertTrue(Notification.objects.filter(recipient=self.anita, text__contains='Agent team lead').exists())
        self.assertTrue(AuditEntry.objects.filter(action='staff.team_lead', event='Made a team lead').exists())

    def test_removing_it_takes_the_extras_away_again(self):
        self.make_lead(self.anita)
        self.make_lead(self.anita, on=False)
        self.anita.refresh_from_db()
        self.assertEqual((scope(self.anita), can(self.anita, 'assign')), ('own', False))
        self.assertTrue(AuditEntry.objects.filter(action='staff.team_lead', event='Removed a team lead').exists())

    def test_only_agent_support_and_billing_and_only_the_owner(self):
        self.assertEqual(self.make_lead(self.nandini).status_code, 400)  # Process has no team lead
        self.assertEqual(self.make_lead(self.owner).status_code, 404)
        self.assertEqual(self.api(self.owner).post(f'/api/staff/{self.anita.pk}/team-lead', {'on': 'yes'}, format='json').status_code, 400)
        self.assertEqual(self.api(self.owner).post('/api/staff/99999/team-lead', {'on': True}, format='json').status_code, 404)
        self.anita.status = 'deactivated'
        self.anita.save()
        self.assertEqual(self.make_lead(self.anita).status_code, 400)
        for who in (self.kiran, self.nandini):
            self.assertEqual(self.api(who).post(f'/api/staff/{self.rahul.pk}/team-lead', {'on': True}, format='json').status_code, 403)

    def test_an_agent_cannot_make_themselves_a_lead_by_any_route(self):
        self.assertEqual(self.api(self.anita).post(f'/api/staff/{self.anita.pk}/team-lead', {'on': True}, format='json').status_code, 403)
        self.anita.refresh_from_db()
        self.assertFalse(self.anita.team_lead)

    def test_the_roles_screen_lists_the_three_team_lead_roles_and_edits_them_separately(self):
        d = self.api(self.owner).get('/api/admin/roles').json()
        keys = [r['key'] for r in d['roles']]
        self.assertEqual(keys, ['owner', 'caller', 'caller_lead', 'support', 'support_lead', 'process', 'billing', 'billing_lead', 'cpa', 'compliance', 'hr'])
        lead = next(r for r in d['roles'] if r['key'] == 'caller_lead')
        self.assertEqual((lead['label'], lead['values']['lead.scope'], lead['values']['lead.assign']), ('Agent team lead', 'all', True))
        self.make_lead(self.anita)
        r = self.api(self.owner).put('/api/admin/roles/caller_lead', {'changes': {'lead.assign': False}}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.anita.refresh_from_db()
        self.assertFalse(can(self.anita, 'assign'))  # the lead lost it...
        self.assertEqual(effective(self.rahul)['lead.assign'], False)  # ...and the team did not change
        self.assertEqual(RolePermissions.objects.get(role='caller_lead').changes, {'lead.assign': False})
        self.assertFalse(RolePermissions.objects.filter(role='caller').exists())
        self.assertTrue(AuditEntry.objects.filter(action='role.permission', record__startswith='Agent team lead').exists())

    def test_a_change_to_the_team_still_reaches_its_lead_and_reset_works(self):
        self.make_lead(self.anita)
        self.api(self.owner).put('/api/admin/roles/caller', {'changes': {'lead.link': False}}, format='json')
        self.anita.refresh_from_db()
        self.assertFalse(has(self.anita, 'lead.link'))  # the team's change flows to the lead
        self.api(self.owner).put('/api/admin/roles/caller_lead', {'changes': {'lead.assign': False}}, format='json')
        r = self.api(self.owner).post('/api/admin/roles/caller_lead/reset', {}, format='json')
        self.assertEqual(r.status_code, 200)
        self.anita.refresh_from_db()
        self.assertTrue(can(self.anita, 'assign'))
        self.assertFalse(RolePermissions.objects.filter(role='caller_lead').exists())

    def test_unknown_or_bad_role_keys_are_refused(self):
        for key in ('process_lead', 'cpa_lead', 'owner_lead', 'nobody_lead', 'client'):
            self.assertEqual(self.api(self.owner).put(f'/api/admin/roles/{key}', {'changes': {'lead.assign': True}}, format='json').status_code, 400, key)
        self.assertEqual(self.api(self.owner).put('/api/admin/roles/caller_lead', {'changes': {'made.up': True}}, format='json').status_code, 400)
        self.assertEqual(self.api(self.anita).put('/api/admin/roles/caller_lead', {'changes': {'lead.assign': False}}, format='json').status_code, 403)

    def test_me_and_the_staff_list_say_team_lead(self):
        self.make_lead(self.anita)
        me = self.api(self.anita).get('/api/me').json()
        self.assertEqual((me['team_lead'], me['role_label']), (True, 'Agent team lead'))
        staff = {p['full_name']: p for p in self.api(self.owner).get('/api/staff').json()['staff']}
        self.assertEqual((staff['Anita K.']['team_lead'], staff['Anita K.']['can_lead'], staff['Rahul M.']['team_lead'], staff['Nandini P.']['can_lead']), (True, True, False, False))


class NewSwitchTests(SignedInTestCase):
    def test_new_switches_are_in_the_catalogue_with_the_prototypes_defaults(self):
        keys = permcatalog.KEYS
        for k in ('lead.refAdd', 'lead.altEdit', 'data.cdfxl', 'case.cpaBack'):
            self.assertIn(k, keys)
        want = {'lead.refAdd': {'caller', 'billing', 'support'}, 'lead.altEdit': {'caller'}, 'data.cdfxl': {'process', 'cpa'}, 'case.cpaBack': {'cpa'}}
        for key, roles in want.items():
            got = {r.value for r in permcatalog.EDITABLE_ROLES if permcatalog.defaults(r)[key]}
            self.assertEqual(got, roles, key)
        self.assertTrue(all(permcatalog.everything()[k] for k in want))  # the Owner has them all


class AssignmentNoticeTests(SignedInTestCase):
    def setUp(self):
        super().setUp()
        self.owner = mk(Role.OWNER, 'Boss')
        self.anita = mk(Role.CALLER, 'Anita K.')
        self.rahul = mk(Role.CALLER, 'Rahul M.')
        self.priya = mk(Role.CALLER, 'Priya S.', team_lead=True)
        self.source = LeadSource.objects.first() or LeadSource.objects.create(name='Meta Ads', prefix='MT')
        self.lead = Lead.objects.create(name='Imran Das', phone='2145550111', source=self.source, owner=self.anita)

    def assign(self, by, to):
        return self.api(by).post('/api/leads/assign', {'lead_ids': [self.lead.lead_id], 'agent': to.pk}, format='json')

    def api(self, who):
        from rest_framework.test import APIClient
        c = APIClient()
        sign_in(c, who)
        return c

    def test_a_team_lead_can_assign_and_the_note_says_who_and_the_old_agent_is_told(self):
        r = self.assign(self.priya, self.rahul)
        self.assertEqual(r.status_code, 200, r.content)
        event = self.lead.events.filter(kind='assigned').first()
        self.assertEqual(event.text, 'Assigned to Rahul M. by Priya S. (was Anita K.)')
        self.assertTrue(Notification.objects.filter(recipient=self.anita, text='Imran Das was moved to Rahul M. by Priya S.').exists())
        self.assertTrue(Notification.objects.filter(recipient=self.rahul, text__contains='New lead assigned').exists())

    def test_nobody_is_told_when_the_old_agent_did_it_themselves(self):
        self.api(self.owner)
        self.lead.owner = self.priya
        self.lead.save()
        self.assign(self.priya, self.rahul)
        self.assertFalse(Notification.objects.filter(recipient=self.priya, text__contains='was moved').exists())

    def test_an_ordinary_agent_cannot_assign(self):
        self.assertEqual(self.assign(self.anita, self.rahul).status_code, 403)
        self.lead.refresh_from_db()
        self.assertEqual(self.lead.owner, self.anita)
