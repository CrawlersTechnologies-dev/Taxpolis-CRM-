"""Every role opens every screen and every list the screens read, and nothing may fail with a server error (5xx).
A role may be refused (403) a screen or list that is not theirs; what must never happen is a crash."""
from accounts.models import Role
from accounts.navigation import SCREENS
from cases.models import Case, CaseStatus
from cases.test_api import CaseApiTestCase
from leads.models import Lead

LISTS = [
    '/api/me', '/api/me/security', '/api/work/home', '/api/work/notifications', '/api/work/badges', '/api/staff', '/api/quick-links', '/api/templates', '/api/articles',
    '/api/leads', '/api/leads/meta', '/api/leads/dialer', '/api/leads/dialer?lists=new,callback', '/api/leads/agent-referrals',
    '/api/cases', '/api/cases/meta', '/api/cases/cpa-flags', '/api/cases/review-stats', '/api/cases?status=submitted,returned,resubmission',
    '/api/cases?exclude=closed&counts=1', '/api/cases?chip=mine&counts=1', '/api/cases?status=closed&page=1&page_size=25&sort=newest',
    '/api/billing/summary', '/api/billing/referrals', '/api/tickets', '/api/tickets/meta', '/api/tickets/dialer', '/api/tickets/leads', '/api/support/calls',
    '/api/inhouse/meta', '/api/conversations', '/api/whatsapp/inbox', '/api/chat/channels', '/api/chat/people', '/api/chat/staff-dms', '/api/telephony/status',
    '/api/compliance/overview', '/api/compliance/comms', '/api/compliance/lead-watch', '/api/compliance/response-sla', '/api/compliance/review', '/api/compliance/archive',
    '/api/compliance/incidents', '/api/compliance/signins', '/api/compliance/warnings', '/api/compliance/warnings/mine', '/api/compliance/agents',
    '/api/hr/overview', '/api/hr/employees', '/api/hr/letters', '/api/hr/payroll', '/api/hr/advances', '/api/hr/appraisals', '/api/hr/breaks', '/api/hr/leave',
    '/api/hr/live', '/api/hr/shifts', '/api/hr/incentives', '/api/hr/me/attendance', '/api/hr/me/hr', '/api/hr/attendance-rules',
    '/api/owner/dashboard', '/api/owner/daily', '/api/owner/health', '/api/owner/scorecards', '/api/owner/client-activity',
    '/api/admin/case-rules', '/api/admin/cpa-files', '/api/admin/cpa-firms', '/api/admin/doc-fields', '/api/admin/doc-links', '/api/admin/filed-archive', '/api/admin/lead-sources',
    '/api/admin/login-alerts', '/api/admin/phone-visibility', '/api/admin/portal', '/api/admin/referral-rules', '/api/admin/roles', '/api/admin/security', '/api/admin/visibility',
    '/api/audit', '/api/audit/verify',
]
STAFF = [Role.OWNER, Role.CALLER, Role.PROCESS, Role.CPA, Role.BILLING, Role.SUPPORT, Role.COMPLIANCE, Role.HR]


class RoleSweepTests(CaseApiTestCase):
    # Only the fixtures of the base class are wanted here, not its own tests.
    locals().update({name: None for name in dir(CaseApiTestCase) if name.startswith('test_')})

    def setUp(self):
        super().setUp()
        self.people = {Role.OWNER: self.owner, Role.CALLER: self.anita, Role.PROCESS: self.process, Role.CPA: self.cpa, Role.COMPLIANCE: self.compliance}
        for role in (Role.BILLING, Role.SUPPORT, Role.HR):
            self.people[role] = self.person(role, f'{role} person')
        # cases at several stages, so every list has something to show
        for i, st in enumerate([CaseStatus.SUBMITTED, CaseStatus.CPA_REVIEW, CaseStatus.BILLING, CaseStatus.PAID, CaseStatus.ESIGN, CaseStatus.FILED, CaseStatus.CLOSED]):
            lead = Lead.objects.create(name=f'Sweep {i}', phone=f'51255507{i:02d}', phone_key=f'51255507{i:02d}', email=f's{i}@x.com', source=self.mt, owner=self.anita)
            Case.objects.create(case_id=f'TX-97{i:02d}', lead=lead, agent=self.anita, status=st, tax_year=2025, review_cpa=self.cpa, exec_cpa=self.cpa, file_no=f'TP-09{i:02d}')

    def test_no_role_crashes_on_any_screen_or_list(self):
        crashes, report = [], []
        for role in STAFF:
            api = self.as_(self.people[role])
            ok = refused = 0
            for path in LISTS + [f'/api/screens/{s}' for s in SCREENS] + ['/api/cases/TX-9701', f'/api/leads/{self.lead_a.lead_id}', '/api/cases/TX-9703/activity']:
                r = api.get(path)
                if r.status_code >= 500:
                    crashes.append(f'{role} {path} -> {r.status_code}')
                ok += r.status_code == 200
                refused += r.status_code in (401, 403, 404)
            report.append(f'{role}: {ok} opened, {refused} refused')
        print('\n' + '\n'.join(report))
        self.assertEqual(crashes, [], 'server errors:\n' + '\n'.join(crashes))

    def ids(self, who, path):
        return sorted(c['id'] for c in self.as_(who).get(path).json()['results'])

    def test_each_team_sees_the_cases_that_are_theirs(self):
        self.assertEqual(self.ids(self.people[Role.PROCESS], '/api/cases?status=submitted,returned,resubmission'), ['TX-9700'])  # the Document review queue
        self.assertIn('TX-9701', self.ids(self.cpa, '/api/cases?status=cpa_review'))  # the CPA's estimates to prepare
        self.assertEqual(self.ids(self.people[Role.BILLING], '/api/cases?status=billing'), ['TX-9702'])
        self.assertEqual(self.ids(self.people[Role.SUPPORT], '/api/cases?status=esign'), ['TX-9704'])
        self.assertEqual(self.ids(self.owner, '/api/cases?status=closed'), ['TX-9706'])
        mine = self.ids(self.anita, '/api/cases')
        self.assertTrue({f'TX-97{i:02d}' for i in range(7)} <= set(mine))  # the agent sees the cases of their own leads
        self.assertFalse([i for i in self.ids(self.rahul, '/api/cases') if i.startswith('TX-97')])  # another agent sees none of them
        self.assertEqual(self.as_(self.people[Role.HR]).get('/api/cases').status_code, 200)
        self.assertEqual(self.ids(self.people[Role.HR], '/api/cases'), [])  # HR has no case access
