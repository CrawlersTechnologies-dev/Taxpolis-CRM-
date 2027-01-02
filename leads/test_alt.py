from messaging.testutil import give_mailboxes
from unittest import mock

from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile

from accounts.models import Role, RolePermissions
from audit.models import AuditEntry
from cases.models import Case
from messaging.models import ClientMessage

from . import importer, services
from .models import Lead, LeadEvent
from .test_api import LeadApiTestCase

ALL_ON = {c: {'connected': True, 'name': c, 'account': ''} for c in ('email', 'whatsapp', 'sms')}


class AltContactTests(LeadApiTestCase):
    def setUp(self):
        super().setUp()
        self.lead_a.phone = '+1 (703) 555-0101'
        self.lead_a.save()

    def put(self, who, lead, **body):
        return self.as_(who).put(f'/api/leads/{lead.lead_id}/alt-contact', body, format='json')

    def test_owner_adds_an_alternate_mobile_and_email_and_it_is_recorded(self):
        r = self.put(self.owner, self.lead_a, alt_phone='+91 98450 11223', alt_email='Imran.Alt@Example.com')
        self.assertEqual(r.status_code, 200, r.content)
        self.lead_a.refresh_from_db()
        self.assertEqual((self.lead_a.alt_phone, self.lead_a.alt_phone_key, self.lead_a.alt_email_key), ('+91 98450 11223', '9845011223', 'imran.alt@example.com'))
        self.assertTrue(LeadEvent.objects.filter(lead=self.lead_a, text=f'Alternate contact updated by {self.owner.full_name}').exists())
        self.assertTrue(AuditEntry.objects.filter(action='lead.alt_contact').exists())
        detail = self.as_(self.owner).get(f'/api/leads/{self.lead_a.lead_id}').json()
        self.assertEqual((detail['alt_phone'], detail['alt_email'], detail['can']['alt_edit']), ('+91 98450 11223', 'Imran.Alt@Example.com', True))

    def test_an_empty_value_removes_it(self):
        self.put(self.owner, self.lead_a, alt_phone='9845011223', alt_email='a@example.com')
        self.put(self.owner, self.lead_a, alt_phone='', alt_email='')
        self.lead_a.refresh_from_db()
        self.assertEqual((self.lead_a.alt_phone, self.lead_a.alt_email, self.lead_a.alt_phone_key), ('', '', ''))
        self.assertTrue(LeadEvent.objects.filter(lead=self.lead_a, text__contains='Alternate contact removed').exists())

    def test_bad_values_are_refused(self):
        for bad, field in (({'alt_phone': '123'}, 'alt_phone'), ({'alt_phone': '+1 (703) 555-0101'}, 'alt_phone'), ({'alt_email': 'nope'}, 'alt_email'), ({'alt_email': 'IMRAN@x.com'}, 'alt_email')):
            r = self.put(self.owner, self.lead_a, **bad)
            self.assertEqual(r.status_code, 400, bad)
            self.assertIn(field, r.json())

    def test_duplicates_are_checked_both_ways_against_main_and_alternate_contacts(self):
        self.put(self.owner, self.lead_a, alt_phone='9845011223', alt_email='alt.imran@example.com')
        body = {'name': 'New Person', 'visa': 'H1B', 'state': 'Texas', 'source': 'MT'}
        add = lambda **kw: self.as_(self.owner).post('/api/leads', {**body, 'phone': '4045550199', **kw}, format='json')
        self.assertEqual(add(phone='9845011223').status_code, 409)  # the new main number is an existing alternate
        self.assertEqual(add(email='alt.imran@example.com').status_code, 409)  # the new main email is an existing alternate
        self.assertEqual(add(alt_phone='7035550101').status_code, 409)  # the new alternate is an existing main number
        self.assertEqual(add(alt_email='imran@x.com').status_code, 409)  # the new alternate is an existing main email
        self.assertEqual(add(alt_phone='9845011223').status_code, 409)  # the same alternate twice
        self.assertEqual(add(alt_phone='2125550150', alt_email='fresh@example.com').status_code, 201)
        # changing another lead's alternate to one that is taken is refused too
        r = self.put(self.owner, self.lead_d, alt_phone='9845011223')
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()['duplicate_of'], self.lead_a.lead_id)

    def test_add_and_edit_lead_carry_the_alternate_fields(self):
        r = self.as_(self.owner).post('/api/leads', {'name': 'Pri Nair', 'phone': '4045550177', 'alt_phone': '9845099999', 'alt_email': 'pri.alt@example.com',
                                                     'visa': 'H1B', 'state': 'Texas', 'source': 'MT'}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        lead_id = r.json()['lead_id']
        r = self.as_(self.owner).patch(f'/api/leads/{lead_id}', {'alt_email': 'changed@example.com'}, format='json')
        self.assertEqual((r.status_code, r.json()['alt_email']), (200, 'changed@example.com'))
        r = self.as_(self.owner).patch(f'/api/leads/{lead_id}', {'alt_phone': '12'}, format='json')
        self.assertEqual(r.status_code, 400)

    def test_agents_can_by_default_only_on_leads_they_can_see(self):
        self.assertEqual(self.put(self.anita, self.lead_a, alt_email='ok@example.com').status_code, 200)  # their own lead
        self.assertEqual(self.put(self.anita, self.lead_d, alt_email='no@example.com').status_code, 404)  # someone else's
        self.lead_d.refresh_from_db()
        self.assertEqual(self.lead_d.alt_email, '')

    def test_the_roles_screen_switch_decides_who_else_may(self):
        self.assertEqual(self.put(self.support, self.lead_a, alt_email='s@example.com').status_code, 403)  # off for Support by default
        RolePermissions.objects.update_or_create(role=Role.SUPPORT, defaults={'changes': {'lead.altEdit': True}})
        self.assertEqual(self.put(self.support, self.lead_a, alt_email='s@example.com').status_code, 200)
        RolePermissions.objects.update_or_create(role=Role.CALLER, defaults={'changes': {'lead.altEdit': False}})
        self.assertEqual(self.put(self.anita, self.lead_a, alt_email='x@example.com').status_code, 403)  # and it can be taken from agents
        self.assertEqual(self.as_(self.anita).patch(f'/api/leads/{self.lead_a.lead_id}', {'alt_email': 'x@example.com'}, format='json').status_code, 403)
        self.assertEqual(self.put(self.process, self.lead_a, alt_email='p@example.com').status_code, 403)
        self.assertEqual(self.put(self.compliance, self.lead_a, alt_email='c@example.com').status_code, 403)

    def test_a_lead_that_became_a_case_gets_a_history_line_and_the_case_shows_the_contact(self):
        case = Case.objects.create(case_id='TX-9900', lead=self.lead_a, agent=self.anita, ref_code='alt1', status='link_shared')
        self.put(self.owner, self.lead_a, alt_phone='9845011223', alt_email='alt@example.com')
        self.assertTrue(case.history.filter(text__contains='Alternate contact updated').exists())
        d = self.as_(self.owner).get(f'/api/cases/{case.case_id}').json()
        self.assertEqual((d['altPhone'], d['altEmail']), ('9845011223', 'alt@example.com'))

    def test_the_alternate_number_follows_the_mobile_number_visibility_setting(self):
        self.put(self.owner, self.lead_a, alt_phone='9845011223')
        case = Case.objects.create(case_id='TX-9901', lead=self.lead_a, agent=self.anita, ref_code='alt2', status='submitted')
        phone = lambda who: self.as_(who).get(f'/api/cases/{case.case_id}').json()['altPhone']
        self.assertEqual(phone(self.owner), '9845011223')
        self.assertEqual(phone(self.process), '••• ••• 1223')  # Process sees the last four of every number
        self.assertEqual(self.as_(self.owner).put('/api/admin/phone-visibility', {'role': 'process', 'mode': 'hidden'}, format='json').status_code, 200)
        self.assertEqual(phone(self.process), 'Hidden')
        self.assertEqual(self.as_(self.anita).get(f'/api/leads/{self.lead_a.lead_id}/alt-contact').json()['alt_phone'], '9845011223')

    def test_search_finds_leads_and_cases_by_alternate_contact(self):
        self.put(self.owner, self.lead_a, alt_phone='9845011223', alt_email='alt.imran@example.com')
        Case.objects.create(case_id='TX-9902', lead=self.lead_a, agent=self.anita, ref_code='alt3', status='link_shared')  # still a lead (once sent to Process it leaves the Leads list)
        found = lambda who, q: [r['lead_id'] for r in self.as_(who).get('/api/leads?q=' + q).json()['results']]
        self.assertIn(self.lead_a.lead_id, found(self.owner, 'alt.imran'))
        self.assertIn(self.lead_a.lead_id, found(self.owner, '9845011223'))
        self.assertIn(self.lead_a.lead_id, found(self.anita, '9845011223'))
        cases = lambda who, q: [c['id'] for c in self.as_(who).get('/api/cases?q=' + q).json()['results']]
        self.assertEqual(cases(self.owner, 'alt.imran'), ['TX-9902'])
        self.assertEqual(cases(self.owner, '9845011223'), ['TX-9902'])
        # a team that may not see numbers cannot find a client by typing the digits of an alternate number
        self.as_(self.owner).put('/api/admin/phone-visibility', {'role': 'process', 'mode': 'last4'}, format='json')
        self.assertEqual(cases(self.process, '9845011223'), [])
        self.assertEqual(cases(self.process, 'alt.imran'), ['TX-9902'])  # the alternate email is not a masked item

    def test_the_alternate_contact_cannot_be_changed_through_a_hidden_route(self):
        r = self.as_(self.support).patch(f'/api/leads/{self.lead_a.lead_id}', {'alt_email': 'x@example.com'}, format='json')
        self.assertIn(r.status_code, (403, 404))
        self.lead_a.refresh_from_db()
        self.assertEqual(self.lead_a.alt_email, '')


class AltImportTests(LeadApiTestCase):
    def upload(self, text):
        return SimpleUploadedFile('leads.csv', text.encode(), content_type='text/csv')

    def test_alternate_columns_are_read_and_saved(self):
        csv = ('Name,Mobile,Email,Alternate mobile,Alternate email\n'
               'Rita Das,4045550301,rita@example.com,9845011301,rita.alt@example.com\n'
               'Sam Roy,4045550302,sam@example.com,,\n')
        p = importer.preview(self.upload(csv))
        self.assertEqual(p['counts'], {'new': 2, 'duplicate': 0, 'invalid': 0, 'rows': 2})
        self.assertEqual((p['rows'][0]['phone'], p['rows'][0]['alt_phone'], p['rows'][0]['alt_email']), ('4045550301', '9845011301', 'rita.alt@example.com'))
        importer.run_import(self.upload(csv), self.owner)
        lead = Lead.objects.get(name='Rita Das')
        self.assertEqual((lead.alt_phone, lead.alt_phone_key, lead.alt_email_key), ('9845011301', '9845011301', 'rita.alt@example.com'))
        self.assertEqual(Lead.objects.get(name='Sam Roy').alt_phone, '')

    def test_other_header_spellings_and_the_main_columns_are_not_mixed_up(self):
        csv = 'name,secondary email,email,phone 2,mobile\nTom Lee,tom2@example.com,tom@example.com,9845011302,4045550303\n'
        row = importer.preview(self.upload(csv))['rows'][0]
        self.assertEqual((row['email'], row['alt_email'], row['phone'], row['alt_phone']), ('tom@example.com', 'tom2@example.com', '4045550303', '9845011302'))

    def test_duplicates_are_found_through_alternates_and_bad_alternates_are_flagged(self):
        existing = Lead.objects.create(name='Existing', phone='5105550101', alt_phone='9845011303', alt_email='old.alt@example.com', source=self.mt, owner=self.anita)
        csv = ('Name,Mobile,Email,Alt mobile,Alt email\n'
               'New A,4045550311,a@example.com,9845011303,\n'          # its alternate is an existing lead's alternate
               'New B,5105550101,b@example.com,,\n'                     # its main number is an existing main number
               'New C,4045550313,old.alt@example.com,,\n'               # its main email is an existing alternate
               'New D,4045550314,d@example.com,123,\n'                  # a bad alternate number
               'New E,4045550315,e@example.com,,not-an-email\n'
               'New F,4045550316,f@example.com,4045550316,\n'           # the alternate is the main number
               'New G,4045550317,g@example.com,9845011399,\n'
               'New H,4045550318,h@example.com,9845011399,\n')          # shares an alternate with the row above
        rows = importer.preview(self.upload(csv))['rows']
        self.assertEqual([r['result'] for r in rows], ['duplicate', 'duplicate', 'duplicate', 'invalid', 'invalid', 'invalid', 'new', 'duplicate'])
        self.assertIn(existing.lead_id, rows[0]['detail'])
        self.assertIn('Alternate mobile needs at least 10 digits', rows[3]['detail'])


class AltMessagingTests(LeadApiTestCase):
    def setUp(self):
        super().setUp()
        mock.patch('messaging.services.channel_status', return_value=ALL_ON).start()
        self.addCleanup(mock.patch.stopall)
        self.lead_a.email = 'main@example.com'
        self.lead_a.alt_email = 'alt@example.com'
        self.lead_a.alt_phone = '9845011223'
        self.lead_a.save()
        give_mailboxes(self)  # client emails go only from the sender's own mailbox

    def send(self, who=None, **over):
        data = {'channel': 'email', 'subject': 'Your return', 'body': 'An update on your return.', **over}
        return self.as_(who or self.owner).post(f'/api/conversations/{self.lead_a.lead_id}/send', data, format='json')

    def test_send_to_main_alternate_or_both(self):
        for to, expect in (('main', ['main@example.com']), ('alt', ['alt@example.com']), ('both', ['main@example.com', 'alt@example.com'])):
            mail.outbox.clear()
            r = self.send(to=to)
            self.assertEqual(r.status_code, 201, (to, r.content))
            self.assertEqual(mail.outbox[0].to, expect)
            self.assertEqual(r.json()['sent_to'], to)
        self.assertEqual(ClientMessage.objects.filter(lead=self.lead_a).count(), 3)
        self.assertTrue(AuditEntry.objects.filter(action='message.send', event__contains='alternate contact').exists())

    def test_it_defaults_to_the_main_address_and_unknown_choices_are_refused(self):
        mail.outbox.clear()
        self.assertEqual(self.send().status_code, 201)
        self.assertEqual(mail.outbox[0].to, ['main@example.com'])
        self.assertEqual(self.send(to='everyone').status_code, 400)

    def test_without_an_alternate_the_choice_is_refused(self):
        self.lead_a.alt_email = ''
        self.lead_a.save()
        for to in ('alt', 'both'):
            r = self.send(to=to)
            self.assertEqual(r.status_code, 400, to)
            self.assertIn('alternate', str(r.json()).lower())
        self.assertEqual(ClientMessage.objects.count(), 0)

    def test_a_client_with_only_an_alternate_email_can_still_be_emailed(self):
        self.lead_a.email = ''
        self.lead_a.save()
        self.assertEqual(self.send(to='main').status_code, 400)  # no main address
        mail.outbox.clear()
        self.assertEqual(self.send(to='alt').status_code, 201)
        self.assertEqual(mail.outbox[0].to, ['alt@example.com'])

    def test_the_conversation_shows_the_alternate_contact(self):
        d = self.as_(self.owner).get(f'/api/conversations/{self.lead_a.lead_id}').json()
        self.assertEqual((d['lead']['alt_phone'], d['lead']['alt_email']), ('9845011223', 'alt@example.com'))

    def test_the_billing_call_list_carries_the_alternate_number(self):
        from accounts.models import Profile
        from cases.models import Case as C
        billing = Profile.objects.create(email='kiran@alt.test', role=Role.BILLING, full_name='Kiran B.', status='active')
        C.objects.create(case_id='TX-9910', lead=self.lead_a, agent=self.anita, ref_code='alt9', status='billing')
        row = self.as_(billing).get('/api/billing/dialer').json()['queue'][0]
        self.assertEqual((row['phone'], row['alt_phone']), ('+1 (703) 555-0101' if self.lead_a.phone.startswith('+1') else self.lead_a.phone, '9845011223'))
