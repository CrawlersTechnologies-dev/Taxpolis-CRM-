import io
from datetime import timedelta

from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from rest_framework.test import APIClient
from openpyxl import Workbook

import xlsxio
from accounts.models import Profile, Role, RolePermissions
from audit.models import AuditEntry
from cases.models import Case
from leads.test_api import LeadApiTestCase
from signin.tokens import issue_token
from work.models import Notification

from . import services
from .models import Questionnaire
from .schema import applies, required_keys


class SheetCase(LeadApiTestCase):
    def setUp(self):
        super().setUp()
        self.case = Case.objects.create(case_id='TX-9600', lead=self.lead_a, agent=self.anita, review_cpa=self.cpa, status='cpa_review')
        self.client_user = Profile.objects.create(email='imran@x.com', role=Role.CLIENT, full_name='Imran Das', status='active')
        self.api = APIClient()

    def c(self, method, path, body=None, **kw):
        return getattr(self.api, method)(path, body, HTTP_AUTHORIZATION='Bearer ' + issue_token(self.client_user, aal='aal1')[0], **kw)

    def upload(self, rows):
        wb = Workbook()
        for r in rows:
            wb.active.append(r)
        out = io.BytesIO()
        wb.save(out)
        return self.c('post', '/api/portal/sheet/import', {'file': SimpleUploadedFile('sheet.xlsx', out.getvalue())}, format='multipart')


class RulesTests(SheetCase):
    def test_dependants_only_when_not_single(self):
        sec = next(s for s in __import__('questionnaire.schema', fromlist=['SECTIONS']).SECTIONS if s['id'] == 'dependents')
        self.assertFalse(applies(sec, {'marital': 'Single'}))
        for m in ('Married', 'Divorced', 'Widowed', ''):
            self.assertTrue(applies(sec, {'marital': m}), m)
        self.assertNotIn('has_dependents', required_keys({'marital': 'Single'}))
        self.assertIn('has_dependents', required_keys({'marital': 'Married'}))

    def test_a_missing_expense_total_becomes_the_sum_of_the_lines(self):
        q, err = services.save(self.case, {'exp_gas': '100', 'exp_rent': '1,200.50', 'exp_other': '49.50'})
        self.assertEqual(err, {})
        self.assertEqual(services.load(self.case)['exp_total'], '1350.00')
        services.save(self.case, {'exp_gas': '10'})
        self.assertEqual(services.load(self.case)['exp_total'], '1350.00')  # a total already there is not overwritten
        services.save(self.case, {'exp_total': '2000'})
        self.assertEqual(services.load(self.case)['exp_total'], '2000.00')


