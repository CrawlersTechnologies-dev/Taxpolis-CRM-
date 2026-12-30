from io import StringIO

from django.core.management import call_command

from accounts.models import Profile
from leads.test_api import LeadApiTestCase

from .models import AuthEvent


class StaffApiTests(LeadApiTestCase):
    new = {'email': ' Neha.D@Example.com ', 'full_name': 'Neha D.', 'role': 'support'}

    def test_owner_adds_staff_as_invited(self):
        r = self.as_(self.owner).post('/api/staff', self.new, format='json')
        self.assertEqual(r.status_code, 201)
        body = r.json()
        self.assertEqual((body['email'], body['status'], body['role_label'], body['invited_by']),
                         ('neha.d@example.com', 'invited', 'Support team', 'Upaad'))
        p = Profile.objects.get(email='neha.d@example.com')
        self.assertIsNone(p.google_sub)
        event = AuthEvent.objects.get(kind='staff_added')
        self.assertEqual((event.email, event.detail), ('neha.d@example.com', 'Support team · added by Upaad'))

    def test_only_the_owner_can_add_or_list(self):
        for who in [self.anita, self.support, self.compliance]:
            self.assertEqual(self.as_(who).post('/api/staff', self.new, format='json').status_code, 403, who.role)
            self.assertEqual(self.as_(who).get('/api/staff').status_code, 403, who.role)
        self.assertFalse(Profile.objects.filter(email='neha.d@example.com').exists())

    def test_same_email_in_any_spelling_is_refused(self):
        self.as_(self.owner).post('/api/staff', self.new, format='json')
        r = self.as_(self.owner).post('/api/staff', dict(self.new, email='NEHA.d@example.COM'), format='json')
        self.assertEqual(r.status_code, 400)
        self.assertIn('already on the team list', r.json()['email'][0])

    def test_client_and_unknown_roles_cannot_be_given_here(self):
        for role in ['client', 'boss']:
            self.assertEqual(self.as_(self.owner).post('/api/staff', dict(self.new, role=role), format='json').status_code,
                             400, role)

    def test_the_owner_can_add_and_switch_off_a_backup_owner_but_not_themselves(self):
        r = self.as_(self.owner).post('/api/staff', dict(self.new, role='owner'), format='json')
        self.assertEqual(r.status_code, 201, r.content)
        second = Profile.objects.get(email='neha.d@example.com')
        self.assertEqual(second.role, 'owner')
        self.assertEqual(self.as_(self.owner).post(f'/api/staff/{self.owner.pk}/deactivate', {}, format='json').status_code, 404)  # not themselves
        self.assertEqual(self.as_(self.owner).post(f'/api/staff/{second.pk}/deactivate', {}, format='json').status_code, 200)  # another Owner can be switched off
        self.assertEqual(self.as_(self.owner).post(f'/api/staff/{second.pk}/reactivate', {}, format='json').status_code, 200)
        self.assertEqual(self.as_(self.owner).patch(f'/api/staff/{second.pk}', {'role': 'owner'}, format='json').status_code, 404)  # roles of Owners aren't edited

    def test_list_shows_status_and_roles_on_offer(self):
        self.as_(self.owner).post('/api/staff', self.new, format='json')
        r = self.as_(self.owner).get('/api/staff').json()
        neha = next(s for s in r['staff'] if s['email'] == 'neha.d@example.com')
        self.assertEqual((neha['status'], neha['google_linked']), ('invited', False))
        self.assertNotIn('owner', [x['key'] for x in r['roles']])

    def test_list_says_how_each_person_signs_in(self):
        self.as_(self.owner).post('/api/staff', self.new, format='json')
        Profile.objects.filter(pk=self.dev.pk).update(google_sub='g-dev')
        by_email = {s['email']: s['sign_in'] for s in self.as_(self.owner).get('/api/staff').json()['staff']}
        self.assertEqual((by_email['neha.d@example.com'], by_email[self.dev.email], by_email[self.anita.email]),
                         (None, 'google', None))

    def test_invited_agents_can_be_given_leads(self):
        self.as_(self.owner).post('/api/staff', dict(self.new, role='caller', email='new.agent@example.com'), format='json')
        names = [a['name'] for a in self.as_(self.owner).get('/api/leads/meta').json()['agents']]
        self.assertIn('Neha D.', names)

    def test_deactivated_staff_are_refused_everywhere(self):
        self.anita.status = Profile.Status.DEACTIVATED
        self.anita.save()
        self.assertEqual(self.as_(self.anita).get('/api/leads').status_code, 403)
        names = [a['name'] for a in self.as_(self.owner).get('/api/leads/meta').json()['agents']]
        self.assertNotIn('Anita K.', names)


class AddStaffCommandTests(LeadApiTestCase):
    def test_command_adds_an_owner_once(self):
        out = StringIO()
        call_command('add_staff', 'Boss@Example.com', 'owner', 'The Boss', stdout=out)
        p = Profile.objects.get(email='boss@example.com')
        self.assertEqual((p.role, p.status), ('owner', 'invited'))
        call_command('add_staff', 'boss@example.com', 'caller', 'Again', stdout=out)
        self.assertEqual(Profile.objects.get(email='boss@example.com').role, 'owner')
        self.assertIn('already on the list', out.getvalue())
