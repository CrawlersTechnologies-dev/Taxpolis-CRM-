from django.test import override_settings
from rest_framework.test import APIClient

import xlsxio
from accounts.models import Profile, Role
from audit.models import AuditEntry
from cases import services as case_services
from cases.models import CaseStatus
from leads.models import Lead, LeadSource
from signin.tokens import issue_token
from work.models import Notification

from .models import Referral, ReferralGrant
from .refmodel import fee_offer
from .tests import BillingTestCase


class ReferralLeadsBase(BillingTestCase):
    def setUp(self):
        super().setUp()
        self.case.ref_code = 'REF2101'
        self.case.save()
        self.agent2 = Profile.objects.create(email='dev@billing.test', role=Role.CALLER, full_name='Dev S.', status='active')
        self.support = Profile.objects.create(email='sam@billing.test', role=Role.SUPPORT, full_name='Sam', status='active')
        self.source = LeadSource.objects.get(prefix='MT')

    def req(self, who, method, path, body=None):
        return getattr(APIClient(), method)(path, body or {}, format='json', HTTP_AUTHORIZATION='Bearer ' + issue_token(who)[0])

    def add(self, who, name, phone, via='WhatsApp', **extra):
        r = self.req(who, 'post', '/api/leads/referred', {'referrer': self.case.case_id, 'name': name, 'phone': phone, 'via': via, **extra})
        self.assertEqual(r.status_code, 201, r.content)
        return Lead.objects.get(lead_id=r.json()['lead_id'])


class ReferralLeadsAdminTests(ReferralLeadsBase):
    def setUp(self):
        super().setUp()
        self.case.agent = None  # the client has no agent, so friends added by Billing or Support start unassigned
        self.case.save()
        self.f1 = self.add(self.agent, 'Friend One', '4695550101', via='Phone call')
        self.f2 = self.add(self.billing, 'Friend Two', '4695550102')
        self.f3 = self.add(self.support, 'Friend Three', '4695550103', via='Email')

    def test_the_list_counts_added_by_and_who_added_what(self):
        d = self.req(self.owner, 'get', '/api/admin/referral-leads').json()
        self.assertEqual(d['kpis'], {'all': 3, 'unassigned': 2, 'cases': 0, 'week': 3})
        self.assertEqual(sorted((b['name'], b['n']) for b in d['added_by']), [('Anita K.', 1), ('Kiran B.', 1), ('Sam', 1)])
        by = {r['name']: r for r in d['rows']}
        self.assertEqual((by['Friend One']['via'], by['Friend One']['added_by'], by['Friend One']['referred_by'], by['Friend One']['agent']), ('Phone call', 'Anita K.', 'Kavita Sharma', 'Anita K.'))
        self.assertEqual((by['Friend Two']['agent'], by['Friend Three']['agent']), ('', ''))

    def test_a_friend_that_clients_added_themselves_is_not_listed_here(self):
        lead = Lead.objects.create(name='Self Signup', phone='4695550199', source=self.source)
        Referral.objects.create(lead=lead, referrer=self.case)  # no staff member: a referral link sign-up
        self.assertEqual(self.req(self.owner, 'get', '/api/admin/referral-leads').json()['kpis']['all'], 3)

    def test_search_agent_and_status_filters(self):
        get = lambda q: self.req(self.owner, 'get', '/api/admin/referral-leads?' + q).json()
        self.assertEqual([r['name'] for r in get('q=three')['rows']], ['Friend Three'])
        self.assertEqual({r['name'] for r in get('q=kavita')['rows']}, {'Friend One', 'Friend Two', 'Friend Three'})
        self.assertEqual([r['name'] for r in get('q=0102')['rows']], ['Friend Two'])  # a phone ending
        self.assertEqual(get('agent=__none')['total'], 2)
        self.assertEqual([r['name'] for r in get(f'agent={self.agent.pk}')['rows']], ['Friend One'])
        Lead.objects.filter(pk=self.f1.pk).update(status='interested')
        self.assertEqual([r['name'] for r in get('status=interested')['rows']], ['Friend One'])
        c, _ = case_services.get_or_create_case(self.f2, self.agent, '1040')
        self.assertEqual([r['name'] for r in get('status=case')['rows']], ['Friend Two'])

    def test_assign_to_one_agent_tells_the_agent_and_skips_friends_who_already_have_a_case(self):
        case_services.get_or_create_case(self.f2, self.agent, '1040')
        r = self.req(self.owner, 'post', '/api/admin/referral-leads/assign', {'lead_ids': [self.f2.lead_id, self.f3.lead_id], 'agent': self.agent2.pk})
        self.assertEqual((r.status_code, r.json()['assigned']), (200, 1))
        self.f3.refresh_from_db()
        self.assertEqual(self.f3.owner, self.agent2)
        self.assertTrue(Notification.objects.filter(recipient=self.agent2, text__contains='New lead assigned').exists())
        self.assertTrue(AuditEntry.objects.filter(action='referral_leads.assign').exists())

    def test_sharing_across_agents_evens_out_the_load(self):
        Lead.objects.filter(pk__in=[self.f2.pk, self.f3.pk]).update(owner=None)
        for i in range(3):  # Anita already holds three open leads
            Lead.objects.create(name=f'Busy {i}', phone=f'469555020{i}', source=self.source, owner=self.agent)
        r = self.req(self.owner, 'post', '/api/admin/referral-leads/assign', {'lead_ids': [self.f2.lead_id, self.f3.lead_id], 'agent': 'rr'})
        self.assertEqual(r.json()['assigned'], 2)
        self.f2.refresh_from_db(); self.f3.refresh_from_db()
        self.assertEqual({self.f2.owner, self.f3.owner}, {self.agent2})  # the agent with the fewer leads got both

    def test_bad_assignments(self):
        for body in ({'lead_ids': [], 'agent': self.agent.pk}, {'lead_ids': [self.f1.lead_id], 'agent': self.billing.pk}, {'lead_ids': [self.f1.lead_id], 'agent': 'nobody'}):
            self.assertEqual(self.req(self.owner, 'post', '/api/admin/referral-leads/assign', body).status_code, 400, body)

    def test_only_the_owner(self):
        for who in (self.agent, self.billing, self.support):
            self.assertEqual(self.req(who, 'get', '/api/admin/referral-leads').status_code, 403, who.role)
            self.assertEqual(self.req(who, 'post', '/api/admin/referral-leads/assign', {'lead_ids': [self.f1.lead_id], 'agent': self.agent.pk}).status_code, 403)
            self.assertEqual(self.req(who, 'get', '/api/admin/referral-leads/export').status_code, 403)

    def test_excel_export_is_logged_and_formulas_stay_text(self):
        Lead.objects.filter(pk=self.f1.pk).update(name='=HYPERLINK("http://evil")')
        r = self.req(self.owner, 'get', '/api/admin/referral-leads/export')
        rows = xlsxio.read_rows(r.content)
        self.assertEqual((rows[0][:3], len(rows)), (['Lead ID', 'Name', 'Mobile'], 4))
        self.assertTrue(any(x[1].startswith("'=HYPERLINK") for x in rows[1:]))
        self.assertTrue(any(x[6] == 'Kavita Sharma' for x in rows[1:]))
        self.assertTrue(AuditEntry.objects.filter(action='referral_leads.export', result='alert').exists())


