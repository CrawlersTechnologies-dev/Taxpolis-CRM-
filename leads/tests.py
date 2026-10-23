from django.test import TestCase

from .models import Lead, LeadSource, phone_key


class LeadIdTests(TestCase):
    def test_sources_are_seeded_with_prototype_prefixes(self):
        prefixes = set(LeadSource.objects.values_list('prefix', flat=True))
        self.assertEqual(prefixes, {'MT', 'REF', 'EX', 'HUB', 'GA', 'WEB', 'LI', 'WB', 'IMP', 'WI', 'PS'})

    def test_ids_count_up_per_source(self):
        mt = LeadSource.objects.get(prefix='MT')
        ref = LeadSource.objects.get(prefix='REF')
        a = Lead.objects.create(name='A', phone='2145550101', source=mt)
        b = Lead.objects.create(name='B', phone='2145550102', source=mt)
        c = Lead.objects.create(name='C', phone='2145550103', source=ref)
        self.assertEqual([a.lead_id, b.lead_id, c.lead_id], ['MT-1000', 'MT-1001', 'REF-1000'])

    def test_id_already_taken_is_skipped(self):
        wi = LeadSource.objects.get(prefix='WI')
        Lead.objects.create(lead_id='WI-1000', name='Old', phone='1', source=wi)
        self.assertEqual(Lead.objects.create(name='New', phone='2', source=wi).lead_id, 'WI-1001')

    def test_saving_again_keeps_the_id(self):
        lead = Lead.objects.create(name='A', phone='1', source=LeadSource.objects.get(prefix='GA'))
        lead.name = 'A2'
        lead.save()
        self.assertEqual(lead.lead_id, 'GA-1000')


class DuplicateKeyTests(TestCase):
    def test_phone_key_ignores_formatting_and_country_code(self):
        self.assertEqual(phone_key('+1 (214) 555-0142'), '2145550142')
        self.assertEqual(phone_key('214.555.0142'), '2145550142')

    def test_keys_are_stored_on_save(self):
        lead = Lead.objects.create(name='A', phone='+1 (214) 555-0142', email=' Imran.Das@Example.com ',
                                   source=LeadSource.objects.get(prefix='WEB'))
        self.assertEqual(lead.phone_key, '2145550142')
        self.assertEqual(lead.email_key, 'imran.das@example.com')
