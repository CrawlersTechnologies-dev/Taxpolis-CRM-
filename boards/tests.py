from datetime import date, timedelta
from accounts.models import Role

from django.utils import timezone

from audit.models import AuditEntry
from billing.models import Invoice, Payment
from cases import services as case_services
from cases.models import CaseReview
from hr.models import Attendance, Employee
from hr.tests import HrTestCase
from tickets.models import Ticket


class BoardTests(HrTestCase):
    def get(self, path, who=None):
        return self.as_(who or self.owner).get('/api/' + path)

    def paid_case(self):
        case = case_services.get_or_create_case(self.lead_a, self.anita, '1040')[0]
        inv = Invoice.objects.create(case=case, number='INV-1', fee=100, shared_by=self.owner)
        Payment.objects.create(invoice=inv, amount=100, method='Zelle', by=self.owner)
        return case

    def test_each_team_sees_only_its_own_board_and_the_owner_sees_all(self):
        self.assertEqual(self.get('boards/agents', self.anita).status_code, 200)
        self.assertEqual(self.get('boards/support', self.anita).status_code, 403)
        self.assertEqual(self.get('boards/billing', self.support).status_code, 403)
        self.assertEqual(self.get('boards/nothing').status_code, 404)
        for t in ('agents', 'billing', 'process', 'cpa', 'support'):
            self.assertEqual(self.get(f'boards/{t}').status_code, 200, t)

    def test_back_office_teams_can_see_the_agent_board_but_not_each_others(self):
        for who in (self.support, self.process, self.person(Role.BILLING, 'Kiran B.'), self.cpa):
            self.assertEqual(self.get('boards/agents', who).status_code, 200, who.role)
        self.assertEqual(self.get('boards/process', self.cpa).status_code, 403)
        self.assertEqual(self.get('boards/agents', self.hr_person).status_code, 403)

    def test_agent_board_counts_real_records_and_marks_me(self):
        self.paid_case()
        d = self.get('boards/agents?period=', self.anita).json()
        row = d['rows'][0]
        self.assertEqual((row['name'], row['links'], row['paid'], row['me']), ('Anita K.', 1, 1, True))
        self.assertEqual(d['kpis'][2]['v'], 1)
        self.assertEqual(self.get('boards/agents?period=').json()['rows'][0]['rev'], 100)  # the Owner sees the money

    def test_periods_filter_by_date(self):
        case = self.paid_case()
        from cases.models import Case
        Case.objects.filter(pk=case.pk).update(created_at=timezone.now() - timedelta(days=20))
        self.assertEqual(self.get('boards/agents?period=7').json()['rows'][0]['links'], 0)
        self.assertEqual(self.get('boards/agents?period=30').json()['rows'][0]['links'], 1)
        self.assertEqual(self.get('boards/agents?period=junk').json()['period'], '30')

    def test_money_is_left_out_when_the_role_may_not_see_fees(self):
        from visibility import rules
        self.paid_case()
        rules.save_fees({'caller': {'cur': False, 'prev': False}}, self.owner)
        d = self.get('boards/agents?period=', self.anita).json()
        self.assertFalse(d['fees'])
        self.assertNotIn('rev', d['rows'][0])
        self.assertNotIn('rev', [c['key'] for c in d['columns']])

    def test_billing_board_also_lists_agent_closings(self):
        self.paid_case()
        d = self.get('boards/billing?period=').json()
        self.assertEqual(d['agents'][0]['close'], 1)
        self.assertEqual(d['agents'][0]['rev'], 100)

    def test_process_and_support_boards(self):
        case = self.paid_case()
        CaseReview.objects.create(case=case, by=self.process, result='approved')
        CaseReview.objects.create(case=case, by=self.process, result='returned')
        r = self.get('boards/process?period=').json()['rows'][0]
        self.assertEqual((r['done'], r['appr'], r['ret'], r['rate']), (2, 1, 1, 50))
        now = timezone.now()
        t = Ticket.objects.create(lead=self.lead_a, subject='x', channel='Portal', category='Other', source='client', owner=self.support, first_response_at=now - timedelta(minutes=50))
        Ticket.objects.filter(pk=t.pk).update(status='closed', closed_at=now, created_at=now - timedelta(hours=1), csat=5)
        s = self.get('boards/support?period=').json()['rows'][0]
        self.assertEqual((s['res'], s['csat'], s['rate']), (1, 5.0, 100))
        self.assertEqual(round(s['fr']), 10)

    def test_ranking_orders_rows(self):
        d = self.get('boards/agents?rank=calls').json()
        self.assertEqual(d['rank'], 'calls')
        self.assertEqual(self.get('boards/agents?rank=hack').json()['rank'], 'conv')

    def test_team_report_is_owner_only_and_downloads_to_excel(self):
        self.paid_case()
        self.assertEqual(self.get('owner/team-report', self.hr_person).status_code, 403)
        self.assertEqual(self.get('owner/team-report', self.anita).status_code, 403)
        d = self.get('owner/team-report?period=').json()
        self.assertEqual([t['team'] for t in d['teams']], ['agents', 'billing', 'process', 'cpa', 'support'])
        self.assertEqual(d['teams'][0]['total']['links'], 1)
        self.assertEqual(d['season'][0]['v'], 1)
        r = self.get('owner/team-report?period=7&export=xlsx')
        self.assertEqual(r.status_code, 200)
        self.assertIn('spreadsheetml', r['Content-Type'])
        self.assertTrue(AuditEntry.objects.filter(action='owner.team_report').exists())

    def test_health_score_mixes_attendance_output_and_overdue_work(self):
        from cases.models import Case
        Case.objects.filter(pk=self.paid_case().pk).update(file_no='TP-1')
        now = timezone.now()
        for i in range(22):
            Attendance.objects.create(profile=self.anita, date=date.today() - timedelta(days=i), clock_in=now - timedelta(days=i, hours=8), clock_out=now - timedelta(days=i))
        rows = {r['name']: r for r in self.get('owner/health').json()['rows']}
        a = rows['Anita K.']
        self.assertEqual((a['days'], a['att_score'], a['out_score'], a['back_score']), (22, 100, 100, 100))
        self.assertEqual(a['score'], 100)
        from work.models import Task
        Task.objects.create(title='late', assignee=self.anita, due_at=now - timedelta(days=1))
        Task.objects.create(title='late2', assignee=self.anita, due_at=now - timedelta(days=1))
        a = {r['name']: r for r in self.get('owner/health').json()['rows']}['Anita K.']
        self.assertEqual((a['overdue'], a['back_score'], a['score']), (2, 70, 94))
        self.assertEqual(self.get('owner/health', self.anita).status_code, 403)

    def test_process_without_fee_access_still_sees_how_many_files_were_reviewed(self):
        case = self.paid_case()
        CaseReview.objects.create(case=case, by=self.process, result='approved')
        d = self.get('boards/process?period=', self.process).json()
        self.assertFalse(d['fees'])
        self.assertEqual(d['rows'][0]['done'], 1)
        self.assertIn('done', [c['key'] for c in d['columns']])
        self.assertEqual(d['rank'], 'done')
        self.assertEqual(d['kpis'][0]['v'], 1)


