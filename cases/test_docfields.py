import re
import tempfile
from pathlib import Path

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from rest_framework.test import APIClient, APITestCase

from accounts.models import Profile, Role
from audit.models import AuditEntry
from leads.models import Lead, LeadSource
from signin.tokens import issue_token

from . import services
from .models import CaseDocument, DocField

PDF = b'%PDF-1.4\n1 0 obj\n<<>>\nendobj\n' + b'x' * 200
PNG = b'\x89PNG\r\n\x1a\n' + b'y' * 100


@override_settings(PRIVATE_FILES_DIR=Path(tempfile.mkdtemp(prefix='tx-private-')))
class DocFieldTests(APITestCase):
    def setUp(self):
        cache.clear()
        mk = lambda e, r, n: Profile.objects.create(email=e, role=r, full_name=n, status='active')
        self.owner = mk('boss@df.test', Role.OWNER, 'Boss')
        self.agent = mk('anita@df.test', Role.CALLER, 'Anita K.')
        self.source = LeadSource.objects.filter(prefix='MT').first() or LeadSource.objects.create(name='Meta Ads', prefix='MT', next_number=1000)

    def call(self, who, method, path, body=None):
        return getattr(self.client, method)(path, body or {}, format='json', HTTP_AUTHORIZATION='Bearer ' + issue_token(who)[0])

    def new(self, **kw):
        return self.call(self.owner, 'post', '/api/admin/doc-fields', {'name': '1099-B brokerage', 'help': 'For {year}.', 'accept': ['PDF'], 'auto': 'tags', 'tags': ['Business'], **kw})

    def lead(self, n):
        return Lead.objects.create(lead_id=f'MT-22{n:02d}', name=f'Client {n}', email=f'c{n}@example.com', phone=f'21455506{n:02d}', source=self.source, owner=self.agent, created_by=self.owner)

    def test_the_starting_documents_are_there(self):
        d = self.call(self.owner, 'get', '/api/admin/doc-fields').json()
        names = [f['name'] for f in d['fields']]
        self.assertEqual(names[:2], ['W-2', 'Passport / visa (I-797)'])
        self.assertIn('Prior-year return', names)
        prior = next(f for f in d['fields'] if f['name'] == 'Prior-year return')
        self.assertEqual((prior['required'], prior['auto'], prior['auto_text']), (False, 'all', 'Every link'))
        fbar = next(f for f in d['fields'] if 'FBAR' in f['name'])
        self.assertEqual(fbar['auto_text'], 'FBAR, FATCA returns')

    def test_owner_adds_edits_hides_and_deletes(self):
        self.assertEqual(self.new().status_code, 201)
        pk = DocField.objects.get(name='1099-B brokerage').pk
        r = self.call(self.owner, 'put', f'/api/admin/doc-fields/{pk}', {'name': '1099-B statement', 'help': '', 'accept': ['PDF', 'PNG'], 'auto': 'all', 'required': False})
        self.assertEqual(r.status_code, 200, r.content)
        f = DocField.objects.get(pk=pk)
        self.assertEqual((f.name, f.auto, f.tags, f.required, f.accept), ('1099-B statement', 'all', [], False, ['PDF', 'PNG']))
        self.call(self.owner, 'put', f'/api/admin/doc-fields/{pk}', {'active': False})
        self.assertNotIn('1099-B statement', services.library_names())
        self.assertEqual(self.call(self.owner, 'delete', f'/api/admin/doc-fields/{pk}').status_code, 200)
        self.assertEqual(self.call(self.owner, 'delete', f'/api/admin/doc-fields/{pk}').status_code, 404)
        self.assertEqual(AuditEntry.objects.filter(action='admin.doc_field').count(), 4)

    def test_bad_values_are_refused(self):
        for bad in ({'name': 'x'}, {'name': 'w-2'}, {'auto': 'sometimes'}, {'auto': 'tags', 'tags': []}, {'accept': []}, {'accept': ['EXE']}, {'help': 'h' * 201}):
            self.assertEqual(self.new(**bad).status_code, 400, bad)

    def test_only_the_owner(self):
        self.assertEqual(self.call(self.agent, 'get', '/api/admin/doc-fields').status_code, 403)
        self.assertEqual(self.call(self.agent, 'post', '/api/admin/doc-fields', {'name': 'Nope', 'accept': ['PDF']}).status_code, 403)
        self.assertEqual(self.call(self.agent, 'delete', f'/api/admin/doc-fields/{DocField.objects.first().pk}').status_code, 403)

    def test_new_links_get_the_documents_the_fields_say(self):
        self.new(auto='tags', tags=['FBAR'])
        usual = services.docs_for_return('1040 + State')
        self.assertEqual(usual, ['W-2', 'Passport / visa (I-797)', 'Prior-year return'])
        with_fbar = services.docs_for_return('Federal + FBAR')
        self.assertIn('India bank balances (FBAR)', with_fbar)
        self.assertIn('1099-B brokerage', with_fbar)
        self.assertIn('Business P&L', services.docs_for_return('Business + 1040'))

    def test_a_hidden_field_is_no_longer_added_or_offered(self):
        DocField.objects.filter(name='Prior-year return').update(active=False)
        self.assertNotIn('Prior-year return', services.docs_for_return('1040'))
        self.assertNotIn('Prior-year return', services.library_names())

    def test_optional_follows_the_field_and_is_applied_to_new_cases(self):
        DocField.objects.filter(name='W-2').update(required=False)
        case, _ = services.get_or_create_case(self.lead(1), self.agent, '1040')
        optional = {d.name: d.optional for d in case.docs.all()}
        self.assertEqual(optional, {'W-2': True, 'Passport / visa (I-797)': False, 'Prior-year return': True})

    def test_meta_lists_the_active_documents_and_their_rules(self):
        meta = self.call(self.agent, 'get', '/api/cases/meta').json()
        self.assertIn('W-2', meta['doc_library'])
        self.assertEqual(next(f for f in meta['doc_fields'] if f['name'] == 'W-2')['auto'], 'all')

    def test_the_upload_page_uses_the_fields_help_and_file_types(self):
        DocField.objects.filter(name='W-2').update(accept=['PDF'], help='Upload your {year} W-2.')
        case, _ = services.get_or_create_case(self.lead(2), self.agent, '1040')
        token = re.search(r'upload=(\S+)', self.call(self.agent, 'post', f'/api/cases/{case.case_id}/doc-link').json()['url']).group(1)
        public = APIClient()
        w2 = next(d for d in public.get('/api/upload/' + token).json()['docs'] if d['name'] == 'W-2')
        self.assertEqual((w2['hint'], w2['accept']), ('Upload your 2025 W-2.', ['PDF']))
        doc = CaseDocument.objects.get(case=case, name='W-2')
        up = lambda data, name: public.post(f'/api/upload/{token}/docs/{doc.pk}', {'file': SimpleUploadedFile(name, data)}, format='multipart')
        r = up(PNG, 'w2.png')
        self.assertEqual(r.status_code, 400)
        self.assertIn('PDF', str(r.json()))
        self.assertEqual(up(PDF, 'w2.pdf').status_code, 200)

    def test_with_no_fields_at_all_the_built_in_rules_still_work(self):
        DocField.objects.all().delete()
        self.assertEqual(services.docs_for_return('1040 + FBAR'), ['W-2', 'Passport / visa (I-797)', 'India bank balances (FBAR)', 'Prior-year return'])
        self.assertIn('W-2', services.library_names())
        self.assertTrue(services.is_optional('Prior-year return'))