class PortalSheetTests(SheetCase):
    def test_the_client_opens_and_saves_their_sheet(self):
        d = self.c('get', '/api/portal/sheet').json()
        self.assertEqual((d['case_id'], d['editable'], d['answers']['first_name']), ('TX-9600', True, 'Imran'))
        r = self.c('put', '/api/portal/sheet', {'answers': {'marital': 'Married', 'ssn': '123-45-6789', 'exp_gas': '50'}}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['answers']['ssn'], '•••-••-6789')  # never sent back in full
        self.assertEqual(services.load(self.case)['ssn'], '123456789')
        self.assertTrue(AuditEntry.objects.filter(action='questionnaire.save').exists())

    def test_editing_is_open_until_the_return_is_filed(self):
        for st in ('submitted', 'invoiced', 'in_progress', 'esign'):
            self.case.status = st
            self.case.save()
            self.assertEqual(self.c('put', '/api/portal/sheet', {'answers': {'occupation': 'Engineer'}}, format='json').status_code, 200, st)
        self.case.status = 'filed'
        self.case.save()
        self.assertEqual(self.c('put', '/api/portal/sheet', {'answers': {'occupation': 'Doctor'}}, format='json').status_code, 400)
        self.assertEqual(self.c('get', '/api/portal/sheet').json()['editable'], False)
        self.assertEqual(self.upload([['Key'], ['occupation', '', '', 'x']]).status_code, 400)

    def test_the_team_is_told_once_documents_are_in_but_not_during_the_link_stage(self):
        self.case.status = 'link_shared'
        self.case.save()
        self.c('put', '/api/portal/sheet', {'answers': {'occupation': 'A'}}, format='json')
        self.assertFalse(Notification.objects.filter(text__contains='updated their tax notes sheet').exists())  # the activity feed's own note is separate
        self.case.history.update(at=timezone.now() - timedelta(hours=1))  # long ago
        self.case.status = 'cpa_review'
        self.case.save()
        self.c('put', '/api/portal/sheet', {'answers': {'occupation': 'B'}}, format='json')
        self.c('put', '/api/portal/sheet', {'answers': {'occupation': 'C'}}, format='json')
        self.assertEqual(Notification.objects.filter(recipient=self.anita).count(), 1)  # not a message per keystroke
        self.assertEqual(Notification.objects.filter(recipient=self.cpa).count(), 1)
        self.assertEqual(self.case.history.filter(kind='sheet').count(), 2)  # one at the link stage, one later; the quick repeat added none

    def test_bad_answers_are_refused_and_other_roles_cannot_use_it(self):
        r = self.c('put', '/api/portal/sheet', {'answers': {'dob': '2999-01-01'}}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertNotIn('dob', services.load(self.case))
        self.assertEqual(self.as_(self.anita).get('/api/portal/sheet').status_code, 403)
        self.assertEqual(APIClient().get('/api/portal/sheet').status_code, 401)

    def test_no_case_yet(self):
        self.case.delete()
        self.assertEqual(self.c('get', '/api/portal/sheet').status_code, 403)


class ExcelRoundTripTests(SheetCase):
    def download(self):
        r = self.c('get', '/api/portal/sheet/export')
        self.assertEqual(r.status_code, 200)
        return [x + [''] * (5 - len(x)) for x in xlsxio.read_rows(r.content)]  # trailing empty cells are not stored

    def test_the_download_has_the_layout_and_masks_the_ssn(self):
        services.save(self.case, {'marital': 'Married', 'ssn': '123-45-6789', 'stocks': 'yes', 'stocks_detail': '$500 gain', 'dob': '1990-04-12'})
        rows = self.download()
        self.assertEqual(rows[0], ['Key', 'Section', 'Question', 'Answer', 'Details'])
        by = {r[0]: r for r in rows[1:]}
        self.assertEqual((by['ssn'][3], by['stocks'][3], by['stocks'][4], by['dob'][3]), ('•••-••-6789', 'Yes', '$500 gain', '1990-04-12'))
        self.assertNotIn('123456789', str(rows))
        self.assertIn('dependents.1.name', by)  # room to add a dependant
        self.assertTrue(AuditEntry.objects.filter(action='questionnaire.export').exists())

    def test_filling_the_downloaded_file_and_uploading_it_again(self):
        rows = self.download()
        for r in rows:
            if r[0] == 'occupation':
                r[3] = 'Engineer'
            if r[0] == 'stocks':
                r[3], r[4] = 'yes', '$900 gain'
            if r[0] == 'marital':
                r[3] = 'married'
            if r[0] == 'dependents.1.name':
                r[3] = 'Little Imran'
            if r[0] == 'dependents.1.relationship':
                r[3] = 'Son'
            if r[0] == 'exp_gas':
                r[3] = 120
            if r[0] == 'has_dependents':
                r[3] = 'Yes'
        r = self.upload(rows)
        self.assertEqual(r.status_code, 200, r.content)
        a = services.load(self.case)
        self.assertEqual((a['occupation'], a['stocks'], a['stocks_detail'], a['marital'], a['exp_gas']), ('Engineer', 'yes', '$900 gain', 'Married', '120.00'))
        self.assertEqual(a['dependents'], [{'name': 'Little Imran', 'relationship': 'Son'}])

    def test_a_masked_ssn_in_the_file_leaves_the_saved_number_alone(self):
        services.save(self.case, {'ssn': '123-45-6789'})
        self.assertEqual(self.upload(self.download()).status_code, 200)
        self.assertEqual(services.load(self.case)['ssn'], '123456789')

    def test_one_bad_row_saves_nothing_and_lists_the_problems(self):
        rows = self.download()
        for r in rows:
            if r[0] == 'dob':
                r[3] = 'last Tuesday'
            if r[0] == 'occupation':
                r[3] = 'Should not be saved'
        r = self.upload(rows)
        self.assertEqual(r.status_code, 400)
        self.assertIn('need fixing', r.json()['detail'])
        self.assertTrue(any('date' in p.lower() for p in r.json()['problems']))
        self.assertNotIn('occupation', services.load(self.case))

    def test_files_that_are_not_our_sheet(self):
        self.assertEqual(self.upload([['Name', 'Phone'], ['a', 'b']]).status_code, 400)
        r = self.c('post', '/api/portal/sheet/import', {'file': SimpleUploadedFile('x.xlsx', b'not a workbook')}, format='multipart')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.c('post', '/api/portal/sheet/import', {}, format='multipart').status_code, 400)

    def test_formulas_in_an_uploaded_sheet_are_never_run(self):
        rows = self.download()
        for r in rows:
            if r[0] == 'occupation':
                r[3] = '=HYPERLINK("http://evil")'
        self.upload(rows)
        self.assertNotEqual(services.load(self.case).get('occupation'), 2)


