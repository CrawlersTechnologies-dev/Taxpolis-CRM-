"""Client, 2 Jan 2027: Billing staff shouldn't see the revenue totals; the Owner can switch them on per role."""
from django.test import TestCase
from rest_framework.test import APIClient

from accounts.models import Profile, Role
from signin.tokens import issue_token


class RevenueTotalsSwitchTests(TestCase):
    def setUp(self):
        self.owner = Profile.objects.create(email='o@x.test', full_name='Owner', role=Role.OWNER, status='active')
        self.billing = Profile.objects.create(email='b@x.test', full_name='Bina', role=Role.BILLING, status='active')

    def as_(self, who):
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION='Bearer ' + issue_token(who)[0])
        return c

    def test_billing_sees_only_payments_to_confirm_until_the_owner_allows_it(self):
        b = self.as_(self.billing).get('/api/billing/summary').json()
        self.assertEqual(set(b), {'money', 'to_confirm'})
        self.assertFalse(b['money'])
        self.assertTrue(self.as_(self.owner).get('/api/billing/summary').json()['money'])  # the Owner always sees them
        r = self.as_(self.owner).put('/api/admin/roles/billing', {'changes': {'bill.money': True}}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertIn('collected_month', self.as_(self.billing).get('/api/billing/summary').json())
        self.assertEqual(self.as_(self.billing).put('/api/admin/roles/billing', {'changes': {'bill.money': False}}, format='json').status_code, 403)
