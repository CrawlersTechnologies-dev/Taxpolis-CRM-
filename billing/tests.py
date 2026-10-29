from decimal import Decimal

from rest_framework.test import APITestCase

from accounts.models import Profile, Role
from audit.models import AuditEntry
from cases import services as case_services
from cases.models import Case, CaseStatus
from leads.models import Lead, LeadSource
from signin.tokens import issue_token
from work.models import Notification, Task


class BillingTestCase(APITestCase):
    def setUp(self):
        mk = lambda e, r, n: Profile.objects.create(email=e, role=r, full_name=n, status='active')
        self.owner = mk('owner@billing.test', Role.OWNER, 'Boss')
        self.billing = mk('kiran@billing.test', Role.BILLING, 'Kiran B.')
        self.agent = mk('anita@billing.test', Role.CALLER, 'Anita K.')
        self.cpa = mk('meera@billing.test', Role.CPA, 'Meera Rao')
        self.cpa2 = mk('suresh@billing.test', Role.CPA, 'Suresh Iyer')
        source = LeadSource.objects.filter(prefix='MT').first() or LeadSource.objects.create(name='Meta Ads', prefix='MT', next_number=1000)
        self.lead = Lead.objects.create(lead_id='MT-1500', name='Kavita Sharma', email='kavita@example.com', phone='2145550200',
                                        source=source, owner=self.agent, created_by=self.owner)
        self.case, _ = case_services.get_or_create_case(self.lead, self.agent, '1040 + State')
        case_services.submit_quotation(self.case, [{'svc': 'Federal 1040', 'amt': 150}, {'svc': 'State return', 'amt': 50}], 'ok', self.cpa)
        self.case.refresh_from_db()

    def call(self, who, path, body=None):
        return self.client.post(f'/api/cases/{self.case.case_id}/{path}', body or {}, format='json',
                                HTTP_AUTHORIZATION='Bearer ' + issue_token(who)[0])

    def invoice(self, discount=0, who=None):
        return self.call(who or self.billing, 'invoice', {'discount': discount, 'channel': 'Email + portal'})


class InvoiceTests(BillingTestCase):
    def test_billing_sends_invoice_with_discount(self):
        r = self.invoice(20)
        self.assertEqual(r.status_code, 200, r.content)
        inv = r.json()['invoice']
        self.assertEqual((inv['id'], inv['discount'], inv['payments']), ('INV-7001', 20.0, []))
        self.case.refresh_from_db()
        self.assertEqual(self.case.status, CaseStatus.INVOICED)
        self.assertEqual(self.case.invoice.total, Decimal('180.00'))
        self.assertTrue(AuditEntry.objects.filter(action='billing.invoice').exists())
        self.assertFalse(Task.objects.filter(lead=self.lead, role=Role.BILLING, done=False).exists())

    def test_only_billing_and_owner_and_only_at_the_right_stage(self):
        self.assertEqual(self.invoice(0, self.agent).status_code, 403)
        self.assertEqual(self.invoice(0, self.cpa).status_code, 403)
        self.assertEqual(self.invoice(200).status_code, 400)  # discount must be below the fee
        self.assertEqual(self.invoice(-5).status_code, 400)
        self.assertEqual(self.invoice('abc').status_code, 400)
        self.assertEqual(self.invoice(0, self.owner).status_code, 200)
        self.assertEqual(self.invoice(0).status_code, 400)  # already invoiced


class PaymentTests(BillingTestCase):
    def test_partial_then_full_payment_moves_the_case(self):
        self.invoice(20)
        r = self.call(self.billing, 'payments', {'amount': 80, 'method': 'Zelle'})
        self.assertEqual(r.status_code, 200, r.content)
        self.case.refresh_from_db()
        self.assertEqual(self.case.status, CaseStatus.INVOICED)
        self.assertEqual(self.call(self.billing, 'payments', {'amount': 200, 'method': 'Zelle'}).status_code, 400)  # over the balance
        self.assertEqual(self.call(self.billing, 'payments', {'amount': 0, 'method': 'Zelle'}).status_code, 400)
        self.assertEqual(self.call(self.billing, 'payments', {'amount': 10, 'method': 'Bitcoin'}).status_code, 400)
        self.assertEqual(self.call(self.agent, 'payments', {'amount': 100, 'method': 'Zelle'}).status_code, 403)
        r = self.call(self.billing, 'payments', {'amount': 100, 'method': 'Wise'})
        self.case.refresh_from_db()
        self.assertEqual(self.case.status, CaseStatus.PAID)
        self.assertEqual([p['amt'] for p in r.json()['invoice']['payments']], [80.0, 100.0])
        self.assertTrue(Task.objects.filter(lead=self.lead, role=Role.BILLING, done=False).exists())
        self.assertEqual(self.call(self.billing, 'payments', {'amount': 1, 'method': 'Zelle'}).status_code, 400)  # nothing left

    def test_reminder_counts_and_is_audited(self):
        self.assertEqual(self.call(self.billing, 'invoice/remind').status_code, 400)  # no invoice yet
        self.invoice()
        r = self.call(self.billing, 'invoice/remind')
        self.assertEqual(r.json()['invoice']['reminders'], 1)
        self.assertTrue(AuditEntry.objects.filter(action='billing.remind').exists())


class ConfirmPaymentTests(BillingTestCase):
    def pay_in_full(self):
        self.invoice()
        self.call(self.billing, 'payments', {'amount': 200, 'method': 'Bank transfer'})

    def test_confirm_assigns_the_filing_cpa(self):
        self.pay_in_full()
        self.assertEqual(self.call(self.billing, 'confirm-payment', {'cpa': self.billing.id}).status_code, 400)  # not a CPA
        r = self.call(self.billing, 'confirm-payment', {'cpa': self.cpa2.id})
        self.assertEqual(r.status_code, 200, r.content)
        self.case.refresh_from_db()
        self.assertEqual((self.case.status, self.case.exec_cpa), (CaseStatus.IN_PROGRESS, self.cpa2))
        self.assertTrue(Notification.objects.filter(recipient=self.cpa2, text__contains='Payment confirmed').exists())
        self.assertTrue(Task.objects.filter(assignee=self.cpa2, lead=self.lead, done=False).exists())
        self.assertEqual(self.call(self.billing, 'confirm-payment', {'cpa': self.cpa2.id}).status_code, 400)

    def test_cannot_confirm_before_payment(self):
        self.invoice()
        self.assertEqual(self.call(self.billing, 'confirm-payment', {'cpa': self.cpa.id}).status_code, 400)
