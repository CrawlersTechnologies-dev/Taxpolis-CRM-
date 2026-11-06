from rest_framework.test import APITestCase

from accounts.models import Profile, Role, RolePermissions
from audit.models import AuditEntry
from leads.models import Lead, LeadSource
from signin.tokens import issue_token
from work.models import Notification, Task

from . import services
from .models import CaseDocument


class CpaBackTests(APITestCase):
    def setUp(self):
        mk = lambda e, r, n: Profile.objects.create(email=e, role=r, full_name=n, status='active')
        self.owner = mk('boss@firm.test', Role.OWNER, 'Boss')
        self.agent = mk('anita@firm.test', Role.CALLER, 'Anita K.')
        self.process = mk('nandini@firm.test', Role.PROCESS, 'Nandini P.')
        self.other_process = mk('p2@firm.test', Role.PROCESS, 'Other P.')
        self.meera = mk('meera@firm.test', Role.CPA, 'Meera Rao')
        self.suresh = mk('suresh@firm.test', Role.CPA, 'Suresh Iyer')
        source = LeadSource.objects.filter(prefix='MT').first() or LeadSource.objects.create(name='Meta Ads', prefix='MT', next_number=1000)
        lead = Lead.objects.create(lead_id='MT-2501', name='Ravi Kumar', email='r@example.com', phone='2145550101', source=source, owner=self.agent, created_by=self.owner)
        self.case, _ = services.get_or_create_case(lead, self.agent, '1040')
        CaseDocument.objects.filter(case=self.case).update(status='approved')
        self.case.status = 'submitted'
        self.case.save()
        services.approve_case(self.case, self.meera, self.process, file_no='TP-0850')
        self.case.refresh_from_db()
        self.w2 = self.case.docs.first()

    def call(self, who, method, path, body=None):
        return getattr(self.client, method)(path, body or {}, format='json', HTTP_AUTHORIZATION='Bearer ' + issue_token(who)[0])

    def back(self, who=None, **extra):
        body = {'why': 'Document is for the wrong tax year', 'remarks': 'W-2 is 2024. Need the 2025 one.', 'docs': [self.w2.pk], 'other': '1099-B', 'want': 'agent', **extra}
        return self.call(who or self.meera, 'post', f'/api/cases/{self.case.case_id}/cpa-back', body)

    def test_cpa_sends_it_back_and_process_is_told(self):
        r = self.back()
        self.assertEqual(r.status_code, 200, r.content)
        d = r.json()
        self.assertEqual(d['status'], 'submitted')
        self.assertEqual((d['cpaBack']['by'], d['cpaBack']['why'], d['cpaBack']['docs'], d['cpaBack']['other']), ('Meera Rao', 'Document is for the wrong tax year', [self.w2.name], '1099-B'))
        self.w2.refresh_from_db()
        self.assertEqual((self.w2.status, self.w2.remark), ('rejected', 'W-2 is 2024. Need the 2025 one.'))
        task = Task.objects.get(title__startswith='Re-check', done=False)
        self.assertEqual(task.assignee, self.process)  # the person who verified it
        self.assertFalse(Task.objects.filter(assignee=self.meera, done=False).exists())
        self.assertTrue(Notification.objects.filter(recipient=self.process, text__contains='sent Ravi Kumar back').exists())
        self.assertFalse(Notification.objects.filter(recipient=self.other_process).exists())
        self.assertTrue(self.case.history.filter(text__contains='Sent back to Process by Meera Rao (CPA)').exists())
        self.assertTrue(AuditEntry.objects.filter(action='case.cpa_back').exists())

    def test_only_the_cpa_on_the_file_with_the_switch_on(self):
        for who in (self.suresh, self.agent, self.process):
            self.assertIn(self.back(who).status_code, (403, 404), who.role)
        RolePermissions.objects.update_or_create(role=Role.CPA, defaults={'changes': {'case.cpaBack': False}})
        self.assertEqual(self.back().status_code, 403)
        self.assertEqual(self.back(self.owner).status_code, 200)

    def test_bad_input_is_refused_and_it_only_works_at_the_cpa_stage(self):
        self.assertEqual(self.back(why='Whim').status_code, 400)
        self.assertEqual(self.back(remarks='no').status_code, 400)
        self.assertEqual(self.back(want='shrug').status_code, 400)
        self.assertEqual(self.back().status_code, 200)
        self.assertEqual(self.back(who=self.owner).status_code, 400)  # now with Process, not with the CPA

    def test_after_the_recheck_it_goes_back_and_the_note_clears(self):
        self.back(docs=[], want='fix')
        self.assertEqual(self.call(self.process, 'get', f'/api/cases/{self.case.case_id}').json()['cpaBack']['want'], 'fix')
        self.case.refresh_from_db()
        services.approve_case(self.case, self.suresh, self.process)  # Process gives it to another CPA
        self.case.refresh_from_db()
        self.assertEqual((self.case.status, self.case.cpa_back), ('cpa_review', None))
        self.assertTrue(Notification.objects.filter(recipient=self.meera, text__contains='given to Suresh Iyer').exists())
        self.assertTrue(self.case.history.filter(text__contains='Re-checked after the CPA’s remarks').exists())

    def test_returning_to_the_agent_carries_the_cpas_remarks(self):
        self.back()
        r = self.call(self.process, 'post', f'/api/cases/{self.case.case_id}/return', {'remarks': 'Please get the 2025 W-2.'})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(self.case.reviews.filter(result='returned', remarks__contains='CPA Meera Rao: W-2 is 2024').exists())
