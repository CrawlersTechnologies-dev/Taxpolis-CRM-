from messaging.testutil import give_mailboxes
from datetime import timedelta

from django.utils import timezone
from decimal import Decimal
from unittest import mock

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


class EmailAndPortalTests(BillingTestCase):
    def setUp(self):
        super().setUp()
        give_mailboxes(self)  # client emails go only from the sender's own mailbox

    def test_invoice_and_reminder_are_emailed_to_the_client(self):
        from django.core import mail
        self.invoice(20)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['kavita@example.com'])
        self.assertIn('$180.00', mail.outbox[0].body)
        self.assertIn('emailed to the client', self.case.history.order_by('-at', '-id').first().text)
        r = self.call(self.billing, 'invoice/remind')
        self.assertTrue(r.json()['email_sent'])
        self.assertEqual(len(mail.outbox), 2)

    def test_whatsapp_channel_sends_no_email(self):
        from django.core import mail
        r = self.call(self.billing, 'invoice', {'discount': 0, 'channel': 'WhatsApp + portal'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(mail.outbox), 0)
        self.assertNotIn('email_sent', r.json())

    def test_a_failed_email_keeps_the_invoice_and_says_so(self):
        with mock.patch('billing.services.mailer.staff_mail', side_effect=OSError('smtp down')):
            r = self.invoice(0)
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.json()['email_sent'])
        self.case.refresh_from_db()
        self.assertEqual(self.case.status, CaseStatus.INVOICED)
        self.assertIn('could not be sent', self.case.history.order_by('-at', '-id').first().text)

    def test_client_sees_only_their_own_invoice_in_the_portal(self):
        self.invoice(20)
        self.call(self.billing, 'payments', {'amount': 80, 'method': 'Zelle'})
        client = Profile.objects.create(email='kavita@example.com', role=Role.CLIENT, full_name='Kavita Sharma', status='active')
        other = Profile.objects.create(email='someone@else.test', role=Role.CLIENT, full_name='Someone Else', status='active')
        get = lambda who: self.client.get('/api/portal/case', HTTP_AUTHORIZATION='Bearer ' + issue_token(who, aal='aal1', amr=['email_otp'])[0]).json()
        inv = get(client)['cases'][0]['invoice']
        self.assertEqual((inv['number'], inv['total'], inv['paid'], inv['balance'], inv['settled']), ('INV-7001', 180.0, 80.0, 100.0, False))
        self.assertEqual([l['svc'] for l in inv['lines']], ['Federal 1040', 'State return'])
        self.assertEqual(get(other)['cases'], [])


import hashlib
import hmac
import json
import time

from django.test import override_settings

from billing import stripe
from billing.models import Payment


def signed(body, secret='whsec_test', stamp=None):
    stamp = str(stamp or int(time.time()))
    sig = hmac.new(secret.encode(), f'{stamp}.'.encode() + body, hashlib.sha256).hexdigest()
    return f't={stamp},v1={sig},v0=junk'


def event(number, amount_cents, session='cs_test_1', status='paid', kind='checkout.session.completed'):
    return json.dumps({'type': kind, 'data': {'object': {'id': session, 'payment_status': status, 'amount_total': amount_cents,
                                                         'metadata': {'invoice': number}, 'client_reference_id': number}}}).encode()


