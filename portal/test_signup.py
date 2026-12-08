import re

from django.core import mail
from django.core.cache import cache
from rest_framework.test import APIClient, APITestCase

import xlsxio
from accounts.models import Profile, Role
from audit.models import AuditEntry
from billing.models import Referral
from cases.models import Case
from leads.models import Lead, LeadSource
from signin.models import AuthEvent
from signin.tokens import issue_token
from work.models import Notification

from .models import Signup, SignupRequest

FORM = {'name': 'Aditi Rao', 'email': 'aditi@example.com', 'country': 'US', 'phone': '469 555 0131', 'visa': 'H1B', 'state': 'Texas', 'terms': True, 'consent': True}


class SignupBase(APITestCase):
    def setUp(self):
        cache.clear()
        self.public = APIClient()
        mk = lambda e, r, n: Profile.objects.create(email=e, role=r, full_name=n, status='active')
        self.owner = mk('boss@firm.test', Role.OWNER, 'Boss')
        self.agent = mk('anita@firm.test', Role.CALLER, 'Anita K.')
        self.agent2 = mk('dev@firm.test', Role.CALLER, 'Dev S.')
        self.billing = mk('bill@firm.test', Role.BILLING, 'Bill')

    def ask(self, **over):
        return self.public.post('/api/portal/signup/request', {**FORM, **over}, format='json')

    def code(self):
        return re.search(r'code is (\d{6})', mail.outbox[-1].body).group(1)

    def verify(self, email='aditi@example.com', code=None):
        return self.public.post('/api/portal/signup/verify', {'email': email, 'code': code or self.code()}, format='json')

    def call(self, who, method, path, body=None):
        return getattr(APIClient(), method)(path, body or {}, format='json', HTTP_AUTHORIZATION='Bearer ' + issue_token(who)[0])