@override_settings(PORTAL_URL='https://portal.example')
class MyReferralsTests(ReferralLeadsBase):
    def setUp(self):
        super().setUp()
        self.client_user = Profile.objects.create(email='kavita@example.com', role=Role.CLIENT, full_name='Kavita Sharma', status='active')

    def mine(self):
        return APIClient().get('/api/portal/referrals', HTTP_AUTHORIZATION='Bearer ' + issue_token(self.client_user, aal='aal1')[0]).json()

    def friend(self, n, status=CaseStatus.IN_PROGRESS, visa='H1B'):
        lead = Lead.objects.create(name=f'Pal {n}', email=f'pal{n}@x.com', phone=f'46955503{n:02d}', visa=visa, source=self.source, owner=self.agent)
        c, _ = case_services.get_or_create_case(lead, self.agent, '1040')
        c.status = status
        c.save()
        Referral.objects.create(lead=lead, referrer=self.case)
        return lead

    def test_code_link_offer_and_an_empty_list(self):
        d = self.mine()
        self.assertEqual((d['code'], d['link'], d['fee_back_at'], d['friend_off'], d['friends'], d['fee_refund']), ('REF2101', 'https://portal.example/?ref=REF2101', 5, 20.0, [], None))
        self.assertEqual([r['amount'] for r in d['rates']], [20.0, 40.0, 100.0])
        self.assertIn('Refer 5 friends', d['headline'])

    def test_progress_what_each_friend_earns_and_the_fee_refund(self):
        for n in range(1, 5):
            self.friend(n)
        self.friend(5, status=CaseStatus.BILLING)
        d = self.mine()
        self.assertEqual((d['successful'], d['fee_refund']), (4, None))
        self.assertEqual([(f['fee_count'], f['amount']) for f in d['friends']], [(True, 0.0)] * 5)
        self.assertEqual([f['status'] for f in d['friends']].count('Billing review'), 1)
        self.friend(6)
        self.friend(7, visa='OPT / F-1')
        d = self.mine()
        self.assertEqual((d['successful'], d['fee_refund'], d['cash_earned']), (6, 'reached', 20.0))  # the 5th friend has not paid, so friend 6 is still the 5th that counts (fee) and friend 7 is the first cash one: a student, $20
        ReferralGrant.objects.create(referrer=self.case, offer=fee_offer(), applied_by=self.billing)
        self.assertEqual(self.mine()['fee_refund'], 'refunded')

    def test_only_their_own_friends_and_no_contact_details(self):
        self.friend(1)
        other_lead = Lead.objects.create(name='Other Client', email='oc@x.com', phone='4695550777', source=self.source)
        other_case, _ = case_services.get_or_create_case(other_lead, self.agent, '1040')
        stranger = Lead.objects.create(name='Stranger Friend', email='sf@x.com', phone='4695550888', source=self.source)
        Referral.objects.create(lead=stranger, referrer=other_case)
        text = str(self.mine())
        self.assertIn('Pal 1', text)
        self.assertNotIn('Stranger', text)
        self.assertNotIn('4695550301', text)
        self.assertNotIn('pal1@x.com', text)

    def test_other_roles_are_refused(self):
        self.assertEqual(self.req(self.agent, 'get', '/api/portal/referrals').status_code, 403)
        self.assertEqual(APIClient().get('/api/portal/referrals').status_code, 401)