@override_settings(STRIPE_SECRET_KEY='sk_test_x', STRIPE_WEBHOOK_SECRET='whsec_test')
class CardPaymentTests(BillingTestCase):
    def hook(self, body, header=None):
        return self.client.post('/api/billing/stripe/webhook', body, content_type='application/json',
                                HTTP_STRIPE_SIGNATURE=header if header is not None else signed(body))

    def test_signature_rules(self):
        body = b'{}'
        self.assertTrue(stripe.verify_signature(body, signed(body), 'whsec_test'))
        self.assertFalse(stripe.verify_signature(body, signed(body, secret='other'), 'whsec_test'))
        self.assertFalse(stripe.verify_signature(b'{"x":1}', signed(body), 'whsec_test'))  # body was changed
        self.assertFalse(stripe.verify_signature(body, signed(body, stamp=int(time.time()) - 3600), 'whsec_test'))  # too old
        self.assertFalse(stripe.verify_signature(body, 'garbage', 'whsec_test'))
        self.assertFalse(stripe.verify_signature(body, signed(body), ''))

    def test_paid_notice_records_the_payment_once_and_moves_the_case(self):
        self.invoice(20)
        body = event('INV-7001', 18000)
        self.assertEqual(self.hook(body).status_code, 200)
        self.assertEqual(self.hook(body).status_code, 200)  # Stripe may send it twice
        pays = Payment.objects.all()
        self.assertEqual([(p.amount, p.method, p.by) for p in pays], [(Decimal('180.00'), 'Card (Stripe)', None)])
        self.case.refresh_from_db()
        self.assertEqual(self.case.status, CaseStatus.PAID)
        self.assertTrue(AuditEntry.objects.filter(action='billing.card_payment', user_label='Stripe', result='ok').exists())

    def test_bad_signature_or_unpaid_or_wrong_amount_changes_nothing(self):
        self.invoice(0)
        body = event('INV-7001', 20000)
        self.assertEqual(self.hook(body, signed(body, secret='nope')).status_code, 400)
        self.assertEqual(self.hook(body, '').status_code, 400)
        self.hook(event('INV-7001', 20000, status='unpaid'))
        self.hook(event('INV-7001', 99900, session='cs_big'))  # more than is owed: left for a person
        self.hook(event('INV-9999', 100, session='cs_none'))
        self.assertEqual(Payment.objects.count(), 0)
        self.assertTrue(AuditEntry.objects.filter(action='billing.card_payment', result='alert').exists())
        self.case.refresh_from_db()
        self.assertEqual(self.case.status, CaseStatus.INVOICED)

    def test_webhook_refuses_everything_when_no_secret_is_set(self):
        self.invoice(0)
        body = event('INV-7001', 20000)
        with override_settings(STRIPE_WEBHOOK_SECRET=''):
            self.assertEqual(self.hook(body, signed(body, secret='')).status_code, 400)
        self.assertEqual(Payment.objects.count(), 0)

    def test_only_the_invoice_owner_can_start_a_card_payment(self):
        self.invoice(0)
        mk = lambda e: Profile.objects.create(email=e, role=Role.CLIENT, full_name='C', status='active')
        owner, other = mk('kavita@example.com'), mk('other@else.test')
        post = lambda who: self.client.post('/api/portal/invoice/pay', {'case': self.case.case_id}, format='json',
                                            HTTP_AUTHORIZATION='Bearer ' + issue_token(who, aal='aal1', amr=['email_otp'])[0])
        with mock.patch('billing.stripe.create_checkout', return_value=('cs_1', 'https://checkout.stripe.com/c/pay/cs_1')) as made:
            self.assertEqual(post(other).status_code, 400)  # not their case
            self.assertEqual(post(self.billing).status_code, 403)  # staff cannot use the client route
            r = post(owner)
        self.assertEqual((r.status_code, r.json()['url']), (200, 'https://checkout.stripe.com/c/pay/cs_1'))
        self.assertEqual(made.call_count, 1)
        self.assertTrue(AuditEntry.objects.filter(action='billing.pay_start').exists())

    def test_portal_shows_pay_now_only_when_switched_on_and_owed(self):
        self.invoice(0)
        client = Profile.objects.create(email='kavita@example.com', role=Role.CLIENT, full_name='K', status='active')
        get = lambda: self.client.get('/api/portal/case', HTTP_AUTHORIZATION='Bearer ' + issue_token(client, aal='aal1', amr=['email_otp'])[0]).json()['cases'][0]['invoice']['can_pay']
        self.assertTrue(get())
        with override_settings(STRIPE_SECRET_KEY=''):
            self.assertFalse(get())

    def test_checkout_request_is_built_from_the_balance_and_never_exposes_the_key(self):
        self.invoice(20)
        self.call(self.billing, 'payments', {'amount': 80, 'method': 'Zelle'})
        seen = {}

        class Res:
            def __enter__(s): return s
            def __exit__(s, *a): return False
            def read(s): return b'{"id": "cs_test_9", "url": "https://checkout.stripe.com/c/pay/cs_test_9"}'

        def fake(req, timeout=0):
            seen['body'], seen['auth'], seen['url'] = req.data.decode(), req.headers['Authorization'], req.full_url
            return Res()

        self.case.refresh_from_db()
        with mock.patch('urllib.request.urlopen', fake):
            sid, url = stripe.create_checkout(self.case.invoice)
        self.assertEqual((sid, seen['url']), ('cs_test_9', 'https://api.stripe.com/v1/checkout/sessions'))
        self.assertIn('unit_amount%5D=10000', seen['body'])  # $100.00 still owed, in cents
        self.assertIn('customer_email=kavita%40example.com', seen['body'])
        self.assertNotIn('sk_test_x', seen['body'])


from billing.models import Referral


