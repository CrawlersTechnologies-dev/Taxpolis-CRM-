from accounts.models import Profile, Role
from audit.models import AuditEntry
from leads.models import Lead
from leads.test_api import LeadApiTestCase
from work.models import Notification


class ManageStaffTests(LeadApiTestCase):
    """The Owner edits a person's name or role, switches their access off and back on."""

    @property
    def GIVE(self):  # Anita holds leads, so moving or switching her off needs a hand-over (Dev takes it)
        return {'mode': 'one', 'to': self.dev.pk}

    def api(self, method, who, path, body=None):
        return getattr(self.as_(who), method)(f'/api/staff/{path}', body or {}, format='json')

    def test_edit_name_and_role_is_audited_and_the_person_is_told(self):
        r = self.api('patch', self.owner, self.anita.pk, {'full_name': 'Anita Kumar', 'role': 'support', 'handover': self.GIVE})
        self.assertEqual(r.status_code, 200, r.content)
        self.anita.refresh_from_db()
        self.assertEqual((self.anita.full_name, self.anita.role), ('Anita Kumar', 'support'))
        self.assertEqual(set(r.json()['holding']), {'leads', 'cases', 'tasks'})
        entry = AuditEntry.objects.get(action='staff.edit')
        self.assertIn('role', entry.event)
        self.assertTrue(Notification.objects.filter(recipient=self.anita, text__contains='Your role is now').exists())

    def test_changing_to_a_role_without_team_leads_removes_the_team_lead_flag(self):
        Profile.objects.filter(pk=self.anita.pk).update(team_lead=True)
        self.api('patch', self.owner, self.anita.pk, {'role': 'cpa', 'handover': self.GIVE})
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
        r = self.api('post', self.owner, f'{self.anita.pk}/deactivate', {'reason': 'Left the company', 'handover': self.GIVE})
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
        self.api('post', self.owner, f'{self.anita.pk}/deactivate', {'handover': self.GIVE})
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


class HandoverTests(LeadApiTestCase):
    """Nobody leaves their team or is switched off while still holding open leads, cases or tasks: the Owner chooses where they go."""

    def setUp(self):
        super().setUp()
        from cases.models import Case
        from work.models import Task
        self.Case, self.Task = Case, Task
        Lead.objects.filter(pk=self.lead_a.pk).update(owner=self.anita, status='callback')
        filed = Lead.objects.create(name='Case Client', phone='+1 (703) 555-0999', email='cc@x.com', source=self.mt, status='client')
        self.case = Case.objects.create(case_id='TX-9800', lead=filed, agent=self.anita, ref_code='ho1', status='docs_pending')
        Task.objects.create(title='Call back', assignee=self.anita)
        self.url = f'/api/staff/{self.anita.pk}'

    def holds(self, p):
        return {'leads': Lead.objects.filter(owner=p).count(), 'cases': self.Case.objects.filter(agent=p).count(), 'tasks': self.Task.objects.filter(assignee=p, done=False).count()}

    def test_the_screen_asks_what_they_hold_and_who_can_take_it(self):
        d = self.as_(self.owner).get(self.url + '/holding').json()
        self.assertEqual(d['holding'], {'leads': 1, 'cases': 1, 'tasks': 1})
        self.assertEqual([t['name'] for t in d['targets']], ['Dev S.'])  # same team only, never themselves

    def test_switching_off_or_changing_team_is_refused_until_a_choice_is_made(self):
        for call in (lambda b: self.as_(self.owner).post(self.url + '/deactivate', b, format='json'),
                     lambda b: self.as_(self.owner).patch(self.url, dict(b, role='process'), format='json')):
            for bad in ({}, {'handover': {}}, {'handover': {'mode': 'one'}}, {'handover': {'mode': 'one', 'to': self.support.pk}}, {'handover': {'mode': 'nobody'}}):
                r = call(bad)
                self.assertEqual(r.status_code, 400, bad)
                self.assertEqual(r.json()['code'], 'handover_required')
                self.assertEqual(r.json()['holding'], {'leads': 1, 'cases': 1, 'tasks': 1})
        self.anita.refresh_from_db()
        self.assertEqual((self.anita.status, self.anita.role), ('active', 'caller'))
        self.assertEqual(self.holds(self.anita), {'leads': 1, 'cases': 1, 'tasks': 1})  # nothing moved

    def test_one_person_takes_everything_and_the_change_goes_through(self):
        r = self.as_(self.owner).post(self.url + '/deactivate', {'handover': {'mode': 'one', 'to': self.dev.pk}}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['handed_over_to'], 'Dev S.')
        self.assertEqual(self.holds(self.anita), {'leads': 0, 'cases': 0, 'tasks': 0})
        self.assertEqual(self.holds(self.dev), {'leads': 2, 'cases': 1, 'tasks': 1})  # Dev already had Varun's lead
        self.assertTrue(Notification.objects.filter(recipient=self.dev, text__contains='handed to you').exists())
        self.assertTrue(self.case.history.filter(text__contains='Handed over from Anita K. to Dev S.').exists())
        self.assertTrue(AuditEntry.objects.filter(action='staff.handover').exists())

    def test_the_unassigned_pool_leaves_leads_for_the_owner_and_tasks_for_the_team(self):
        r = self.as_(self.owner).patch(self.url, {'role': 'process', 'handover': {'mode': 'pool'}}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['handed_over_to'], 'the unassigned pool')
        self.assertIsNone(Lead.objects.get(pk=self.lead_a.pk).owner)
        self.assertIsNone(self.Case.objects.get(pk=self.case.pk).agent)
        t = self.Task.objects.get(title='Call back')
        self.assertEqual((t.assignee, t.role), (None, 'caller'))
        self.anita.refresh_from_db()
        self.assertEqual(self.anita.role, 'process')

    def test_split_shares_the_work_evenly(self):
        third = self.person(Role.CALLER, 'Third T.')
        for i in range(3):
            Lead.objects.create(name=f'Extra {i}', phone=f'+1 (703) 555-02{i}0', email=f'e{i}@x.com', source=self.mt, owner=self.anita, status='callback')
        r = self.as_(self.owner).post(self.url + '/deactivate', {'handover': {'mode': 'split'}}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        mine = [Lead.objects.filter(owner=p).count() for p in (self.dev, third)]
        self.assertLessEqual(abs(mine[0] - mine[1]), 1)
        self.assertEqual(sum(mine), 5)  # Dev's own one, plus Anita's four

    def test_nobody_to_share_with_is_said_plainly_and_the_pool_still_works(self):
        Profile.objects.filter(pk=self.dev.pk).update(status='deactivated')
        r = self.as_(self.owner).post(self.url + '/deactivate', {'handover': {'mode': 'split'}}, format='json')
        self.assertEqual((r.status_code, r.json()['targets']), (400, []))
        self.assertEqual(self.as_(self.owner).post(self.url + '/deactivate', {'handover': {'mode': 'pool'}}, format='json').status_code, 200)

    def test_nothing_held_means_no_hand_over_is_needed(self):
        self.assertEqual(self.as_(self.owner).post(f'/api/staff/{self.support.pk}/deactivate', {}, format='json').status_code, 200)

    def test_a_rename_or_a_custom_role_on_the_same_team_needs_no_hand_over(self):
        self.assertEqual(self.as_(self.owner).patch(self.url, {'full_name': 'Anita Kumari'}, format='json').status_code, 200)
        self.assertEqual(self.holds(self.anita), {'leads': 1, 'cases': 1, 'tasks': 1})
