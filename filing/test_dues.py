import json
from datetime import timedelta

from django.db import connection
from django.utils import timezone

from accounts.models import Role
from audit.models import AuditEntry
from cases.models import CaseStatus
from work.models import Notification, Task

from .models import IrsDues
from .tests import FilingTestCase, issue_token

ROUTING = '021000021'  # a routing number with a valid checksum
FUTURE = (timezone.localdate() + timedelta(days=20)).isoformat()


class DuesTestCase(FilingTestCase):
    def call(self, who, method, path, body=None):
        return getattr(self.client, method)(path, body or {}, format='json', HTTP_AUTHORIZATION='Bearer ' + issue_token(who)[0])

    def base(self, sub=''):
        return f'/api/cases/{self.case.case_id}/dues{sub}'

    def record(self, who=None, **extra):
        return self.call(who or self.billing, 'post', self.base(), {'fed': 640, 'state': 120, 'method': 'support', 'note': 'wants help', **extra})

    def debit(self, who=None, **extra):
        body = {'fed': 640, 'state': 120, 'holder': 'Kavita Sharma', 'bank': 'Chase', 'routing': ROUTING, 'type': 'Checking', 'account': '123456789012', 'account2': '123456789012',
                'date': FUTURE, 'via': 'Phone call', 'authorised': True, **extra}
        return self.call(who or self.billing, 'put', self.base('/debit'), body)


class RecordDuesTests(DuesTestCase):
    def test_billing_records_dues_and_support_is_told(self):
        r = self.record()
        self.assertEqual(r.status_code, 200, r.content)
        d = r.json()['dues']
        self.assertEqual((d['fed'], d['state'], d['total'], d['method'], d['status']), (640.0, 120.0, 760.0, 'support', 'open'))
        self.assertTrue(Task.objects.filter(role=Role.SUPPORT, title='Help Kavita Sharma clear dues', done=False).exists())
        self.assertTrue(Notification.objects.filter(recipient=self.support, text__contains='wants help paying').exists())
        self.assertTrue(self.case.history.filter(text__contains='Dues recorded by Kiran B.').exists())
        self.assertTrue(AuditEntry.objects.filter(action='dues.record').exists())

    def test_only_billing_and_bad_input(self):
        for who in (self.support, self.agent, self.cpa):
            self.assertEqual(self.record(who).status_code, 403, who.role)
        for extra in ({'fed': 0, 'state': 0}, {'fed': -5}, {'fed': 'lots'}, {'method': 'magic'}):
            self.assertEqual(self.record(**extra).status_code, 400, extra)
        self.assertEqual(self.record(self.owner).status_code, 200)

    def test_changing_it_does_not_double_the_support_task(self):
        self.record()
        self.record(fed=500)
        self.assertEqual(Task.objects.filter(title='Help Kavita Sharma clear dues').count(), 1)
        self.assertEqual(IrsDues.objects.get().fed, 500)


class SupportFlowTests(DuesTestCase):
    def status(self, who, action, **extra):
        return self.call(who, 'post', self.base('/status'), {'action': action, **extra})

    def test_support_helps_then_clears_and_billing_is_told(self):
        self.record()
        self.assertEqual(self.status(self.support, 'help').json()['dues']['owner'], 'Farah S.')
        self.assertEqual(self.status(self.support, 'clear', how='Magic').status_code, 400)
        r = self.status(self.support, 'clear', how='IRS Direct Pay', note='conf 4F7K')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual((r.json()['dues']['status'], r.json()['dues']['how']), ('cleared', 'IRS Direct Pay'))
        self.assertFalse(Task.objects.filter(title__startswith='Help Kavita', done=False).exists())
        self.assertTrue(Notification.objects.filter(recipient=self.billing, text__contains='were cleared by Farah S.').exists())
        self.assertEqual(self.status(self.support, 'reopen').json()['dues']['status'], 'open')

    def test_only_support_and_owner(self):
        self.record()
        for who in (self.billing, self.agent, self.cpa):
            self.assertEqual(self.status(who, 'help').status_code, 403, who.role)

    def test_the_support_list_filters_and_counts(self):
        self.record()
        get = lambda f: self.call(self.support, 'get', f'/api/support/irs-dues?filter={f}').json()
        self.assertEqual(get('ready')['rows'], [])  # not filed yet, so Support waits
        self.assertEqual(get('wait')['counts']['wait'], 1)
        self.case.status = CaseStatus.FILED
        self.case.save()
        d = get('ready')
        self.assertEqual((len(d['rows']), d['owed'], d['owed_clients']), (1, 760.0, 1))
        self.status(self.support, 'help')
        self.assertEqual((get('ready')['counts']['ready'], get('mine')['counts']['mine'], get('helping')['counts']['helping']), (0, 1, 1))
        self.assertEqual(self.call(self.agent, 'get', '/api/support/irs-dues').status_code, 403)


