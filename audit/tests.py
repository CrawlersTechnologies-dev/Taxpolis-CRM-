import csv
import io

from django.db import connection
from django.test import TestCase

from leads.test_api import LeadApiTestCase
from signin.log import log_event
from signin.models import AuthEvent

from . import core
from .models import AuditEntry, AuditLogError


def raw(sql, *params):
    """Change the table behind the app's back, the way a person with database access could."""
    with connection.cursor() as cursor:
        cursor.execute(sql, params)


class ChainTests(TestCase):
    def add(self, n=3):
        return [core.record(None, 'lead.view', f'Viewed {i}', f'L-{i}', user=None, label='Anita K.') for i in range(n)]

    def test_each_entry_chains_to_the_one_before(self):
        a, b, c = self.add()
        self.assertEqual((a.prev_hash, b.prev_hash, c.prev_hash), (core.GENESIS, a.hash, b.hash))
        self.assertEqual(core.verify(), (True, 3, None))

    def test_an_empty_log_is_fine(self):
        self.assertEqual(core.verify(), (True, 0, None))

    def test_a_changed_entry_is_caught(self):
        a, b, c = self.add()
        raw('UPDATE audit_auditentry SET event = %s WHERE id = %s', 'Nothing to see here', b.id)
        self.assertEqual(core.verify(), (False, 1, b.id))

    def test_a_deleted_entry_in_the_middle_is_caught(self):
        a, b, c = self.add()
        raw('DELETE FROM audit_auditentry WHERE id = %s', b.id)
        self.assertEqual(core.verify(), (False, 1, c.id))

    def test_deleting_the_newest_entry_is_caught(self):
        a, b, c = self.add()
        raw('DELETE FROM audit_auditentry WHERE id = %s', c.id)
        self.assertEqual(core.verify(), (False, 2, None))

    def test_the_app_refuses_to_edit_or_delete(self):
        a, *_ = self.add()
        a.event = 'changed'
        with self.assertRaises(AuditLogError):
            a.save()
        with self.assertRaises(AuditLogError):
            a.delete()
        with self.assertRaises(AuditLogError):
            AuditEntry.objects.all().delete()
        with self.assertRaises(AuditLogError):
            AuditEntry.objects.all().update(event='x')
        self.assertEqual(core.verify()[0], True)

    def test_user_and_ip_are_recorded(self):
        class Req:
            META = {'REMOTE_ADDR': '10.1.2.3'}
            user = None
        e = core.record(Req(), 'login.ok', 'Signed in', '', label='Sudeep')
        self.assertEqual((e.ip, e.user_label, e.user_id), ('10.1.2.3', 'Sudeep', None))


class WhatGetsLoggedTests(LeadApiTestCase):
    def last(self):
        return AuditEntry.objects.first()

    def test_opening_a_lead_is_logged_with_who_and_which(self):
        self.as_(self.anita).get(f'/api/leads/{self.lead_a.lead_id}')
        e = self.last()
        self.assertEqual((e.action, e.user_id, e.user_label, e.record), ('lead.view', self.anita.id, 'Anita K.', f'{self.lead_a.lead_id} · Imran Das'))

    def test_changes_are_logged(self):
        self.as_(self.owner).post('/api/leads/assign', {'lead_ids': [self.lead_new.lead_id], 'agent': self.anita.id}, format='json')
        self.assertEqual(self.last().action, 'lead.assign')
        self.as_(self.anita).post(f'/api/leads/{self.lead_a.lead_id}/status', {'status': 'interested'}, format='json')
        self.assertEqual((self.last().action, self.last().record), ('lead.status', f'{self.lead_a.lead_id} · Imran Das → interested'))
        self.as_(self.anita).post(f'/api/leads/{self.lead_a.lead_id}/remarks', {'text': 'Called, will upload W-2'}, format='json')
        self.assertEqual(self.last().action, 'lead.remark')

    def test_a_refused_request_is_not_logged_as_done(self):
        before = AuditEntry.objects.count()
        r = self.as_(self.anita).post(f'/api/leads/{self.lead_d.lead_id}/status', {'status': 'interested'}, format='json')
        self.assertEqual(r.status_code, 404)  # another agent's lead
        self.assertEqual(AuditEntry.objects.count(), before)

    def test_remarks_text_is_not_copied_into_the_log(self):
        self.as_(self.anita).post(f'/api/leads/{self.lead_a.lead_id}/remarks', {'text': 'SECRET-WORDS'}, format='json')
        self.assertNotIn('SECRET-WORDS', ' '.join(AuditEntry.objects.values_list('record', flat=True)))

    def test_sign_in_events_are_mirrored(self):
        log_event(None, AuthEvent.Kind.SIGNED_IN, email=self.anita.email, profile=self.anita)
        log_event(None, AuthEvent.Kind.GOOGLE_REJECTED, email='stranger@x.com')
        log_event(None, AuthEvent.Kind.OTP_SENT, email=self.anita.email, profile=self.anita)  # not mirrored
        got = list(AuditEntry.objects.order_by('id').values_list('action', 'result', 'user_label'))
        self.assertEqual(got, [('login.ok', 'ok', 'Anita K.'), ('login.blocked', 'blocked', 'stranger@x.com')])

    def test_adding_staff_is_logged_with_the_owner_as_actor(self):
        self.as_(self.owner).post('/api/staff', {'email': 'new@x.com', 'full_name': 'New Person', 'role': 'support'}, format='json')
        e = AuditEntry.objects.filter(action='staff.add').first()
        self.assertEqual((e.user_label, e.user_id), ('Upaad', self.owner.id))
        self.assertIn('new@x.com', e.record)