class ReferralTests(BillingTestCase):
    def setUp(self):
        super().setUp()
        self.case.ref_code = 'REF2101'
        self.case.save()
        source = LeadSource.objects.get(prefix='MT')
        self.friend = Lead.objects.create(lead_id='MT-1501', name='Rohit Friend', email='rohit@example.com', phone='2145550201',
                                          source=source, owner=self.agent, created_by=self.owner)
        self.friend_case, _ = case_services.get_or_create_case(self.friend, self.agent, '1040')
        give_mailboxes(self)  # client emails go only from the sender's own mailbox

    def req(self, who, method, path, body=None):
        return getattr(self.client, method)(path, body or {}, format='json', HTTP_AUTHORIZATION='Bearer ' + issue_token(who)[0])

    def refer(self, who=None, code='ref2101'):
        return self.req(who or self.agent, 'post', f'/api/leads/{self.friend.lead_id}/referral', {'code': code})

    def confirm_friend(self):
        self.friend_case.status = CaseStatus.IN_PROGRESS
        self.friend_case.save()

    def test_agent_records_the_referrer_by_code(self):
        r = self.refer()
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['referrer']['name'], 'Kavita Sharma')
        self.assertEqual(self.refer(code='NOPE').status_code, 400)
        self.assertEqual(self.req(self.agent, 'post', f'/api/leads/{self.lead.lead_id}/referral', {'code': 'REF2101'}).status_code, 400)  # self-referral
        self.assertEqual(self.refer(self.cpa).status_code, 404)
        self.assertTrue(AuditEntry.objects.filter(action='billing.referral_set').exists())

    def test_reward_moves_pending_earned_paid_and_is_frozen_once_paid(self):
        self.refer()
        get = lambda: self.req(self.billing, 'get', '/api/billing/referrals').json()
        d = get()
        self.assertEqual((d['rows'][0]['state'], d['totals']['pending']), ('pending', 0.0))  # one of the first five: the fee refund, no cash
        self.confirm_friend()
        d = get()
        self.assertEqual((d['rows'][0]['state'], d['totals']['earned'], d['by_referrer'][0]['successful']), ('earned', 0.0, 1))
        # make it a cash friend: five others came before
        from django.core import mail
        from leads.models import Lead as L
        for n in range(5):
            l = L.objects.create(lead_id=f'MT-16{n:02d}', name=f'Early {n}', email=f'early{n}@example.com', phone=f'21455504{n:02d}', source=self.friend.source, owner=self.agent, created_by=self.owner)
            c, _ = case_services.get_or_create_case(l, self.agent, '1040')
            c.status = CaseStatus.IN_PROGRESS
            c.save()
            Referral.objects.create(lead=l, referrer=self.case)
        Referral.objects.filter(lead=self.friend).update(created_at=timezone.now() + timedelta(days=1))
        self.friend_case.status_since = timezone.now() + timedelta(days=1)
        self.friend_case.save()
        d = get()
        self.assertEqual([x['amount'] for x in d['rows'] if x['name'] == 'Rohit Friend'], [40.0])
        r = self.req(self.billing, 'post', '/api/billing/referrals/pay', {'referrer': self.case.case_id})
        self.assertEqual((r.status_code, r.json()['paid'], r.json()['notified']), (200, 40.0, True))
        self.assertEqual(mail.outbox[-1].to, ['kavita@example.com'])
        self.assertEqual(self.req(self.billing, 'post', '/api/billing/referrals/pay', {'referrer': self.case.case_id}).status_code, 400)  # nothing left
        self.req(self.owner, 'put', '/api/admin/referral-rules/model', {'fee_back_at': 5, 'rates': {'student': 1, 'pro': 75, 'biz': 1}})
        d = get()
        self.assertEqual([(x['state'], x['amount']) for x in d['rows'] if x['name'] == 'Rohit Friend'], [('paid', 40.0)])  # the paid reward keeps its amount
        self.assertEqual(self.refer(self.billing).status_code, 400)  # cannot swap the referrer after paying

    def test_not_interested_lead_is_not_eligible(self):
        self.refer()
        self.friend.status = 'not_interested'
        self.friend.save()
        self.assertEqual(self.req(self.billing, 'get', '/api/billing/referrals').json()['rows'][0]['state'], 'not_eligible')

    def test_only_billing_and_owner_see_payouts_or_change_the_rule(self):
        for who in (self.agent, self.cpa):
            self.assertEqual(self.req(who, 'get', '/api/billing/referrals').status_code, 403)
            self.assertEqual(self.req(who, 'put', '/api/billing/referrals', {'commission': 1}).status_code, 403)
            self.assertEqual(self.req(who, 'post', '/api/billing/referrals/pay', {'referrer': 'TX-1'}).status_code, 403)
        self.assertEqual(self.req(self.billing, 'put', '/api/billing/referrals', {'commission': -5}).status_code, 400)
        self.assertEqual(self.req(self.billing, 'put', '/api/billing/referrals', {'commission': 'abc'}).status_code, 400)
        r = self.req(self.owner, 'put', '/api/billing/referrals', {'commission': 12}).json()
        self.assertEqual((r['commission'], r['trigger'], r['fee_back_at']), (12.0, 'pay', 5))


