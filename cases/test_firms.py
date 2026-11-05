from rest_framework.test import APITestCase

from accounts.models import Profile, Role
from audit.models import AuditEntry
from leads.models import Lead, LeadSource
from signin.tokens import issue_token

from . import services
from .models import Case, CaseDocument, CpaFirm, CpaFirmMember


class FirmTests(APITestCase):
    def setUp(self):
        mk = lambda e, r, n: Profile.objects.create(email=e, role=r, full_name=n, status='active')
        self.owner = mk('boss@firm.test', Role.OWNER, 'Boss')
        self.process = mk('nandini@firm.test', Role.PROCESS, 'Nandini P.')
        self.agent = mk('anita@firm.test', Role.CALLER, 'Anita K.')
        self.meera = mk('meera@firm.test', Role.CPA, 'Meera Rao')
        self.suresh = mk('suresh@firm.test', Role.CPA, 'Suresh Iyer')
        self.source = LeadSource.objects.filter(prefix='MT').first() or LeadSource.objects.create(name='Meta Ads', prefix='MT', next_number=1000)
        self.default = CpaFirm.objects.get(is_default=True)  # the starting firm made by the migration

    def call(self, who, method, path, body=None):
        return getattr(self.client, method)(path, body or {}, format='json', HTTP_AUTHORIZATION='Bearer ' + issue_token(who)[0])

    def new_firm(self, **kw):
        body = {'name': 'Nainika & Co', 'prefix': 'nc', 'next_number': 50, 'cpas': [], **kw}
        return self.call(self.owner, 'post', '/api/admin/cpa-firms', body)

    def case_for(self, n):
        lead = Lead.objects.create(lead_id=f'MT-21{n:02d}', name=f'Client {n}', email=f'c{n}@example.com', phone=f'21455505{n:02d}', source=self.source, owner=self.agent, created_by=self.owner)
        case, _ = services.get_or_create_case(lead, self.agent, '1040')
        CaseDocument.objects.filter(case=case).update(status='approved')
        case.status = 'submitted'
        case.save()
        return case

    def test_the_starting_firm_exists_and_is_the_default(self):
        self.assertEqual((self.default.prefix, self.default.is_default), ('TP', True))
        d = self.call(self.owner, 'get', '/api/admin/cpa-firms').json()
        self.assertEqual([(f['prefix'], f['default'], f['next_file_no']) for f in d['firms']], [('TP', True, 'TP-0001')])
        self.assertEqual(sorted(c['name'] for c in d['cpas']), ['Meera Rao', 'Suresh Iyer'])

    def test_owner_adds_edits_and_assigns_cpas(self):
        r = self.new_firm(cpas=[self.meera.pk])
        self.assertEqual(r.status_code, 201, r.content)
        firm = next(f for f in r.json()['firms'] if f['prefix'] == 'NC')
        self.assertEqual(([c['name'] for c in firm['cpas']], firm['next_file_no'], firm['default']), (['Meera Rao'], 'NC-0050', False))
        r = self.call(self.owner, 'put', f'/api/admin/cpa-firms/{firm["id"]}', {'name': 'Nainika Tax', 'prefix': 'NT', 'next_number': 60, 'cpas': [self.suresh.pk]})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(CpaFirmMember.objects.get(profile=self.suresh).firm.name, 'Nainika Tax')
        self.assertFalse(CpaFirmMember.objects.filter(profile=self.meera).exists())  # no longer ticked, so she left
        self.assertEqual(AuditEntry.objects.filter(action='admin.cpa_firm').count(), 2)

    def test_a_cpa_ticked_in_a_second_firm_leaves_the_first(self):
        self.new_firm(cpas=[self.meera.pk])
        self.new_firm(name='Other', prefix='OT', cpas=[self.meera.pk])
        self.assertEqual(CpaFirmMember.objects.get(profile=self.meera).firm.prefix, 'OT')

    def test_bad_values_and_default_switch(self):
        for bad in ({'name': ''}, {'prefix': 'TOOLONG'}, {'prefix': 'T1'}, {'prefix': 'tp'}, {'name': 'taxpolis', 'prefix': 'ZZ'}, {'next_number': 0}, {'next_number': 'abc'}, {'cpas': [999999]}):
            self.assertEqual(self.new_firm(**bad).status_code, 400, bad)
        firm = next(f for f in self.new_firm().json()['firms'] if f['prefix'] == 'NC')
        r = self.call(self.owner, 'post', f'/api/admin/cpa-firms/{firm["id"]}/default')
        self.assertEqual([(f['prefix'], f['default']) for f in r.json()['firms']], [('NC', True), ('TP', False)])
        self.assertEqual(self.call(self.owner, 'put', '/api/admin/cpa-firms/99999', {'name': 'x', 'prefix': 'XX'}).status_code, 404)

    def test_only_the_owner(self):
        for who in (self.process, self.meera, self.agent):
            self.assertEqual(self.call(who, 'get', '/api/admin/cpa-firms').status_code, 403)
            self.assertEqual(self.call(who, 'post', '/api/admin/cpa-firms', {'name': 'X', 'prefix': 'XX'}).status_code, 403)

    def test_approving_a_file_numbers_it_from_the_chosen_cpas_firm(self):
        self.new_firm(cpas=[self.meera.pk])
        c1, c2, c3 = self.case_for(1), self.case_for(2), self.case_for(3)
        services.approve_case(c1, self.meera, self.process)  # Meera's firm
        services.approve_case(c2, self.suresh, self.process)  # no firm: the default one
        services.approve_case(c3, self.meera, self.process)
        self.assertEqual((c1.file_no, c2.file_no, c3.file_no), ('NC-0050', 'TP-0001', 'NC-0051'))
        self.assertEqual(self.call(self.owner, 'get', '/api/admin/cpa-firms').json()['firms'][1]['next_file_no'], 'NC-0052')

    def test_a_file_number_typed_by_hand_moves_that_firms_counter_on(self):
        c1, c2 = self.case_for(4), self.case_for(5)
        services.approve_case(c1, self.suresh, self.process, file_no='tp-0200')
        self.assertEqual(c1.file_no, 'TP-0200')
        services.approve_case(c2, self.suresh, self.process)
        self.assertEqual(c2.file_no, 'TP-0201')
        with self.assertRaises(ValueError):  # a number already used is refused
            services.approve_case(self.case_for(6), self.suresh, self.process, file_no='TP-0200')

    def test_a_counter_set_too_low_never_repeats_a_used_number(self):
        c1 = self.case_for(7)
        services.approve_case(c1, self.suresh, self.process, file_no='TP-0010')
        self.call(self.owner, 'put', f'/api/admin/cpa-firms/{self.default.pk}', {'name': 'Taxpolis', 'prefix': 'TP', 'next_number': 1, 'cpas': []})
        self.assertEqual(services.next_file_no(CpaFirm.objects.get(pk=self.default.pk)), 'TP-0011')

    def test_the_case_meta_shows_each_cpas_next_file_number(self):
        self.new_firm(cpas=[self.meera.pk])
        meta = self.call(self.process, 'get', '/api/cases/meta').json()
        self.assertEqual({c['name']: c['next_file_no'] for c in meta['cpas']}, {'Meera Rao': 'NC-0050', 'Suresh Iyer': 'TP-0001'})

    def test_the_case_says_who_the_agent_and_cpas_are_by_id(self):
        c = self.case_for(40)
        services.approve_case(c, self.meera, self.process)
        d = self.call(self.owner, 'get', f'/api/cases/{c.case_id}').json()
        self.assertEqual((d['agentId'], d['reviewCpaId'], d['execCpaId']), (self.agent.pk, self.meera.pk, None))
        self.assertEqual((d['agent'], d['reviewCpa']), ('Anita K.', 'Meera Rao'))
