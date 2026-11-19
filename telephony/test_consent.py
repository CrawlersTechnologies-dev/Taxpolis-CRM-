from audit.models import AuditEntry
from accounts.models import Role
from leads.models import Lead
from leads.test_api import LeadApiTestCase

from . import consent, inbound
from .models import TextConsent


class TextConsentTests(LeadApiTestCase):
    def setUp(self):
        super().setUp()
        self.imran = self.person(Role.CLIENT, 'Imran Das')
        Lead.objects.filter(pk=self.lead_a.pk).update(email='imran@x.com', email_key='imran@x.com', consent_sms=False)
        self.lead_a.refresh_from_db()
        self.imran.email = 'imran@x.com'
        self.imran.save()
        self.other = Lead.objects.create(name='Other Person', phone='4155550199', email='other@x.com', source=self.mt)
        self.api = self.as_(self.imran, aal='aal1')

    def agree(self, value=True, lead=None, **over):
        return self.api.post('/api/portal/texts', {'lead_id': (lead or self.lead_a).lead_id, 'agree': value, **over}, format='json')

    def test_the_client_sees_the_wording_and_only_their_own_record(self):
        d = self.api.get('/api/portal/texts').json()
        self.assertEqual([p['lead_id'] for p in d['people']], [self.lead_a.lead_id])
        self.assertIn('Reply STOP to cancel', d['wording'])
        self.assertEqual((d['people'][0]['on'], d['people'][0]['proof']), (False, False))
        self.assertNotIn('5550101', str(d))  # only the last four digits of the phone

    def test_agreeing_turns_texts_on_and_keeps_the_proof(self):
        r = self.agree(True)
        self.assertEqual(r.status_code, 200, r.content)
        self.lead_a.refresh_from_db()
        self.assertTrue(self.lead_a.consent_sms)
        line = TextConsent.objects.get()
        self.assertEqual((line.given, line.source, line.wording_version, line.wording), (True, 'portal', consent.VERSION, consent.WORDING))
        self.assertTrue(r.json()['people'][0]['proof'])
        self.assertTrue(AuditEntry.objects.filter(action='sms.consent').exists())

    def test_turning_texts_off_keeps_the_history(self):
        self.agree(True)
        self.agree(False)
        self.lead_a.refresh_from_db()
        self.assertFalse(self.lead_a.consent_sms)
        self.assertEqual(list(TextConsent.objects.order_by('id').values_list('given', flat=True)), [True, False])
        self.assertTrue(AuditEntry.objects.filter(action='sms.consent_withdrawn').exists())

    def test_agreeing_twice_adds_nothing(self):
        self.agree(True)
        self.agree(True)
        self.assertEqual(TextConsent.objects.count(), 1)

    def test_a_client_cannot_change_someone_elses_record(self):
        self.assertEqual(self.agree(True, lead=self.other).status_code, 400)
        self.other.refresh_from_db()
        self.assertEqual(TextConsent.objects.count(), 0)

    def test_the_answer_must_be_yes_or_no(self):
        for bad in ('yes', 1, None):
            self.assertEqual(self.agree(bad).status_code, 400, bad)
        self.assertEqual(TextConsent.objects.count(), 0)

    def test_staff_cannot_use_the_client_screen(self):
        r = self.as_(self.anita).post('/api/portal/texts', {'lead_id': self.lead_a.lead_id, 'agree': True}, format='json')
        self.assertIn(r.status_code, (400, 403))
        self.assertEqual(TextConsent.objects.count(), 0)


class StaffSeesTheProofTests(LeadApiTestCase):
    def proof(self):
        return self.as_(self.anita).get(f'/api/conversations/{self.lead_a.lead_id}').json()['lead']['sms_proof']

    def test_staff_see_when_and_how_the_client_agreed(self):
        Lead.objects.filter(pk=self.lead_a.pk).update(consent_sms=False)
        self.lead_a.refresh_from_db()
        self.assertEqual((self.proof()['on'], self.proof()['since']), (False, None))
        consent.record(self.lead_a, True, TextConsent.Source.PORTAL)
        p = self.proof()
        self.assertEqual((p['on'], p['how'], p['proof']), (True, 'Client portal', True))
        self.assertIsNotNone(p['since'])

    def test_a_stop_reply_shows_as_off_with_no_wording(self):
        consent.record(self.lead_a, True, TextConsent.Source.PORTAL)
        inbound.receive(self.lead_a.phone, 'STOP')
        p = self.proof()
        self.assertEqual((p['on'], p['how']), (False, 'Replied by text'))

    def test_the_full_phone_number_is_not_added_by_this(self):
        self.assertNotIn('phone', self.proof())


class ReplyWordsLeaveProofTests(LeadApiTestCase):
    def test_stop_and_start_by_text_are_kept_as_proof(self):
        Lead.objects.filter(pk=self.lead_a.pk).update(consent_sms=True)
        self.lead_a.refresh_from_db()
        phone = self.lead_a.phone
        self.assertEqual(inbound.receive(phone, 'STOP')[0], 'opted_out')
        self.assertEqual(inbound.receive(phone, 'START')[0], 'opted_in')
        lines = list(TextConsent.objects.order_by('id'))
        self.assertEqual([(x.given, x.source) for x in lines], [(False, 'sms_reply'), (True, 'sms_reply')])
        self.assertEqual(lines[0].wording, '')  # a reply is not the portal wording
        self.lead_a.refresh_from_db()
        self.assertTrue(self.lead_a.consent_sms)