class SignupFlowTests(SignupBase):
    def test_a_new_client_signs_up_with_an_emailed_code(self):
        r = self.ask()
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(Lead.objects.count(), 0)  # nothing exists until the code is entered
        r = self.verify()
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['role'], 'client')
        lead = Lead.objects.get()
        self.assertEqual((lead.name, lead.email, lead.phone, lead.visa, lead.source.prefix, lead.owner), ('Aditi Rao', 'aditi@example.com', '+1 4695550131', 'H1B', 'PS', None))
        self.assertTrue(lead.lead_id.startswith('PS-'))
        self.assertTrue(lead.consent_call and lead.consent_whatsapp and lead.consent_sms)
        s = Signup.objects.get()
        self.assertEqual((s.country, s.consent, s.seen, s.terms_version != ''), ('US', True, False, True))
        self.assertTrue(Profile.objects.filter(email='aditi@example.com', role=Role.CLIENT).exists())

    def test_the_new_client_can_use_the_token_and_sign_in_again_later(self):
        token = self.verify(code=(self.ask(), self.code())[1]).json()['token']
        me = APIClient().get('/api/portal/case', HTTP_AUTHORIZATION='Bearer ' + token)
        self.assertEqual(me.status_code, 200, me.content)
        self.assertEqual((me.json()['cases'], me.json()['name']), ([], 'Aditi Rao'))  # no case yet
        mail.outbox.clear()
        AuthEvent.objects.all().delete()
        self.public.post('/api/portal/auth/request', {'email': 'aditi@example.com'}, format='json')
        self.assertEqual(len(mail.outbox), 1)  # a sign-up (no case yet) can ask for a normal sign-in code

    def test_no_consent_is_recorded_as_no_consent(self):
        self.ask(consent=False)
        self.verify()
        lead = Lead.objects.get()
        self.assertFalse(lead.consent_call or lead.consent_whatsapp or lead.consent_sms)
        self.assertFalse(Signup.objects.get().consent)

    def test_wrong_and_locked_codes(self):
        self.ask()
        real = self.code()
        wrong = '000000' if real != '000000' else '111111'
        r = self.verify(code=wrong)
        self.assertEqual((r.status_code, r.json()['tries_left']), (400, 4))
        for _ in range(4):
            r = self.verify(code=wrong)
        self.assertEqual(r.status_code, 429)
        self.assertEqual(self.verify(code=real).status_code, 429)  # locked, even with the right code
        self.assertEqual(Lead.objects.count(), 0)

    def test_a_code_works_once_and_a_new_request_replaces_the_old(self):
        self.ask()
        first = self.code()
        SignupRequest.objects.update(created_at=SignupRequest.objects.first().created_at)
        AuthEvent.objects.all().delete()  # skip the one-a-minute wait
        self.ask()
        second = self.code()
        if first != second:
            self.assertEqual(self.verify(code=first).status_code, 400)
        self.assertEqual(self.verify(code=second).status_code, 200)
        self.assertEqual(self.verify(code=second).status_code, 400)
        self.assertEqual(Lead.objects.count(), 1)

    def test_form_problems_are_explained(self):
        for over, field in (({'name': 'A'}, 'name'), ({'email': 'nope'}, 'email'), ({'country': 'FR'}, 'country'), ({'phone': '123'}, 'phone'), ({'visa': 'Tourist'}, 'visa'), ({'terms': False}, 'terms')):
            r = self.ask(**over)
            self.assertEqual((r.status_code, r.json()['field']), (400, field), over)
        self.assertEqual(len(mail.outbox), 0)

    def test_indian_numbers_and_a_pasted_country_code(self):
        self.ask(country='IN', phone='+91 98450 11223')
        self.verify()
        self.assertEqual(Lead.objects.get().phone, '+91 9845011223')

    def test_asking_never_reveals_who_is_already_a_client_or_staff(self):
        lead = Lead.objects.create(name='Old Client', email='old@example.com', phone='2145550111', source=LeadSource.objects.get(prefix='MT'))
        Case.objects.create(case_id='TX-9900', lead=lead, status='paid')
        same = self.ask(email='old@example.com').json()
        self.assertEqual(self.ask(email='boss@firm.test').json(), same)
        self.assertEqual(self.ask(email='new@example.com').json(), same)
        subjects = [m.subject for m in mail.outbox]
        self.assertIn('Your Taxpolis sign-in code', subjects)  # the existing client got a normal sign-in code
        self.assertEqual(len([m for m in mail.outbox if m.to == ['boss@firm.test']]), 0)  # staff: nothing
        self.assertFalse(SignupRequest.objects.filter(email__in=['old@example.com', 'boss@firm.test']).exists())

    def test_a_lead_already_on_file_is_adopted_not_duplicated(self):
        lead = Lead.objects.create(name='Aditi R', email='aditi@example.com', phone='9999999999', source=LeadSource.objects.get(prefix='MT'), owner=self.agent)
        self.ask()
        self.verify()
        self.assertEqual(Lead.objects.count(), 1)
        self.assertEqual(Signup.objects.get().lead, lead)
        self.assertFalse(Signup.objects.get().new_lead)
        lead.refresh_from_db()
        self.assertEqual(lead.owner, self.agent)  # keeps their agent

    def test_the_same_phone_as_another_lead_is_flagged_for_the_agent(self):
        Lead.objects.create(name='Other Person', email='other@x.com', phone='+1 469 555 0131', source=LeadSource.objects.get(prefix='MT'))
        self.ask()
        self.verify()
        lead = Lead.objects.get(email='aditi@example.com')
        self.assertTrue(lead.events.filter(text__contains='same phone number as').exists())

    def test_a_referral_code_credits_the_client_who_gave_it(self):
        rl = Lead.objects.create(name='Ravi Kumar', email='ravi@example.com', phone='2145550177', source=LeadSource.objects.get(prefix='MT'))
        Case.objects.create(case_id='TX-9901', lead=rl, ref_code='REF9901', status='paid')
        self.ask(ref='ref9901')
        self.verify()
        self.assertEqual(Referral.objects.get().referrer.case_id, 'TX-9901')
        self.assertEqual(Signup.objects.get().ref_code, 'ref9901')
        self.ask(ref='NOPE', email='b@example.com')
        self.verify(email='b@example.com')
        self.assertEqual(Referral.objects.count(), 1)  # an unknown code is ignored

    def test_throttling(self):
        for i in range(21):
            r = self.ask(email=f'x{i}@example.com')
        self.assertEqual(r.status_code, 429)