class StaffExportTests(SheetCase):
    def test_who_may_download_the_sheet_for_a_case(self):
        services.save(self.case, {'ssn': '123-45-6789'})
        url = f'/api/cases/{self.case.case_id}/questionnaire/export'
        r = self.as_(self.owner).get(url)
        self.assertEqual(r.status_code, 200)
        self.assertNotIn('123456789', str(xlsxio.read_rows(r.content)))
        self.assertTrue(AuditEntry.objects.filter(action='questionnaire.export', result='alert').exists())
        self.assertEqual(self.as_(self.cpa).get(url).status_code, 200)  # CPA has 'Tax sheet Excel' by default
        self.assertEqual(self.as_(self.anita).get(url).status_code, 403)
        RolePermissions.objects.update_or_create(role=Role.CPA, defaults={'changes': {'data.cdfxl': False}})
        self.assertEqual(self.as_(self.cpa).get(url).status_code, 403)


class FamilyTests(SheetCase):
    def put(self, answers):
        r = self.c('put', '/api/portal/sheet', {'answers': answers}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()['family']

    def test_progress_counts_you_your_spouse_and_each_dependant(self):
        f = self.put({'marital': 'Single'})
        self.assertEqual((f['need'], f['have'], f['spouse'], f['dependants'], f['us_address']), (1, 0, False, 0, False))
        f = self.put({'marital': 'Married', 'ssn': '123-45-6789', 'has_dependents': 'yes', 'dependents': [{'name': 'Kid One', 'relationship': 'Son'}, {'name': 'Kid Two', 'ssn': '987-65-4321'}]})
        self.assertEqual((f['need'], f['have'], f['missing'], f['dependants']), (4, 2, 2, 2))
        f = self.put({'marital': 'Single'})  # dependants don't count for a single filer
        self.assertEqual((f['need'], f['dependants']), (1, 0))

    def test_the_india_address_is_saved_and_the_pin_is_checked(self):
        self.put({'in_address': '12 MG Road', 'in_city': 'Bengaluru', 'in_state': 'Karnataka', 'in_pin': '560001'})
        self.assertTrue(self.c('get', '/api/portal/sheet').json()['family']['india_address'])
        r = self.c('put', '/api/portal/sheet', {'answers': {'in_pin': '56'}}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertIn('6 digits', r.json()['detail'])

    def test_numbers_never_appear_in_the_family_summary(self):
        f = self.put({'ssn': '123-45-6789', 'street': '1 Main', 'city': 'Plano', 'state': 'Texas', 'zip': '75024'})
        self.assertNotIn('6789', str(f))
        self.assertEqual((f['have'], f['us_address'], f['complete']), (1, True, True))

    def test_billing_is_asked_to_collect_the_numbers_after_payment_and_the_task_closes_itself(self):
        from billing.models import Invoice
        from billing import services as billing
        from work.models import Notification, Task
        billing_user = Profile.objects.create(email='bill@x.com', role=Role.BILLING, full_name='Bill', status='active')
        self.case.status = 'invoiced'
        self.case.save()
        Invoice.objects.create(case=self.case, number='INV-9', fee=100)
        billing.record_payment(self.case, 100, 'Zelle', billing_user)
        self.case.refresh_from_db()
        self.assertEqual(self.case.status, 'paid')
        task = Task.objects.get(title__startswith='Collect SSN / ITIN', done=False)
        self.assertIn('0 of 1 numbers', task.title)
        billing.record_payment  # only one task, even if asked again
        billing.ask_for_numbers(self.case)
        self.assertEqual(Task.objects.filter(title__startswith='Collect SSN').count(), 1)
        self.put({'ssn': '123-45-6789', 'street': '1 Main', 'city': 'Plano', 'state': 'Texas', 'zip': '75024'})
        task.refresh_from_db()
        self.assertTrue(task.done)
        self.assertTrue(self.case.history.filter(text__startswith='Client added family SSN / ITIN').exists())

    def test_confirming_the_payment_does_not_close_the_collect_task(self):
        from billing import services as billing
        from work.models import Task
        billing_user = Profile.objects.create(email='bill@x.com', role=Role.BILLING, full_name='Bill', status='active')
        self.case.status = 'paid'
        self.case.save()
        billing.ask_for_numbers(self.case)
        billing.confirm_payment(self.case, self.cpa, billing_user)
        self.assertTrue(Task.objects.filter(title__startswith='Collect SSN', done=False).exists())

    def test_who_sees_the_family_counts_on_a_case(self):
        self.c('put', '/api/portal/sheet', {'answers': {'ssn': '123-45-6789'}}, format='json')
        self.assertEqual(self.as_(self.owner).get(f'/api/cases/{self.case.case_id}').json()['family']['have'], 1)
        self.assertEqual(self.as_(self.anita).get(f'/api/cases/{self.case.case_id}').json()['family'], None)