class DialerTests(BillingTestCase):
    def get(self, who, qs=''):
        return self.client.get('/api/billing/dialer' + qs, HTTP_AUTHORIZATION='Bearer ' + issue_token(who)[0])

    def log(self, who, **body):
        body.setdefault('case', self.case.case_id)
        return self.client.post('/api/billing/dialer', body, format='json', HTTP_AUTHORIZATION='Bearer ' + issue_token(who)[0])

    def test_queue_lists_estimate_then_payment_cases_with_reasons(self):
        d = self.get(self.billing).json()
        self.assertEqual([(r['case_id'], r['status']) for r in d['queue']], [(self.case.case_id, 'billing')])
        self.assertEqual(d['queue'][0]['fee'], 200.0)
        self.assertTrue(d['queue'][0]['why'].startswith('Discuss the estimate'))
        self.invoice(20)
        d = self.get(self.billing, '?set=pay').json()
        self.assertEqual((d['queue'][0]['why'], d['queue'][0]['balance']), ('Payment pending $180.00', 180.0))
        self.assertEqual(self.get(self.billing, '?set=est').json()['queue'], [])
        self.assertEqual(d['counts'], {'all': 1, 'est': 0, 'pay': 1, 'bank': 1})

    def test_clients_who_refused_calls_or_are_dnc_never_appear(self):
        self.lead.consent_call = False
        self.lead.save()
        self.assertEqual(self.get(self.billing).json()['queue'], [])
        self.lead.consent_call, self.lead.status = True, 'dnc'
        self.lead.save()
        self.assertEqual(self.get(self.billing).json()['queue'], [])

    def test_paid_case_with_bank_details_on_file_leaves_the_all_list(self):
        from securedata.models import ProtectedDetails
        self.invoice()
        self.call(self.billing, 'payments', {'amount': 200, 'method': 'Zelle'})
        self.assertEqual(len(self.get(self.billing).json()['queue']), 1)  # paid, bank details missing
        ProtectedDetails.objects.create(lead=self.lead, bank_name='Sample Bank', bank_last4='1234')
        self.assertEqual(self.get(self.billing).json()['queue'], [])

    def test_logging_a_call_goes_to_the_back_of_the_queue_and_into_history_and_audit(self):
        other_lead = Lead.objects.create(lead_id='MT-1600', name='Second Client', email='second@example.com', phone='2145550300',
                                         source=self.lead.source, owner=self.agent, created_by=self.owner)
        second, _ = case_services.get_or_create_case(other_lead, self.agent, '1040')
        case_services.submit_quotation(second, [{'svc': 'Federal 1040', 'amt': 100}], '', self.cpa)
        first_in_line = self.get(self.billing).json()['queue'][0]['case_id']
        r = self.log(self.billing, case=first_in_line, outcome='Call back later', notes='Busy until 6', duration=75)
        self.assertEqual(r.status_code, 200, r.content)
        q = self.get(self.billing).json()['queue']
        self.assertNotEqual(q[0]['case_id'], first_in_line)
        self.assertEqual(q[-1]['last_call']['outcome'], 'Call back later')
        self.assertTrue(Case.objects.get(case_id=first_in_line).history.filter(kind='call', text__contains='Call back later').exists())
        self.assertTrue(AuditEntry.objects.filter(action='billing.call').exists())

    def test_only_billing_and_owner_and_valid_outcomes(self):
        for who in (self.agent, self.cpa):
            self.assertEqual(self.get(who).status_code, 403)
            self.assertEqual(self.log(who, outcome='No answer').status_code, 403)
        self.assertEqual(self.log(self.billing, outcome='Made up').status_code, 400)
        self.assertEqual(self.log(self.billing, outcome='No answer', duration='abc').status_code, 200)
        self.assertEqual(self.get(self.owner).status_code, 200)
