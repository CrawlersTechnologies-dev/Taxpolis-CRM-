import json

from django.db import connection

from audit.models import AuditEntry
from billing import dialer
from cases.models import Case
from leads.test_api import LeadApiTestCase
from accounts.models import Role
from work.models import Notification

from .models import ProtectedDetails

ADDR = {'street': '12 Elm Street', 'apt': 'Apt 4', 'city': 'Dallas', 'state': 'Texas', 'zip': '75001'}


class ChequeTests(LeadApiTestCase):
    def setUp(self):
        super().setUp()
        self.billing = self.person(Role.BILLING, 'Bill')
        self.case = Case.objects.create(case_id='TX-9700', lead=self.lead_a, agent=self.anita, file_no='TP-0970', status='paid')
        self.url = f'/api/leads/{self.lead_a.lead_id}/refund-cheque'

    def put(self, who, **extra):
        return self.as_(who).put(self.url, {'address': ADDR, 'via': 'Phone call', 'note': 'closed US bank account', **extra}, format='json')

    def test_billing_marks_a_paper_cheque_and_it_counts_as_settled(self):
        self.assertTrue(dialer.needs_bank(Case.objects.get(pk=self.case.pk)))
        r = self.put(self.billing)
        self.assertEqual(r.status_code, 200, r.content)
        c = r.json()['cheque']
        self.assertEqual((c['on'], c['city'], c['via'], c['address']['street']), (True, 'Dallas, Texas', 'Phone call', '12 Elm Street'))
        self.assertFalse(dialer.needs_bank(Case.objects.select_related('lead__protected').get(pk=self.case.pk)))  # no longer "bank details missing"
        rows = dialer.queue('bank')
        self.assertEqual([x for x in rows if x['case_id'] == 'TX-9700'], [])
        self.assertTrue(self.case.history.filter(text__contains='requested refund by paper cheque').exists())
        self.assertTrue(Notification.objects.filter(recipient=self.billing, text__contains='paper cheque').exists())
        self.assertTrue(AuditEntry.objects.filter(action='data.cheque').exists())

    def test_the_address_is_stored_encrypted_and_never_logged(self):
        self.put(self.billing)
        with connection.cursor() as cur:
            cur.execute('SELECT cheque_address FROM securedata_protecteddetails')
            raw = cur.fetchone()[0]
        self.assertNotIn('12 Elm Street', raw)  # the whole street, not 3 letters that random ciphertext could contain by chance
        self.assertEqual(json.loads(ProtectedDetails.objects.get().cheque_address)['street'], '12 Elm Street')
        self.assertNotIn('Elm Street', json.dumps(list(AuditEntry.objects.values_list('event', 'record'))))

    def test_who_may_set_it(self):
        for who in (self.process, self.support, self.owner):
            self.assertEqual(self.put(who).status_code, 200, who.role)
        for who in (self.anita, self.compliance):
            self.assertEqual(self.put(who).status_code, 403, who.role)

    def test_the_agent_and_compliance_do_not_get_the_address(self):
        self.put(self.billing)
        c = self.as_(self.anita).get(f'/api/leads/{self.lead_a.lead_id}/protected').json()['cheque']
        self.assertEqual((c['on'], c['city']), (True, 'Dallas, Texas'))
        self.assertNotIn('address', c)
        self.assertEqual(self.as_(self.compliance).get(f'/api/leads/{self.lead_a.lead_id}/protected').json()['cheque'].get('address'), None)

    def test_bad_input_is_refused(self):
        for body in ({'address': {**ADDR, 'zip': '123'}}, {'address': {**ADDR, 'street': ''}}, {'address': {**ADDR, 'state': ''}}, {'via': 'Telepathy'}, {'address': None}):
            self.assertEqual(self.put(self.billing, **body).status_code, 400, body)
        self.assertFalse(ProtectedDetails.objects.filter(refund_by_cheque=True).exists())

    def test_updating_keeps_the_original_who_and_when_and_switching_back_clears_it(self):
        self.put(self.billing)
        first = ProtectedDetails.objects.get()
        self.put(self.process, address={**ADDR, 'street': '99 Oak Ave'})
        d = ProtectedDetails.objects.get()
        self.assertEqual((d.cheque_by, d.cheque_at), (self.billing, first.cheque_at))
        self.assertEqual(json.loads(d.cheque_address)['street'], '99 Oak Ave')
        r = self.as_(self.billing).delete(self.url)
        self.assertEqual(r.status_code, 200, r.content)
        d.refresh_from_db()
        self.assertEqual((d.refund_by_cheque, d.cheque_address, d.cheque_city), (False, None, ''))
        self.assertTrue(dialer.needs_bank(Case.objects.select_related('lead__protected').get(pk=self.case.pk)))
        self.assertEqual(self.as_(self.billing).delete(self.url).status_code, 400)

    def test_bank_details_are_kept_when_a_cheque_is_chosen(self):
        d = ProtectedDetails.objects.create(lead=self.lead_a, bank_name='Chase', bank_last4='4321')
        self.put(self.billing)
        d.refresh_from_db()
        self.assertEqual(d.bank_last4, '4321')
        self.assertTrue(self.as_(self.billing).get(f'/api/leads/{self.lead_a.lead_id}/protected').json()['cheque']['bank_kept'])
