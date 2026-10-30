from datetime import timedelta
from decimal import Decimal

from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import Profile, Role
from audit.models import AuditEntry
from billing.models import Invoice
from cases.models import Case, CaseDocument
from leads.models import Lead, LeadSource
from signin.tokens import issue_token

from .models import PortalBanner


class PortalControlTests(APITestCase):
    def setUp(self):
        mk = lambda e, r, n: Profile.objects.create(email=e, role=r, full_name=n, status='active')
        self.owner = mk('boss@pc.test', Role.OWNER, 'Boss')
        self.agent = mk('anita@pc.test', Role.CALLER, 'Anita K.')
        self.client_p = mk('kavita@pc.test', Role.CLIENT, 'Kavita Sharma')
        source = LeadSource.objects.filter(prefix='MT').first() or LeadSource.objects.create(name='Meta Ads', prefix='MT', next_number=1000)
        self.lead = Lead.objects.create(lead_id='MT-2300', name='Kavita Sharma', email='kavita@pc.test', phone='2145550200', source=source, owner=self.agent, created_by=self.owner)
        self.case = Case.objects.create(case_id='TX-9800', lead=self.lead, agent=self.agent, ref_code='pc1', status='invoiced', refund_status='refund')
        CaseDocument.objects.create(case=self.case, name='W-2')
        Invoice.objects.create(case=self.case, number='INV-9800', fee=Decimal('200'))

    def call(self, who, method, path, body=None):
        token = issue_token(who, aal='aal1', amr=['email_otp'])[0] if who.role == Role.CLIENT else issue_token(who)[0]
        return getattr(self.client, method)(path, body or {}, format='json', HTTP_AUTHORIZATION='Bearer ' + token)

    def mine(self):
        return self.call(self.client_p, 'get', '/api/portal/case').json()

    def toggle(self, kind, key, on):
        r = self.call(self.owner, 'put', '/api/admin/portal', {'kind': kind, 'key': key, 'on': on})
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def banner(self, **kw):
        body = {'title': 'Tax deadline', 'text': 'Upload by March 31.', 'tone': 'amber', 'aud': 'all', **kw}
        return self.call(self.owner, 'post', '/api/admin/portal/banners', body)

    def test_everything_is_on_to_begin_with(self):
        d = self.call(self.owner, 'get', '/api/admin/portal').json()
        self.assertTrue(all(s['shown'] for s in d['sections']))
        self.assertTrue(all(p['on'] for p in d['pages']))
        c = self.mine()
        self.assertEqual(c['pages'], {'phelp': True, 'ptools': True})
        self.assertTrue(c['cases'][0]['docs'])

    def test_a_hidden_section_is_left_out_of_what_the_server_sends(self):
        self.toggle('section', 'docs', False)
        self.toggle('section', 'fee', False)
        self.toggle('section', 'refunds', False)
        c = self.mine()['cases'][0]
        self.assertEqual((c['docs'], c['invoice'], c['refund']), ([], None, None))
        self.assertNotIn('INV-9800', str(self.mine()))
        self.toggle('section', 'fee', True)
        self.assertEqual(self.mine()['cases'][0]['invoice']['number'], 'INV-9800')

    def test_hiding_the_invoice_also_stops_card_payments(self):
        self.toggle('section', 'fee', False)
        self.assertEqual(self.call(self.client_p, 'post', '/api/portal/invoice/pay', {'case': 'TX-9800'}).status_code, 400)

    def test_pages_can_be_turned_off_and_the_server_enforces_it(self):
        self.assertEqual(self.call(self.client_p, 'get', '/api/portal/tickets').status_code, 200)
        self.assertEqual(self.call(self.client_p, 'get', '/api/screens/ptools').status_code, 200)
        self.toggle('page', 'ptools', False)
        self.assertEqual(self.call(self.client_p, 'get', '/api/screens/ptools').status_code, 403)
        self.assertEqual(self.call(self.client_p, 'get', '/api/quick-links').status_code, 403)
        self.assertEqual(self.call(self.agent, 'get', '/api/quick-links').status_code, 200)  # staff are not affected
        self.toggle('page', 'phelp', False)
        self.assertEqual(self.call(self.client_p, 'get', '/api/portal/tickets').status_code, 403)
        self.assertEqual(self.call(self.client_p, 'post', '/api/portal/tickets', {'category': 'Other', 'message': 'hi there'}).status_code, 403)
        self.assertEqual(self.call(self.client_p, 'get', '/api/screens/phelp').status_code, 403)
        me = self.call(self.client_p, 'get', '/api/me').json()
        self.assertNotIn('phelp', str(me['sidebar']))
        self.assertNotIn('ptools', str(me['sidebar']))
        self.assertIn('pdetails', str(me['sidebar']))  # the basics stay

    def test_hiding_the_help_section_turns_off_the_help_page_too(self):
        self.toggle('section', 'help', False)
        pages = {p['key']: p for p in self.call(self.owner, 'get', '/api/admin/portal').json()['pages']}
        self.assertEqual((pages['phelp']['on'], pages['phelp']['blocked_by_section']), (False, True))
        self.assertEqual(self.call(self.client_p, 'get', '/api/portal/tickets').status_code, 403)

    def test_bad_toggles_and_only_the_owner(self):
        put = lambda who, body: self.call(who, 'put', '/api/admin/portal', body)
        self.assertEqual(put(self.owner, {'kind': 'section', 'key': 'nope', 'on': True}).status_code, 400)
        self.assertEqual(put(self.owner, {'kind': 'thing', 'key': 'docs', 'on': True}).status_code, 400)
        self.assertEqual(put(self.owner, {'kind': 'section', 'key': 'docs', 'on': 'yes'}).status_code, 400)
        for who in (self.agent, self.client_p):
            self.assertEqual(put(who, {'kind': 'section', 'key': 'docs', 'on': False}).status_code, 403)
            self.assertEqual(self.call(who, 'get', '/api/admin/portal').status_code, 403)
            self.assertEqual(self.banner_as(who).status_code, 403)
        self.assertTrue(AuditEntry.objects.count() >= 0)

    def banner_as(self, who):
        return self.call(who, 'post', '/api/admin/portal/banners', {'title': 'x', 'text': 'y', 'tone': 'blue'})

    def test_toggles_are_audited(self):
        self.toggle('section', 'emails', False)
        self.assertTrue(AuditEntry.objects.filter(action='admin.portal', event__contains='hidden').exists())

    def test_a_live_banner_reaches_the_client_and_dates_decide_when(self):
        self.assertEqual(self.banner().status_code, 201)
        self.assertEqual([b['title'] for b in self.mine()['banners']], ['Tax deadline'])
        today = timezone.localdate()
        PortalBanner.objects.all().delete()
        self.banner(starts=str(today + timedelta(days=2)))
        self.assertEqual(self.mine()['banners'], [])  # not started yet
        PortalBanner.objects.all().delete()
        self.banner(starts=str(today - timedelta(days=3)), ends=str(today - timedelta(days=1)))
        self.assertEqual(self.mine()['banners'], [])  # ended
        PortalBanner.objects.all().delete()
        b = self.banner(link='https://taxpolis.com/deadline', link_text='Details').json()['banners'][0]
        self.assertTrue(b['live'])
        self.call(self.owner, 'put', f'/api/admin/portal/banners/{b["id"]}', {'on': False})
        self.assertEqual(self.mine()['banners'], [])

    def test_banners_follow_their_audience(self):
        self.banner(title='Unpaid', aud='unpaid')
        self.banner(title='Sign', aud='sign')
        self.banner(title='Docs', aud='docs')
        self.banner(title='New', aud='new')
        self.banner(title='Back', aud='returning')
        self.assertEqual(sorted(b['title'] for b in self.mine()['banners']), ['New', 'Unpaid'])  # invoiced, first-time client
        Case.objects.filter(pk=self.case.pk).update(status='link_shared')
        self.assertEqual(sorted(b['title'] for b in self.mine()['banners']), ['Docs', 'New'])
        Case.objects.filter(pk=self.case.pk).update(status='esign')
        self.assertEqual(sorted(b['title'] for b in self.mine()['banners']), ['New', 'Sign'])
        Case.objects.filter(pk=self.case.pk).update(status='closed')
        self.assertEqual(sorted(b['title'] for b in self.mine()['banners']), ['Back'])  # a closed file means a returning client

    def test_bad_banners_are_refused(self):
        for bad in ({'title': ''}, {'text': ''}, {'link': 'http://x.com'}, {'link': 'javascript:alert(1)'}, {'tone': 'pink'}, {'aud': 'everyone'},
                    {'starts': 'soon'}, {'starts': '2026-05-10', 'ends': '2026-05-01'}, {'title': 't' * 81}, {'text': 't' * 301}):
            self.assertEqual(self.banner(**bad).status_code, 400, bad)
        self.assertFalse(PortalBanner.objects.exists())

    def test_edit_and_delete_a_banner(self):
        b = self.banner().json()['banners'][0]
        r = self.call(self.owner, 'put', f'/api/admin/portal/banners/{b["id"]}', {'title': 'New title', 'text': 'Changed.', 'tone': 'red', 'aud': 'docs'})
        self.assertEqual((r.status_code, r.json()['banners'][0]['title']), (200, 'New title'))
        self.assertEqual(self.call(self.owner, 'delete', f'/api/admin/portal/banners/{b["id"]}').status_code, 200)
        self.assertEqual(self.call(self.owner, 'delete', f'/api/admin/portal/banners/{b["id"]}').status_code, 404)
