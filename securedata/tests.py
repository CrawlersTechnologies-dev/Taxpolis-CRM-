from io import StringIO

from cryptography.fernet import Fernet
from django.core.checks import run_checks
from django.core.exceptions import FieldError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import TestCase, override_settings
from rest_framework.exceptions import ValidationError

from audit.models import AuditEntry
from cases.models import Case
from leads.test_api import LeadApiTestCase

from . import crypto
from .models import ProtectedDetails
from .validators import clean_account, clean_routing, clean_ssn

SSN = '123-45-6789'
GOOD_ROUTING = '021000021'   # a real-format ABA number that passes the checksum
ACCOUNT = '000123456789'


def raw(column, pk):
    with connection.cursor() as c:
        c.execute(f'SELECT {column} FROM securedata_protecteddetails WHERE id = %s', [pk])
        return c.fetchone()[0]


class CryptoTests(TestCase):
    def test_round_trip(self):
        self.assertEqual(crypto.decrypt(crypto.encrypt('hello 123')), 'hello 123')

    def test_ciphertext_hides_the_value_and_differs_each_time(self):
        a, b = crypto.encrypt('123456789'), crypto.encrypt('123456789')
        self.assertNotEqual(a, b)
        self.assertNotIn('123456789', a)
        self.assertTrue(a.startswith('enc1:'))

    def test_a_changed_value_is_refused(self):
        stored = crypto.encrypt('secret')
        broken = stored[:-4] + ('AAAA' if not stored.endswith('AAAA') else 'BBBB')
        with self.assertRaises(crypto.DecryptionError):
            crypto.decrypt(broken)

    def test_a_value_stored_without_encryption_is_refused(self):
        with self.assertRaises(crypto.DecryptionError):
            crypto.decrypt('123-45-6789')

    def test_the_wrong_key_cannot_read_it(self):
        stored = crypto.encrypt('secret')
        with override_settings(FIELD_ENCRYPTION_KEYS=[Fernet.generate_key().decode()]):
            with self.assertRaises(crypto.DecryptionError):
                crypto.decrypt(stored)

    def test_no_key_means_no_encryption(self):
        with override_settings(FIELD_ENCRYPTION_KEYS=[]):
            with self.assertRaises(crypto.DecryptionError):
                crypto.encrypt('x')

    def test_an_older_key_still_reads_until_rotated(self):
        old = crypto.encrypt('secret')
        new_key = Fernet.generate_key().decode()
        from django.conf import settings
        both = [new_key, *settings.FIELD_ENCRYPTION_KEYS]
        with override_settings(FIELD_ENCRYPTION_KEYS=both):
            self.assertEqual(crypto.decrypt(old), 'secret')
            rotated = crypto.rotate(old)
        with override_settings(FIELD_ENCRYPTION_KEYS=[new_key]):
            self.assertEqual(crypto.decrypt(rotated), 'secret')  # the old key is no longer needed
            with self.assertRaises(crypto.DecryptionError):
                crypto.decrypt(old)

    def test_startup_check_wants_a_valid_key(self):
        with override_settings(FIELD_ENCRYPTION_KEYS=[]):
            self.assertIn('securedata.E001', [e.id for e in run_checks()])
        with override_settings(FIELD_ENCRYPTION_KEYS=['not-a-key']):
            self.assertIn('securedata.E002', [e.id for e in run_checks()])
        self.assertNotIn('securedata.E001', [e.id for e in run_checks()])


class ValidatorTests(TestCase):
    def test_ssn(self):
        self.assertEqual(clean_ssn('123-45-6789'), '123456789')
        self.assertEqual(clean_ssn('923 70 1234'), '923701234')  # an ITIN
        for bad in ['12345678', '000-12-3456', '666-12-3456', '123-00-4567', '123-45-0000', 'abc', '']:
            with self.assertRaises(ValidationError, msg=bad):
                clean_ssn(bad)

    def test_routing_checksum(self):
        self.assertEqual(clean_routing('021-000-021'), '021000021')
        with self.assertRaises(ValidationError):
            clean_routing('021000022')
        with self.assertRaises(ValidationError):
            clean_routing('1234')

    def test_account_length(self):
        self.assertEqual(clean_account('0001 2345 6789'), '000123456789')
        for bad in ['123', '1' * 18, '']:
            with self.assertRaises(ValidationError):
                clean_account(bad)


