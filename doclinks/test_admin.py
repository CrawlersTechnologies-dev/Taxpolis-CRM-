import re
import tempfile
from datetime import timedelta
from pathlib import Path

from django.core.cache import cache
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Profile, Role, RolePermissions
from audit.models import AuditEntry
from cases.models import Case, CaseDocument
from leads.models import Lead
from leads.test_api import LeadApiTestCase

from .models import DocLink


@override_settings(PRIVATE_FILES_DIR=Path(tempfile.mkdtemp(prefix='tx-private-')))
class AdminDocLinkTests(LeadApiTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.case = Case.objects.create(case_id='TX-9600', lead=self.lead_a, agent=self.anita, ref_code='dl1', status='link_shared')
        CaseDocument.objects.create(case=self.case, name='W-2')
        CaseDocument.objects.create(case=self.case, name='Passport')
        r = self.as_(self.anita).post(f'/api/cases/{self.case.case_id}/doc-link', {}, format='json')
        self.token = re.search(r'upload=(\S+)', r.json()['url']).group(1)
        self.public = APIClient()

    def list(self, who=None):
        return (who and self.as_(who) or self.as_(self.owner)).get('/api/admin/doc-links')

    def put(self, body, who=None):
        return self.as_(who or self.owner).put(f'/api/admin/doc-links/{self.case.case_id}', body, format='json')

    def mine(self, data):
        return next(x for x in data['links'] if x['case_id'] == self.case.case_id)

    def test_list_shows_status_documents_and_opens(self):
        self.public.get('/api/upload/' + self.token)
        d = self.list().json()
        row = self.mine(d)
        self.assertEqual((row['status'], row['docs_uploaded'], row['docs_total'], row['opens'], row['created_by']), ('active', 0, 2, 1, self.anita.full_name))
        self.assertEqual((d['counts']['active'], d['counts']['unopened']), (1, 0))
        self.assertEqual(d['can'], {'create': True, 'edit': True, 'delete': True})

    def test_statuses_expired_off_done_and_no_link(self):
        link = DocLink.objects.get()
        DocLink.objects.filter(pk=link.pk).update(expires_at=timezone.now() - timedelta(days=1))
        self.assertEqual(self.mine(self.list().json())['status'], 'expired')
        DocLink.objects.filter(pk=link.pk).update(expires_at=timezone.now() + timedelta(days=5), revoked_at=timezone.now())
        self.assertEqual(self.mine(self.list().json())['status'], 'off')
        Case.objects.filter(pk=self.case.pk).update(status='submitted')
        self.assertEqual(self.mine(self.list().json())['status'], 'done')  # the documents are in, whatever the link says
        Case.objects.filter(pk=self.case.pk).update(status='link_shared')
        DocLink.objects.all().delete()
        self.assertEqual(self.mine(self.list().json())['status'], 'none')

    def test_roles_screen_decides_who_may_view_create_edit_and_delete(self):
        self.assertEqual(self.list(self.anita).status_code, 403)
        RolePermissions.objects.update_or_create(role=Role.CALLER, defaults={'changes': {'dl.view': True}})
        d = self.list(self.anita).json()
        self.assertEqual(d['can'], {'create': False, 'edit': False, 'delete': False})  # view only
        self.assertEqual(self.put({'active': False}, self.anita).status_code, 403)
        self.assertEqual(self.as_(self.anita).delete(f'/api/admin/doc-links/{self.case.case_id}').status_code, 403)
        self.assertEqual(self.as_(self.anita).post('/api/admin/doc-links', {}, format='json').status_code, 403)
        RolePermissions.objects.update_or_create(role=Role.CALLER, defaults={'changes': {'dl.view': True, 'dl.edit': True}})
        self.assertEqual(self.put({'active': False}, self.anita).status_code, 200)

    def test_turn_off_and_on_changes_what_the_client_can_do(self):
        self.assertEqual(self.put({'active': False}).json()['changed'], ['turned off'])
        self.assertEqual(self.public.get('/api/upload/' + self.token).status_code, 410)
        self.assertEqual(self.put({'active': True}).json()['changed'], ['turned on'])
        self.assertEqual(self.public.get('/api/upload/' + self.token).status_code, 200)  # the same URL works again
        self.assertEqual(self.as_(self.owner).delete(f'/api/admin/doc-links/{self.case.case_id}').json()['status'], 'off')
        self.assertTrue(AuditEntry.objects.filter(action='doclink.edit').exists())
        self.assertTrue(self.case.history.filter(text__startswith='Document link edited').exists())

    def test_an_expired_link_cannot_be_turned_back_on_without_a_new_date(self):
        link = DocLink.objects.get()
        DocLink.objects.filter(pk=link.pk).update(expires_at=timezone.now() - timedelta(days=1), revoked_at=timezone.now())
        self.assertEqual(self.put({'active': True}).status_code, 400)
        later = (timezone.localdate() + timedelta(days=10)).isoformat()
        r = self.put({'active': True, 'expires': later})  # a later date and turning it on, together
        self.assertEqual((r.status_code, len(r.json()['changed'])), (200, 2))

    def test_expiry_must_be_a_sensible_date(self):
        today = timezone.localdate()
        self.assertEqual(self.put({'expires': 'soon'}).status_code, 400)
        self.assertEqual(self.put({'expires': (today - timedelta(days=2)).isoformat()}).status_code, 400)
        self.assertEqual(self.put({'expires': (today + timedelta(days=200)).isoformat()}).status_code, 400)
        r = self.put({'expires': (today + timedelta(days=40)).isoformat()})
        self.assertEqual((r.status_code, len(r.json()['changed'])), (200, 1))
        self.assertEqual(self.put({}).json()['changed'], [])  # nothing to change

    def test_request_and_remove_documents_while_waiting(self):
        w2 = self.case.docs.get(name='W-2')
        r = self.put({'add': ['1099-B statement'], 'remove': [w2.pk]})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(sorted(self.case.docs.values_list('name', flat=True)), ['1099-B statement', 'Passport'])
        self.assertEqual(self.put({'add': ['passport']}).status_code, 400)  # already requested
        every = list(self.case.docs.values_list('pk', flat=True))
        self.assertEqual(self.put({'remove': every}).status_code, 400)  # keep at least one

    def test_a_received_document_cannot_be_removed_and_a_submitted_case_is_locked(self):
        w2 = self.case.docs.get(name='W-2')
        CaseDocument.objects.filter(pk=w2.pk).update(status='uploaded')
        self.put({'remove': [w2.pk]})
        self.assertTrue(self.case.docs.filter(pk=w2.pk).exists())
        Case.objects.filter(pk=self.case.pk).update(status='submitted')
        self.assertEqual(self.put({'add': ['Late']}).status_code, 400)
        self.assertEqual(self.put({'new_url': True}).status_code, 400)

    def test_a_new_url_retires_the_old_one_and_is_shown_once(self):
        r = self.put({'new_url': True})
        url = r.json()['url']
        self.assertIn('upload=', url)
        self.assertEqual(self.public.get('/api/upload/' + self.token).status_code, 410)
        self.assertEqual(self.public.get('/api/upload/' + re.search(r'upload=(\S+)', url).group(1)).status_code, 200)
        self.assertNotIn('upload=', str(self.list().json()))  # the list never carries a link

    def test_owner_creates_a_link_for_a_lead_without_one(self):
        d = self.list().json()
        lead = next(l for l in d['leads'] if l['id'] == self.lead_d.lead_id)
        r = self.as_(self.owner).post('/api/admin/doc-links', {'lead_id': lead['id'], 'return_type': '1040 + FBAR', 'days': 7, 'docs': ['W-2', 'Passport / visa (I-797)']}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        link = DocLink.objects.get(case__lead=self.lead_d)
        self.assertLess(abs((link.expires_at - link.created_at) - timedelta(days=7)), timedelta(minutes=1))  # seven days
        self.assertEqual(Case.objects.get(lead=self.lead_d).return_type, '1040 + FBAR')
        again = self.as_(self.owner).post('/api/admin/doc-links', {'lead_id': lead['id'], 'return_type': '1040', 'days': 7, 'docs': ['W-2']}, format='json')
        self.assertEqual(again.status_code, 400)  # it has a case now
        for bad in ({'docs': []}, {'days': 5}, {'return_type': 'Other'}):
            body = {'lead_id': self.lead_new.lead_id, 'return_type': '1040', 'days': 7, 'docs': ['W-2'], **bad}
            self.assertEqual(self.as_(self.owner).post('/api/admin/doc-links', body, format='json').status_code, 400, bad)

    def test_view_one_link(self):
        d = self.as_(self.owner).get(f'/api/admin/doc-links/{self.case.case_id}').json()
        self.assertEqual([x['name'] for x in d['docs']], ['W-2', 'Passport'])
        self.assertEqual(self.as_(self.owner).get('/api/admin/doc-links/TX-0000').status_code, 404)