class AdminSignupsTests(SignupBase):
    def setUp(self):
        super().setUp()
        for i, e in enumerate(('aditi@example.com', 'karthik@example.com', 'meera@example.com')):
            AuthEvent.objects.all().delete()
            self.ask(email=e, name=f'Client {i}', phone=f'469 555 01{i:02d}')
            self.verify(email=e)

    def get(self, **q):
        return self.call(self.owner, 'get', '/api/admin/signups?' + '&'.join(f'{k}={v}' for k, v in q.items()))

    def test_only_the_owner(self):
        for who in (self.agent, self.billing):
            self.assertEqual(self.call(who, 'get', '/api/admin/signups').status_code, 403, who.role)
            self.assertEqual(self.call(who, 'post', '/api/admin/signups/assign', {'lead_ids': ['PS-1000'], 'agent': self.agent.pk}).status_code, 403)
            self.assertEqual(self.call(who, 'get', '/api/admin/signups/export').status_code, 403)

    def test_list_counts_and_filters(self):
        d = self.get().json()
        self.assertEqual((d['total'], d['kpis']['all'], d['kpis']['unseen'], d['kpis']['unassigned'], d['counts']['unas']), (3, 3, 3, 3, 3))
        self.assertEqual(self.get(q='karthik').json()['total'], 1)
        self.assertEqual(self.get(stage='case').json()['total'], 0)
        self.assertEqual(self.get(src='ref').json()['total'], 0)
        r = d['rows'][0]
        self.assertEqual((r['stage'], r['agent'], r['seen']), ('unas', '', False))

    def test_assigning_moves_them_out_of_unassigned_and_tells_the_agent(self):
        ids = [r['lead_id'] for r in self.get().json()['rows']][:2]
        r = self.call(self.owner, 'post', '/api/admin/signups/assign', {'lead_ids': ids, 'agent': self.agent.pk})
        self.assertEqual((r.status_code, r.json()['assigned']), (200, 2))
        d = self.get().json()
        self.assertEqual((d['counts']['unas'], d['counts']['nocontact'], d['kpis']['unseen']), (1, 2, 1))
        self.assertTrue(Notification.objects.filter(recipient=self.agent, text__contains='New lead assigned').exists())
        self.assertTrue(AuditEntry.objects.filter(action='signup.assign').exists())
        self.assertEqual(self.call(self.owner, 'post', '/api/admin/signups/assign', {'lead_ids': ids, 'agent': self.billing.pk}).status_code, 400)  # not an agent
        self.assertEqual(self.call(self.owner, 'post', '/api/admin/signups/assign', {'lead_ids': [], 'agent': self.agent.pk}).status_code, 400)

    def test_leads_that_are_not_sign_ups_cannot_be_assigned_here(self):
        plain = Lead.objects.create(name='Plain', phone='2145550999', source=LeadSource.objects.get(prefix='MT'))
        r = self.call(self.owner, 'post', '/api/admin/signups/assign', {'lead_ids': [plain.lead_id], 'agent': self.agent.pk})
        self.assertEqual(r.json()['assigned'], 0)
        plain.refresh_from_db()
        self.assertIsNone(plain.owner)

    def test_marking_seen_and_the_sidebar_badge(self):
        badge = lambda: self.call(self.owner, 'get', '/api/work/badges').json().get('signups')
        self.assertEqual(badge(), [3, 'red'])
        lid = self.get().json()['rows'][0]['lead_id']
        self.assertEqual(self.call(self.owner, 'post', f'/api/admin/signups/{lid}/seen').status_code, 200)
        self.assertEqual(badge(), [2, 'red'])

    def test_cards_count_every_sign_up_whatever_the_filters(self):
        k = self.get(q='karthik', period='1').json()['kpis']
        self.assertEqual((k['today'], k['week'], k['unassigned'], k['nocontact'], k['started'], k['started_pct'], k['referred'], k['unseen']), (3, 3, 3, 0, 0, 0, 0, 3))
        r = self.get().json()['rows'][0]
        self.assertTrue(r['verified'] and r['can_assign'])

    def test_share_across_agents_gives_each_agent_a_fair_part(self):
        ids = [r['lead_id'] for r in self.get().json()['rows']]
        r = self.call(self.owner, 'post', '/api/admin/signups/assign', {'lead_ids': ids, 'agent': 'share'})
        self.assertEqual(r.json()['assigned'], 3)
        owners = sorted(Lead.objects.filter(lead_id__in=ids).values_list('owner__full_name', flat=True))
        self.assertEqual(owners, ['Anita K.', 'Anita K.', 'Dev S.'])
        self.assertFalse(any(x['can_assign'] for x in self.get().json()['rows']))
        self.assertEqual(self.call(self.owner, 'post', '/api/admin/signups/assign', {'lead_ids': ids, 'agent': 'everyone'}).status_code, 400)

    def test_the_detail_pop_up_shows_consent_and_activity_and_marks_it_seen(self):
        lid = self.get().json()['rows'][0]['lead_id']
        d = self.call(self.owner, 'get', f'/api/admin/signups/{lid}').json()
        self.assertEqual((d['lead_id'], d['seen'], d['calls'], d['verified']), (lid, True, 0, True))
        self.assertEqual(set(d['consent_by']), {'call', 'whatsapp', 'sms'})
        self.assertIsInstance(d['activity'], list)
        self.assertEqual(self.get().json()['kpis']['unseen'], 2)
        self.assertEqual(self.call(self.owner, 'get', '/api/admin/signups/XX-0').status_code, 404)
        self.assertEqual(self.call(self.agent, 'get', f'/api/admin/signups/{lid}').status_code, 403)

    def test_excel_export_is_logged_as_an_alert_and_formulas_stay_text(self):
        Lead.objects.filter(name='Client 0').update(name='=HYPERLINK("http://evil")')
        r = self.call(self.owner, 'get', '/api/admin/signups/export')
        self.assertEqual(r.status_code, 200)
        rows = xlsxio.read_rows(r.content)
        self.assertEqual((rows[0][:2], len(rows)), (['Lead ID', 'Name'], 4))
        self.assertTrue(any(x[1].startswith("'=HYPERLINK") for x in rows[1:]))
        self.assertTrue(AuditEntry.objects.filter(action='signup.export', result='alert').exists())