class FieldTests(LeadApiTestCase):
    def make(self):
        return ProtectedDetails.objects.create(lead=self.lead_a, ssn='123456789', ssn_last4='6789', bank_account=ACCOUNT, bank_last4='6789')

    def test_the_database_holds_no_readable_digits(self):
        d = self.make()
        stored = raw('ssn', d.pk)
        self.assertTrue(stored.startswith('enc1:'))
        self.assertNotIn('123456789', stored)
        self.assertNotIn(ACCOUNT, raw('bank_account', d.pk))

    def test_reading_it_back_gives_the_plain_value(self):
        d = self.make()
        d = ProtectedDetails.objects.get(pk=d.pk)
        self.assertEqual((d.ssn, d.bank_account), ('123456789', ACCOUNT))

    def test_encrypted_fields_cannot_be_searched(self):
        self.make()
        with self.assertRaises(FieldError):
            list(ProtectedDetails.objects.filter(ssn='123456789'))
        self.assertEqual(ProtectedDetails.objects.filter(bank_routing__isnull=True).count(), 1)

    def test_a_row_with_plain_text_in_it_is_refused_not_shown(self):
        d = self.make()
        with connection.cursor() as c:
            c.execute('UPDATE securedata_protecteddetails SET ssn = %s WHERE id = %s', ['123456789', d.pk])
        with self.assertRaises(crypto.DecryptionError):
            ProtectedDetails.objects.get(pk=d.pk)

    def test_text_form_never_contains_a_value(self):
        self.assertNotIn('123456789', str(self.make()))

    def test_rotate_keys_re_encrypts_and_still_reads(self):
        d = self.make()
        before = raw('ssn', d.pk)
        from django.conf import settings
        new_key = Fernet.generate_key().decode()
        with override_settings(FIELD_ENCRYPTION_KEYS=[new_key, *settings.FIELD_ENCRYPTION_KEYS]):
            out = StringIO()
            call_command('rotate_keys', stdout=out)
            self.assertIn('2 protected values', out.getvalue())
        self.assertNotEqual(before, raw('ssn', d.pk))
        with override_settings(FIELD_ENCRYPTION_KEYS=[new_key]):  # only the new key now
            self.assertEqual(ProtectedDetails.objects.get(pk=d.pk).ssn, '123456789')

    def test_rotate_keys_stops_without_changing_anything_if_a_value_cannot_be_read(self):
        d = self.make()
        before = raw('ssn', d.pk)
        with override_settings(FIELD_ENCRYPTION_KEYS=[Fernet.generate_key().decode()]):
            with self.assertRaises(CommandError):
                call_command('rotate_keys', stdout=StringIO())
        self.assertEqual(before, raw('ssn', d.pk))