class AllBoardsTests(BoardTests):
    """Owner → Leaderboards: the top three of every team at a glance."""

    def test_the_owner_sees_a_card_per_team_and_only_the_owner_may(self):
        self.paid_case()
        d = self.get('boards/all').json()
        self.assertEqual([c['title'] for c in d['cards']], ['Agents · converted to cases', 'Agents · revenue', 'Support · tickets resolved', 'Billing · closings',
                                                          'Process · files reviewed', 'CPA · returns filed'])
        self.assertTrue(all(len(c['rows']) <= 3 for c in d['cards']))
        self.assertEqual(self.get('boards/all?period=7').json()['period'], '7')
        for who in (self.anita, self.support, self.compliance):
            self.assertEqual(self.get('boards/all', who).status_code, 403)


class PersonPopupTests(HrTestCase):
    """Owner clicks a person on Team report, Employee health or Scorecards: numbers, attendance, tasks and recent work."""
    get = BoardTests.get
    paid_case = BoardTests.paid_case

    def test_an_agents_numbers_attendance_tasks_and_recent_work(self):
        from cases.models import CaseEvent
        from work.models import Task
        now = timezone.now()
        case = self.paid_case()
        CaseEvent.objects.create(case=case, kind='agent', by=self.anita, text='Sent the document link')
        Attendance.objects.create(profile=self.anita, date=timezone.localdate(), clock_in=now - timedelta(hours=2), late_minutes=15)
        Task.objects.create(title='Call back', assignee=self.anita, due_at=now - timedelta(hours=1))
        Task.objects.create(title='Later', assignee=self.anita, due_at=now + timedelta(days=1))
        d = self.get(f'owner/people/{self.anita.pk}').json()
        self.assertEqual((d['name'], d['team']), ('Anita K.', 'Agents'))
        nums = {n['key']: n['value'] for n in d['numbers']}
        self.assertEqual((nums['links'], nums['rev']), (1, 100.0))
        self.assertEqual((d['today']['state'], d['today']['late']), ('working', 15))
        self.assertEqual((d['month']['days'], d['month']['late']), (1, 1))
        self.assertEqual((d['open_tasks'], d['overdue']), (2, 1))
        self.assertEqual(d['recent'][0], {'case': case.case_id, 'client': self.lead_a.name, 'text': 'Sent the document link', 'at': d['recent'][0]['at']})

    def test_someone_not_clocked_in_and_without_a_team_board(self):
        d = self.get(f'owner/people/{self.hr_person.pk}').json()
        self.assertEqual((d['numbers'], d['today']['state'], d['recent']), ([], 'none', []))

    def test_only_the_owner_and_never_a_client(self):
        self.assertEqual(self.get(f'owner/people/{self.anita.pk}', self.anita).status_code, 403)
        self.assertEqual(self.get(f'owner/people/{self.anita.pk}', self.support).status_code, 403)
        self.assertEqual(self.get('owner/people/999999').status_code, 404)
        client = self.person(Role.CLIENT, 'Kavita C.')
        self.assertEqual(self.get(f'owner/people/{client.pk}').status_code, 404)


