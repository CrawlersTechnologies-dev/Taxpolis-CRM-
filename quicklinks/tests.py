from rest_framework.test import APITestCase

from accounts.models import Profile, Role
from audit.models import AuditEntry
from signin.tokens import issue_token

from .models import QuickLink


class QuickLinkTests(APITestCase):
    def setUp(self):
        self.owner = Profile.objects.create(email='boss@ql.test', role=Role.OWNER, full_name='Boss', status='active')
        self.agent = Profile.objects.create(email='anita@ql.test', role=Role.CALLER, full_name='Anita', status='active')
        self.client_p = Profile.objects.create(email='kavita@ql.test', role=Role.CLIENT, full_name='Kavita', status='active')

    def call(self, who, method, path, body=None, **kw):
        token = issue_token(who, aal='aal1', amr=['email_otp'])[0] if who.role == Role.CLIENT else issue_token(who)[0]
        return getattr(self.client, method)(path, body or {}, format='json', HTTP_AUTHORIZATION='Bearer ' + token, **kw)

    def test_the_starting_set_is_there(self):
        self.assertGreaterEqual(QuickLink.objects.count(), 15)
        self.assertTrue(QuickLink.objects.filter(label='Where’s My Refund?', on=True).exists())

    def test_owner_adds_edits_hides_and_removes_a_link(self):
        r = self.call(self.owner, 'post', '/api/admin/quick-links', {'group': 'Mine', 'label': 'FBAR filing', 'url': 'https://bsaefiling.fincen.treas.gov/', 'icon': 'shield'})
        self.assertEqual(r.status_code, 201, r.content)
        pk = r.json()['id']
        r = self.call(self.owner, 'put', f'/api/admin/quick-links/{pk}', {'group': 'Mine', 'label': 'FBAR e-filing', 'url': 'https://bsaefiling.fincen.treas.gov/', 'icon': 'nonsense'})
        self.assertEqual((r.json()['label'], r.json()['icon']), ('FBAR e-filing', 'link'))  # an unknown icon falls back
        self.call(self.owner, 'put', f'/api/admin/quick-links/{pk}', {'on': False})
        labels = lambda who, qs='': [x['label'] for x in self.call(who, 'get', '/api/quick-links' + qs).json()['links']]
        self.assertNotIn('FBAR e-filing', labels(self.owner))  # hidden links are not shown...
        self.assertIn('FBAR e-filing', labels(self.owner, '?all=1'))  # ...but the Owner can still manage them
        self.assertEqual(self.call(self.owner, 'delete', f'/api/admin/quick-links/{pk}').status_code, 204)
        self.assertEqual(AuditEntry.objects.filter(action='admin.quick_link').count(), 4)

    def test_bad_links_are_refused(self):
        post = lambda **b: self.call(self.owner, 'post', '/api/admin/quick-links', {'label': 'X', 'url': 'https://irs.gov/', **b}).status_code
        self.assertEqual(post(url='http://irs.gov/'), 400)  # must be https
        self.assertEqual(post(url='https://nodot'), 400)
        self.assertEqual(post(url='javascript:alert(1)'), 400)
        self.assertEqual(post(url='https://irs.gov/a b'), 400)
        self.assertEqual(post(label=''), 400)
        self.assertEqual(post(group='g' * 61), 400)
        self.assertEqual(self.call(self.owner, 'put', '/api/admin/quick-links/99999', {'label': 'x', 'url': 'https://irs.gov/'}).status_code, 404)

    def test_only_the_owner_manages_links_but_clients_and_staff_can_read_them(self):
        self.assertEqual(self.call(self.agent, 'post', '/api/admin/quick-links', {'label': 'X', 'url': 'https://irs.gov/'}).status_code, 403)
        first = QuickLink.objects.first()
        self.assertEqual(self.call(self.agent, 'put', f'/api/admin/quick-links/{first.pk}', {'on': False}).status_code, 403)
        self.assertEqual(self.call(self.client_p, 'delete', f'/api/admin/quick-links/{first.pk}').status_code, 403)
        for who in (self.agent, self.client_p):
            self.assertGreaterEqual(len(self.call(who, 'get', '/api/quick-links').json()['links']), 15)
        self.assertEqual(len(self.call(self.agent, 'get', '/api/quick-links?all=1').json()['links']), QuickLink.objects.filter(on=True).count())  # only the Owner sees hidden ones

    def test_clients_see_the_tax_tools_screen(self):
        self.assertEqual(self.call(self.client_p, 'get', '/api/screens/ptools').status_code, 200)
