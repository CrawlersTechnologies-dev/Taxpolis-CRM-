from rest_framework.test import APITestCase

from accounts.models import Profile, Role
from audit.models import AuditEntry
from signin.tokens import issue_token

from .models import Lead, LeadSource


class LeadSourceTests(APITestCase):
    def setUp(self):
        self.owner = Profile.objects.create(email='boss@src.test', role=Role.OWNER, full_name='Boss', status='active')
        self.agent = Profile.objects.create(email='anita@src.test', role=Role.CALLER, full_name='Anita', status='active')
        self.meta = LeadSource.objects.filter(prefix='MT').first() or LeadSource.objects.create(name='Meta Ads', prefix='MT', next_number=1000)

    def call(self, who, method, path, body=None):
        return getattr(self.client, method)(path, body or {}, format='json', HTTP_AUTHORIZATION='Bearer ' + issue_token(who)[0])

    def test_owner_lists_adds_and_edits_sources(self):
        Lead.objects.create(name='A', phone='2145550101', source=self.meta, owner=self.agent, created_by=self.owner)
        listed = {s['prefix']: s for s in self.call(self.owner, 'get', '/api/admin/lead-sources').json()['sources']}
        self.assertEqual((listed['MT']['leads'], listed['MT']['next_id']), (1, 'MT-1001'))
        r = self.call(self.owner, 'post', '/api/admin/lead-sources', {'name': 'Instagram influencer', 'prefix': 'ig', 'next_number': 200})
        self.assertEqual((r.status_code, r.json()['next_id']), (201, 'IG-200'))
        r = self.call(self.owner, 'put', f'/api/admin/lead-sources/{r.json()["id"]}', {'name': 'Instagram', 'prefix': 'INS', 'next_number': 300})
        self.assertEqual((r.status_code, r.json()['next_id']), (200, 'INS-300'))
        self.assertEqual(AuditEntry.objects.filter(action='admin.lead_source').count(), 2)

    def test_bad_or_duplicate_values_refused(self):
        post = lambda **b: self.call(self.owner, 'post', '/api/admin/lead-sources', b).status_code
        self.assertEqual(post(name='', prefix='XY'), 400)
        self.assertEqual(post(name='Bad', prefix='X1'), 400)
        self.assertEqual(post(name='Bad', prefix='TOOLONGX'), 400)
        self.assertEqual(post(name='Bad', prefix='XY', next_number='abc'), 400)
        self.assertEqual(post(name='Bad', prefix='XY', next_number=0), 400)
        self.assertEqual(post(name='Other', prefix='mt'), 400)  # prefix taken
        self.assertEqual(post(name=self.meta.name.lower(), prefix='ZZ'), 400)  # name taken
        self.assertEqual(self.call(self.owner, 'put', '/api/admin/lead-sources/99999', {'name': 'x', 'prefix': 'QQ'}).status_code, 404)

    def test_only_the_owner(self):
        self.assertEqual(self.call(self.agent, 'get', '/api/admin/lead-sources').status_code, 403)
        self.assertEqual(self.call(self.agent, 'post', '/api/admin/lead-sources', {'name': 'N', 'prefix': 'NN'}).status_code, 403)
        self.assertEqual(self.call(self.agent, 'put', f'/api/admin/lead-sources/{self.meta.pk}', {'name': 'N', 'prefix': 'NN'}).status_code, 403)

    def test_new_leads_use_the_edited_prefix_and_number(self):
        self.call(self.owner, 'put', f'/api/admin/lead-sources/{self.meta.pk}', {'name': 'Meta Ads', 'prefix': 'MT', 'next_number': 5000})
        lead = Lead.objects.create(name='B', phone='2145550102', source=LeadSource.objects.get(pk=self.meta.pk), owner=self.agent, created_by=self.owner)
        self.assertEqual(lead.lead_id, 'MT-5000')