class DirectDebitTests(DuesTestCase):
    def setUp(self):
        super().setUp()
        self.record(method='debit')

    def test_billing_collects_the_account_and_the_cpa_is_told(self):
        r = self.debit()
        self.assertEqual(r.status_code, 200, r.content)
        d = r.json()['debit']
        self.assertEqual((d['bank'], d['last4'], d['fed'], d['state'], d['entered']), ('Chase', '9012', 640.0, 120.0, None))
        self.assertNotIn('123456789012', json.dumps(r.json()))  # the full account never comes back
        self.assertTrue(Task.objects.filter(assignee=self.cpa, title__startswith='Add IRS direct debit', done=False).exists())
        self.assertTrue(Notification.objects.filter(recipient=self.cpa, text__contains='debit $760.00').exists())
        self.assertTrue(r.json()['can'] and not r.json()['can']['added'])

    def test_the_account_is_encrypted_and_never_in_the_log(self):
        self.debit()
        with connection.cursor() as cur:
            cur.execute('SELECT debit_account, debit_routing FROM filing_irsdues')
            raw = ' '.join(cur.fetchone())
        self.assertNotIn('123456789012', raw)
        self.assertNotIn(ROUTING, raw)
        self.assertNotIn('123456789012', json.dumps(list(AuditEntry.objects.values_list('event', 'record'))))
        self.assertTrue(AuditEntry.objects.filter(action='dues.debit').exists())

    def test_checks(self):
        for extra in ({'authorised': False}, {'date': '2001-01-01'}, {'date': 'soon'}, {'account2': '999'}, {'routing': '123456789'}, {'account': '12', 'account2': '12'},
                      {'type': 'Gold'}, {'bank': ''}, {'via': 'Telepathy'}, {'fed': 0, 'state': 0}):
            self.assertEqual(self.debit(**extra).status_code, 400, extra)
        for who in (self.support, self.cpa, self.agent):
            self.assertEqual(self.debit(who).status_code, 403, who.role)
        self.assertFalse(IrsDues.objects.get().debit_authorised)

    def test_the_cpa_marks_it_added_only_the_cpa_on_the_file(self):
        self.debit()
        url = self.base('/debit/added')
        self.assertEqual(self.call(self.billing, 'post', url).status_code, 403)
        self.assertEqual(self.call(self.cpa, 'post', url).status_code, 200)
        self.assertEqual(self.call(self.cpa, 'post', url).status_code, 400)
        self.assertFalse(Task.objects.filter(title__startswith='Add IRS direct debit', done=False).exists())
        self.assertTrue(Notification.objects.filter(recipient=self.billing, text__contains='debit is on').exists())
        self.assertEqual(self.debit().status_code, 400)  # locked once on the return

    def test_full_account_view_needs_a_reason_and_is_logged(self):
        self.debit()
        url = self.base('/debit/reveal')
        self.assertEqual(self.call(self.cpa, 'post', url, {'field': 'account', 'reason': ''}).status_code, 400)
        r = self.call(self.cpa, 'post', url, {'field': 'account', 'reason': 'entering it on the return'})
        self.assertEqual((r.status_code, r.json()['value']), (200, '123456789012'))
        self.assertEqual(r['Cache-Control'], 'no-store')
        self.assertTrue(AuditEntry.objects.filter(action='ssn.reveal', record__contains='entering it').exists())
        for who in (self.billing, self.support, self.agent):
            self.assertEqual(self.call(who, 'post', url, {'field': 'account', 'reason': 'just curious'}).status_code, 403, who.role)

    def test_who_sees_the_debit_details(self):
        self.debit()
        for who, sees in ((self.billing, True), (self.cpa, True), (self.owner, True), (self.support, False), (self.agent, False)):
            self.assertEqual(self.call(who, 'get', self.base()).json()['debit'] is not None, sees, who.role)

    def test_filing_with_the_debit_on_the_return_clears_the_dues(self):
        self.debit()
        self.call(self.cpa, 'post', self.base('/debit/added'))
        self.case.status = CaseStatus.VERIFIED
        self.case.save()
        self.assertEqual(self.file().status_code, 200)
        d = IrsDues.objects.get()
        self.assertEqual((d.status, d.how), ('cleared', 'IRS direct debit (on the return)'))

    def test_filing_without_it_on_the_return_leaves_the_dues_open(self):
        self.debit()
        self.case.status = CaseStatus.VERIFIED
        self.case.save()
        self.file()
        self.assertEqual(IrsDues.objects.get().status, 'open')

    def test_reusing_the_refund_account(self):
        from securedata.models import ProtectedDetails
        ProtectedDetails.objects.update_or_create(lead=self.lead, defaults=dict(bank_name='Wells Fargo', bank_routing=ROUTING, bank_account='555566667777', bank_last4='7777'))
        r = self.call(self.billing, 'put', self.base('/debit'), {'fed': 700, 'state': 0, 'same': True, 'date': FUTURE, 'via': 'Email', 'authorised': True})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual((r.json()['debit']['bank'], r.json()['debit']['last4'], r.json()['debit']['same']), ('Wells Fargo', '7777', True))