class AuditApiTests(LeadApiTestCase):
    def setUp(self):
        super().setUp()
        core.record(None, 'login.ok', 'Signed in', '', label='Anita K.')
        core.record(None, 'login.blocked', 'Sign-in refused', '', result='blocked', label='x@y.com')
        core.record(None, 'ssn.reveal', 'Viewed full SSN', 'TX-4101', label='Nandini P.')
        core.record(None, 'payment.record', 'Recorded payment', 'INV-7001', label='Kiran B.')

    def test_owner_and_compliance_can_open_it(self):
        for who in (self.owner, self.compliance):
            r = self.as_(who).get('/api/audit')
            self.assertEqual(r.status_code, 200, who.role)
        self.assertEqual(r.json()['counts'], {'all': 4, 'ssn': 1, 'export': 0, 'login': 2, 'blocked': 1, 'sign': 1})

    def test_other_roles_are_refused(self):
        for who in (self.anita, self.support, self.process, self.cpa):
            self.assertEqual(self.as_(who).get('/api/audit').status_code, 403, who.role)
            self.assertEqual(self.as_(who).get('/api/audit/export').status_code, 403, who.role)

    def test_filters(self):
        got = lambda q: [e['action'] for e in self.as_(self.owner).get('/api/audit' + q).json()['results']]
        self.assertEqual(got('?kind=login'), ['login.blocked', 'login.ok'])
        self.assertEqual(got('?kind=blocked'), ['login.blocked'])
        self.assertEqual(got('?kind=ssn'), ['ssn.reveal'])
        self.assertEqual(got('?q=INV-7001'), ['payment.record'])
        self.assertEqual(len(got('?kind=nonsense')), 4)

    def test_newest_first(self):
        ids = [e['id'] for e in self.as_(self.owner).get('/api/audit').json()['results']]
        self.assertEqual(ids, sorted(ids, reverse=True))

    def test_dnc_and_consent_summary(self):
        self.lead_d.status = 'dnc'
        self.lead_d.consent_call = False
        self.lead_d.save()
        d = self.as_(self.owner).get('/api/audit').json()['dnc']
        self.assertEqual((d['total'], d['no_call_consent']), (1, 1))
        self.assertEqual(d['numbers'][0]['name'], 'Varun S.')

    def test_export_is_a_csv_and_is_itself_logged_as_an_alert(self):
        r = self.as_(self.owner).get('/api/audit/export')
        self.assertEqual(r.status_code, 200)
        rows = list(csv.reader(io.StringIO(r.content.decode())))
        self.assertEqual(rows[0][:3], ['Time (UTC)', 'User', 'Action'])
        self.assertEqual(len(rows), 1 + 4 + 1)  # the export lists itself too
        e = AuditEntry.objects.first()
        self.assertEqual((e.action, e.result, e.user_label), ('export.audit', 'alert', 'Upaad'))

    def test_export_keeps_formula_text_harmless(self):
        core.record(None, 'lead.view', '=HYPERLINK("http://evil")', '+1', label='@bad')
        text = self.as_(self.owner).get('/api/audit/export').content.decode()
        self.assertIn("'=HYPERLINK", text)
        self.assertIn("'@bad", text)

    def test_verify_endpoint(self):
        self.assertEqual(self.as_(self.owner).get('/api/audit/verify').json(), {'ok': True, 'checked': 4, 'first_bad_id': None})
        e = AuditEntry.objects.get(action='ssn.reveal')
        raw('UPDATE audit_auditentry SET record = %s WHERE id = %s', 'TX-0000', e.id)
        self.assertEqual(self.as_(self.owner).get('/api/audit/verify').json()['ok'], False)