class ClientInviteTests(ReferralLeadsBase):
    """A client invites a friend from their portal: the friend becomes a lead with the client's agent and is credited to the client."""

    def setUp(self):
        super().setUp()
        self.client_user = Profile.objects.create(email=self.case.lead.email, role=Role.CLIENT, full_name=self.case.lead.name, status='active')

    def invite(self, **over):
        body = {'name': 'Meera Friend', 'phone': '4695550777', 'email': 'meera.friend@example.com', 'consent': True, **over}
        return APIClient().post('/api/portal/referrals/invite', body, format='json', HTTP_AUTHORIZATION='Bearer ' + issue_token(self.client_user, aal='aal1')[0])

    def test_the_friend_becomes_a_lead_with_the_clients_agent_credited_to_the_client(self):
        r = self.invite()
        self.assertEqual(r.status_code, 201, r.content)
        lead = Lead.objects.get(name='Meera Friend')
        self.assertEqual((lead.owner_id, lead.source.prefix), (self.case.agent_id, 'REF'))
        ref = Referral.objects.get(lead=lead)
        self.assertEqual((ref.referrer_id, ref.via, ref.added_by_id), (self.case.pk, 'Client invite', None))
        self.assertTrue(Notification.objects.filter(recipient=self.case.agent, text__contains='invited a friend').exists())
        self.assertTrue(AuditEntry.objects.filter(action='portal.invite').exists())

    def test_the_friend_must_have_agreed_and_the_details_must_be_right(self):
        self.assertEqual(self.invite(consent=False).status_code, 400)
        self.assertEqual(self.invite(phone='123').status_code, 400)
        self.assertEqual(self.invite(name='A').status_code, 400)
        self.assertEqual(self.invite(phone=self.case.lead.phone).status_code, 400)  # not their own number
        self.assertFalse(Lead.objects.filter(name='Meera Friend').exists())

    def test_a_known_person_is_not_added_twice_and_the_reply_does_not_say_who(self):
        self.assertEqual(self.invite().status_code, 201)
        r = self.invite(name='Same Person')
        self.assertEqual(r.status_code, 409)
        self.assertNotIn('MT-', str(r.json()))
        self.assertEqual(Referral.objects.filter(referrer=self.case).count(), 1)

    def test_only_a_few_a_day_and_only_clients(self):
        for i in range(5):
            self.assertEqual(self.invite(name=f'Friend {i} Name', phone=f'469555080{i}', email=f'f{i}@example.com').status_code, 201)
        self.assertEqual(self.invite(name='Sixth Friend', phone='4695550899', email='f6@example.com').status_code, 429)
        r = APIClient().post('/api/portal/referrals/invite', {'name': 'Staff Try', 'phone': '4695550998', 'consent': True}, format='json', HTTP_AUTHORIZATION='Bearer ' + issue_token(self.agent)[0])
        self.assertEqual(r.status_code, 403)
