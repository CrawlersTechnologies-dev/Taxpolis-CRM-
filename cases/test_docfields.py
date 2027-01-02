from cases.models import current_tax_year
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
        self.assertEqual((w2['hint'], w2['accept']), (f'Upload your {current_tax_year()} W-2.', ['PDF']))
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


@override_settings(PRIVATE_FILES_DIR=Path(tempfile.mkdtemp(prefix='tx-private-')))
class LinkQuestionTests(DocFieldTests.__bases__[0]):
    """Admin → Document fields can also hold questions (text, number, date, dropdown) that the upload link asks."""

    setUp, call, lead = DocFieldTests.setUp, DocFieldTests.call, DocFieldTests.lead

    def q(self, **kw):
        body = {'name': 'Months in the US', 'kind': 'number', 'help': 'In {year}', 'auto': 'all', 'required': True, **kw}
        return self.call(self.owner, 'post', '/api/admin/doc-fields', body)

    def link(self, n, ret='1040'):
        case, _ = services.get_or_create_case(self.lead(n), self.agent, ret)
        token = re.search(r'upload=(\S+)', self.call(self.agent, 'post', f'/api/cases/{case.case_id}/doc-link').json()['url']).group(1)
        return case, token

    def test_owner_adds_questions_and_they_stay_out_of_the_document_lists(self):
        self.assertEqual(self.q().status_code, 201)
        r = self.q(name='Bought Marketplace insurance?', kind='select', options=['Yes', 'No', 'yes', ' '], auto='tags', tags=['FBAR'])
        f = next(x for x in r.json()['fields'] if x['name'] == 'Bought Marketplace insurance?')
        self.assertEqual((f['kind'], f['options'], f['accept'], f['auto_text']), ('select', ['Yes', 'No'], [], 'FBAR returns'))
        self.assertNotIn('Months in the US', services.library_names())
        self.assertNotIn('Months in the US', services.docs_for_return('1040'))
        self.assertTrue(AuditEntry.objects.filter(event='Added a client question').exists())

    def test_bad_questions_are_refused(self):
        self.assertEqual(self.q(kind='select', options=['Only one']).status_code, 400)
        self.assertEqual(self.q(auto='none').status_code, 400)  # a question is asked on every link or some return types
        self.assertEqual(self.q(kind='photo').status_code, 400)
        self.q()
        self.assertEqual(self.q(name='months in the us').status_code, 400)

    def test_new_links_ask_the_questions_that_apply_and_the_client_answers(self):
        self.q()
        self.q(name='Moved on', kind='date', required=False)
        self.q(name='Marketplace?', kind='select', options=['Yes', 'No'], auto='tags', tags=['FBAR'])
        case, token = self.link(1)
        public = APIClient()
        page = public.get('/api/upload/' + token).json()
        self.assertEqual([x['label'] for x in page['questions']], ['Months in the US', 'Moved on'])  # no FBAR question on a 1040
        self.assertEqual((page['questions'][0]['help'], page['questions_left']), (f'In {case.tax_year}', 1))
        ids = {x['label']: x['id'] for x in page['questions']}
        for bad in ({ids['Months in the US']: 'twelve'}, {ids['Moved on']: '2025-13-40'}, {'999999': '1'}):
            self.assertEqual(public.post(f'/api/upload/{token}/answers', {'answers': bad}, format='json').status_code, 400)
        r = public.post(f'/api/upload/{token}/answers', {'answers': {ids['Months in the US']: '8', ids['Moved on']: '2025-04-01'}}, format='json')
        self.assertEqual((r.status_code, r.json()['questions_left']), (200, 0))
        self.assertTrue(AuditEntry.objects.filter(action='doclink.answers').exists())
        # the team sees them on the case
        staff = self.call(self.owner, 'get', f'/api/cases/{case.case_id}/questionnaire').json()['link_questions']
        self.assertEqual([(x['label'], x['value']) for x in staff], [('Months in the US', '8'), ('Moved on', '2025-04-01')])
        # an FBAR return gets the FBAR question
        _, token2 = self.link(2, '1040 + FBAR')
        self.assertIn('Marketplace?', [x['label'] for x in public.get('/api/upload/' + token2).json()['questions']])

    def test_submit_waits_for_required_answers(self):
        self.q()
        case, token = self.link(3)
        r = APIClient().post(f'/api/upload/{token}/submit')
        self.assertEqual(r.status_code, 400)
        self.assertIn('answer every required question', str(r.json()))

    def test_changing_a_question_does_not_change_what_was_already_asked(self):
        fid = next(x['id'] for x in self.q().json()['fields'] if x['name'] == 'Months in the US')
        case, _ = self.link(4)
        self.call(self.owner, 'put', f'/api/admin/doc-fields/{fid}', {'name': 'Months abroad', 'kind': 'number', 'auto': 'all'})
        self.assertEqual(case.questions.get().label, 'Months in the US')
        r = self.call(self.owner, 'put', f'/api/admin/doc-fields/{fid}', {'name': 'Months abroad', 'kind': 'file', 'accept': ['PDF'], 'auto': 'all'})
        self.assertEqual(r.status_code, 400)  # already asked on a link: can't turn into a document