class ConversionRateTests(HrTestCase):
    """Conversion = of the new leads in the period, how many became cases. Old leads converting now count as converted, not in the rate."""

    def test_old_leads_converting_now_cannot_push_the_rate_over_100(self):
        from cases.models import Case
        from leads.models import Lead
        Lead.objects.filter(owner=self.anita).update(created_at=timezone.now() - timedelta(days=90))
        old = Lead.objects.filter(owner=self.anita).first()
        case = case_services.get_or_create_case(old, self.anita, '1040')[0]
        Case.objects.filter(pk=case.pk).update(file_no='TP-9001')
        new = Lead.objects.create(name='New Lead', phone='2145550199', email='new@example.com', source=old.source, owner=self.anita)
        r = next(x for x in self.as_(self.owner).get('/api/boards/agents?period=30').json()['rows'] if x['id'] == self.anita.pk)
        self.assertEqual((r['leads'], r['conv'], r['rate']), (1, 1, 0.0))  # before: 1 / 1 = 100%, and more old conversions went past 100
        case2 = case_services.get_or_create_case(new, self.anita, '1040')[0]
        Case.objects.filter(pk=case2.pk).update(file_no='TP-9002')
        r = next(x for x in self.as_(self.owner).get('/api/boards/agents?period=30').json()['rows'] if x['id'] == self.anita.pk)
        self.assertEqual((r['leads'], r['conv'], r['rate']), (1, 2, 100.0))
