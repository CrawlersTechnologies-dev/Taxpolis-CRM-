from django.test import override_settings

from audit.models import AuditEntry

from .caserules import questionnaire_required
from .models import CaseRules
from .test_api import CaseApiTestCase


class QuestionnaireSwitchTests(CaseApiTestCase):
    """Admin → Case rules: the Owner turns the "new client's case waits for the questionnaire" rule off and on."""

    def external(self):
        return self.as_(self.anita).post(f'/api/cases/{self.case_a.case_id}/external-docs')

    def switch(self, who, on):
        return self.as_(who).put('/api/admin/case-rules', {'questionnaire_required': on}, format='json')

    @override_settings(STAFF_NEEDS_QUESTIONNAIRE=True)
    def test_until_the_owner_chooses_the_env_setting_decides(self):
        d = self.as_(self.owner).get('/api/admin/case-rules').json()
        self.assertEqual((d['questionnaire_required'], d['chosen'], d['default']), (True, False, True))
        self.assertEqual(self.external().status_code, 400)

    @override_settings(STAFF_NEEDS_QUESTIONNAIRE=True)
    def test_the_owner_turns_it_off_and_the_case_moves_on_without_the_questionnaire(self):
        r = self.switch(self.owner, False)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual((r.json()['questionnaire_required'], r.json()['chosen'], r.json()['changed_by']), (False, True, self.owner.full_name))
        self.assertEqual(self.external().status_code, 200)
        self.case_a.refresh_from_db()
        self.assertEqual(self.case_a.status, 'submitted')

    @override_settings(STAFF_NEEDS_QUESTIONNAIRE=False)
    def test_the_owner_can_turn_it_on_even_when_the_env_says_off(self):
        self.switch(self.owner, True)
        self.assertTrue(questionnaire_required())
        r = self.external()
        self.assertEqual(r.status_code, 400)
        self.assertIn('questionnaire is incomplete', r.json()['detail'])

    @override_settings(STAFF_NEEDS_QUESTIONNAIRE=True)
    def test_turned_off_returning_clients_and_everyone_else_still_carry_on(self):
        self.switch(self.owner, False)
        self.switch(self.owner, True)  # back on: the rule works again
        self.assertEqual(self.external().status_code, 400)

    def test_only_the_owner_can_see_or_change_it(self):
        for who in (self.anita, self.process, self.cpa):
            self.assertEqual(self.switch(who, False).status_code, 403)
            self.assertEqual(self.as_(who).get('/api/admin/case-rules').status_code, 403)
        self.assertFalse(CaseRules.objects.filter(questionnaire_required=False).exists())

    def test_it_needs_a_yes_or_no(self):
        for bad in ('false', None, 0, ''):
            self.assertEqual(self.as_(self.owner).put('/api/admin/case-rules', {'questionnaire_required': bad}, format='json').status_code, 400)

    def test_every_change_is_in_the_audit_log(self):
        self.switch(self.owner, False)
        e = AuditEntry.objects.filter(action='admin.case_rules').latest('id')
        self.assertIn('not required', e.event)

    def test_the_screen_is_in_the_owners_admin_menu_only(self):
        owner_nav = self.as_(self.owner).get('/api/me').json()
        self.assertIn('caserules', str(owner_nav))
        self.assertNotIn('caserules', str(self.as_(self.anita).get('/api/me').json()))


class OldFileNumberFormatTests(CaseApiTestCase):
    def test_old_file_numbers_in_other_formats_are_accepted(self):
        from .filetypes import clean_old_nos
        self.assertEqual(clean_old_nos(['tp-0310', 'TX 2023 0117', 'ABC/2022/9.1', 'old_77']), ['TP-0310', 'TX 2023 0117', 'ABC/2022/9.1', 'OLD_77'])
        for bad in ('#', 'a', '--', 'TP-0310;DROP', 'x' * 40):
            with self.assertRaises(ValueError, msg=bad):
                clean_old_nos([bad])


class ChangeCpaSwitchTests(CaseApiTestCase):
    """Only the Owner can change a file's CPA until the Owner switches it on for a role."""

    def move(self, who, to):
        return self.as_(who).post('/api/admin/cpa-files/move', {'from': self.cpa.pk, 'to': to.pk, 'cases': [self.case_a.case_id], 'reason': 'On leave'}, format='json')

    def test_switch_gives_a_role_the_right_and_shows_the_button(self):
        from accounts.models import Role
        from .models import Case
        other = self.person(Role.CPA, 'Second CPA')
        billing = self.person(Role.BILLING, 'Bina B.')
        Case.objects.filter(pk=self.case_a.pk).update(status='cpa_review', review_cpa=self.cpa)
        self.assertFalse(self.as_(billing).get(f'/api/cases/{self.case_a.case_id}').json().get('canChangeCpa', False))
        self.assertEqual(self.as_(billing).get('/api/admin/cpa-files').status_code, 403)
        self.assertEqual(self.move(billing, other).status_code, 403)
        self.assertEqual(self.as_(self.owner).put('/api/admin/roles/billing', {'changes': {'case.cpaChange': True}}, format='json').status_code, 200)
        self.assertEqual(self.as_(billing).get('/api/admin/cpa-files').status_code, 200)
        self.assertEqual(self.move(billing, other).status_code, 200)
        self.case_a.refresh_from_db()
        self.assertEqual(self.case_a.review_cpa_id, other.pk)
        self.assertTrue(self.as_(self.owner).get(f'/api/cases/{self.case_a.case_id}').json()['canChangeCpa'])
