from django.test import override_settings
from rest_framework.test import APITestCase

from accounts.models import Profile, Role
from audit.models import AuditEntry
from signin.tokens import issue_token


def login(profile):
    return {'HTTP_AUTHORIZATION': 'Bearer ' + issue_token(profile)[0]}


@override_settings(DEBUG=True, DEV_VIEW_AS=True)
class ViewAsTests(APITestCase):
    def setUp(self):
        mk = lambda e, r, n: Profile.objects.create(email=e, role=r, full_name=n, status='active')
        self.owner = mk('boss@example.com', Role.OWNER, 'Boss')
        self.demo = mk('anita.k@demo.taxpolis.test', Role.CALLER, 'Anita K.')
        self.real = mk('real@example.com', Role.CALLER, 'Real Person')

    def go(self, who, pid, **extra):
        return self.client.post('/api/dev/view-as', {'profile_id': pid}, format='json', REMOTE_ADDR='127.0.0.1', **login(who), **extra)

    def test_owner_opens_a_sample_person_and_it_is_audited(self):
        r = self.go(self.owner, self.demo.id)
        self.assertEqual(r.status_code, 200, r.content)
        me = self.client.get('/api/me', HTTP_AUTHORIZATION='Bearer ' + r.json()['token']).json()
        self.assertEqual(me['full_name'], 'Anita K.')
        self.assertTrue(AuditEntry.objects.filter(action='dev.view_as', result='alert').exists())
        self.assertIn(self.demo.full_name, [p['name'] for p in self.client.get('/api/dev/people', REMOTE_ADDR='127.0.0.1', **login(self.owner)).json()['people']])

    def test_real_people_and_non_owners_are_refused(self):
        self.assertEqual(self.go(self.owner, self.real.id).status_code, 400)
        self.assertEqual(self.go(self.owner, self.owner.id).status_code, 400)
        self.assertEqual(self.go(self.real, self.demo.id).status_code, 404)

    def test_off_by_default_and_never_from_another_address(self):
        with override_settings(DEV_VIEW_AS=False):
            self.assertEqual(self.go(self.owner, self.demo.id).status_code, 404)
        with override_settings(DEBUG=False):
            self.assertEqual(self.go(self.owner, self.demo.id).status_code, 404)
        r = self.client.post('/api/dev/view-as', {'profile_id': self.demo.id}, format='json', REMOTE_ADDR='203.0.113.9', **login(self.owner))
        self.assertEqual(r.status_code, 404)