class ApiTests(LeadApiTestCase):
    url = lambda self, lead, tail='': f'/api/leads/{lead.lead_id}/protected{tail}'

    def put(self, who, lead=None, **data):
        return self.as_(who).put(self.url(lead or self.lead_a), data, format='json')

    def test_owner_saves_and_gets_back_only_masked_values(self):
        r = self.put(self.owner, ssn=SSN, bank_name='Chase', bank_routing=GOOD_ROUTING, bank_account=ACCOUNT)
        self.assertEqual(r.status_code, 200, r.content)
        body = r.json()
        self.assertEqual(body['ssn'], {'on_file': True, 'masked': '•••-••-6789'})
        self.assertEqual((body['bank']['masked'], body['bank']['name'], body['bank']['routing_on_file']), ('••••6789', 'Chase', True))
        text = r.content.decode()
        for secret in ('123456789', SSN, ACCOUNT, GOOD_ROUTING):
            self.assertNotIn(secret, text)
        d = ProtectedDetails.objects.get(lead=self.lead_a)
        self.assertNotIn('123456789', raw('ssn', d.pk))

    def test_saving_is_logged_with_field_names_but_no_values(self):
        self.put(self.owner, ssn=SSN, bank_account=ACCOUNT)
        e = AuditEntry.objects.filter(action='data.update').first()
        self.assertEqual((e.user_label, e.record), ('Upaad', f'{self.lead_a.lead_id} · SSN, bank account'))
        everything = ' '.join(f'{x.record} {x.event} {x.user_label}' for x in AuditEntry.objects.all())
        for secret in ('123456789', '6789', ACCOUNT):
            self.assertNotIn(secret, everything)

    def test_bad_values_are_refused_and_nothing_is_saved(self):
        self.assertEqual(self.put(self.owner, ssn='111').status_code, 400)
        self.assertEqual(self.put(self.owner, bank_routing='021000022').status_code, 400)
        self.assertEqual(self.put(self.owner, bank_account='12').status_code, 400)
        self.assertEqual(self.put(self.owner).status_code, 400)  # nothing sent
        self.assertFalse(ProtectedDetails.objects.exists() and ProtectedDetails.objects.filter(ssn_last4__gt='').exists())

    def test_an_empty_value_clears_a_field(self):
        self.put(self.owner, ssn=SSN)
        r = self.put(self.owner, ssn='')
        self.assertEqual(r.json()['ssn'], {'on_file': False, 'masked': ''})

    def test_roles_without_full_access_see_masked_only(self):
        self.put(self.owner, ssn=SSN)
        r = self.as_(self.anita).get(self.url(self.lead_a))  # her own lead
        self.assertEqual((r.status_code, r.json()['ssn']['masked'], r.json()['can_reveal'], r.json()['can_edit']), (200, '•••-••-6789', False, False))
        self.assertEqual(self.put(self.anita, ssn='999-12-3456').status_code, 403)
        r = self.as_(self.anita).post(self.url(self.lead_a, '/reveal'), {'field': 'ssn', 'reason': 'just curious'}, format='json')
        self.assertEqual(r.status_code, 403)
        self.assertNotIn('123', r.content.decode())
        self.assertFalse(AuditEntry.objects.filter(action='ssn.reveal').exists())

    def test_you_cannot_reach_a_lead_you_cannot_see(self):
        self.put(self.owner, ssn=SSN)
        self.assertEqual(self.as_(self.anita).get(self.url(self.lead_d)).status_code, 404)  # another agent's lead
        self.assertEqual(self.as_(self.owner).get('/api/leads/NOPE-1/protected').status_code, 404)

    def test_reveal_needs_a_reason_and_returns_the_value_once_it_is_logged(self):
        self.put(self.owner, ssn=SSN, bank_account=ACCOUNT)
        reveal = lambda who, **d: self.as_(who).post(self.url(self.lead_a, '/reveal'), d, format='json')
        self.assertEqual(reveal(self.process, field='ssn', reason='').status_code, 400)
        self.assertNotIn('123', reveal(self.process, field='ssn', reason='hmm').content.decode())
        r = reveal(self.process, field='ssn', reason='Checking the W-2 against the return')
        self.assertEqual((r.status_code, r.json()['value']), (200, '123-45-6789'))
        self.assertEqual(r['Cache-Control'], 'no-store')
        e = AuditEntry.objects.filter(action='ssn.reveal').first()
        self.assertEqual((e.user_label, e.event), ('Anita C.', 'Viewed full SSN / ITIN'))
        self.assertIn('Checking the W-2', e.record)
        self.assertNotIn('123456789', e.record)
        self.assertEqual(reveal(self.owner, field='bank_account', reason='Refund check').json()['value'], ACCOUNT)
        self.assertEqual(reveal(self.owner, field='bank_routing', reason='Refund check').status_code, 400)  # not on file
        self.assertEqual(reveal(self.owner, field='salary', reason='Refund check').status_code, 400)

    def test_nothing_is_shown_if_the_log_cannot_be_written(self):
        self.put(self.owner, ssn=SSN)
        from unittest import mock
        with mock.patch('securedata.services.audit.record', side_effect=RuntimeError('log down')):
            with self.assertRaises(RuntimeError):
                self.as_(self.owner).post(self.url(self.lead_a, '/reveal'), {'field': 'ssn', 'reason': 'Checking return'}, format='json')

    def test_too_many_views_in_an_hour_are_stopped(self):
        self.put(self.owner, ssn=SSN)
        for _ in range(30):
            self.assertEqual(self.as_(self.owner).post(self.url(self.lead_a, '/reveal'), {'field': 'ssn', 'reason': 'Checking return'}, format='json').status_code, 200)
        r = self.as_(self.owner).post(self.url(self.lead_a, '/reveal'), {'field': 'ssn', 'reason': 'Checking return'}, format='json')
        self.assertEqual(r.status_code, 429)
        self.assertNotIn('123', r.content.decode())
        self.assertTrue(AuditEntry.objects.filter(action='ssn.limit', result='blocked').exists())

    def test_a_cpa_reaches_details_only_through_their_own_case(self):
        self.put(self.owner, ssn=SSN)
        self.assertEqual(self.as_(self.cpa).get(self.url(self.lead_a)).status_code, 404)  # no case yet
        Case.objects.create(case_id='TX-9001', lead=self.lead_a, agent=self.anita, exec_cpa=self.cpa)
        r = self.as_(self.cpa).get(self.url(self.lead_a))
        self.assertEqual((r.status_code, r.json()['can_reveal']), (200, True))
        self.assertEqual(self.as_(self.cpa).post(self.url(self.lead_a, '/reveal'), {'field': 'ssn', 'reason': 'Preparing the return'}, format='json').json()['value'], '123-45-6789')

    def test_sign_in_is_needed(self):
        self.client.credentials()
        self.assertEqual(self.client.get(self.url(self.lead_a)).status_code, 401)
