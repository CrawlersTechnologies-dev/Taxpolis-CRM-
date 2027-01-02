"""The step-by-step client sign-up (client, 31 Dec 2026): questions first, then the email code; the answers follow the client."""
import json

from django.core import mail

from billing.models import ReferralRule
from cases import services
from leads.models import Lead
from questionnaire.models import Questionnaire

from .models import Signup, SignupRequest
from .test_signup import FORM, SignupBase

ANSWERS = {'tax_year': '2025', 'marital': 'married_kids', 'immigration': 'visa', 'visa_type': 'H4 EAD', 'citizenship': 'India',
           'state': 'Texas', 'moved_states': True, 'spouse_visa': 'H1B', 'spouse_tin': 'yes',
           'income': ['w2', 'interest', 'india_accounts', 'made-up'], 'expenses': ['ira_hsa', 'tuition']}
STEPS = {k: v for k, v in FORM.items() if k not in ('visa', 'state')}


class OnboardingTests(SignupBase):
    def ask_steps(self, **answers):
        return self.public.post('/api/portal/signup/request', {**STEPS, 'answers': {**ANSWERS, **answers}}, format='json')

    def test_the_answers_set_the_lead_and_reach_the_agent_and_the_questionnaire(self):
        self.assertEqual(self.ask_steps().status_code, 200)
        self.assertEqual(SignupRequest.objects.get().answers['income'], ['w2', 'interest', 'india_accounts'])  # unknown choices dropped
        r = self.verify()
        self.assertEqual(r.status_code, 200, r.content)
        lead = Lead.objects.get()
        self.assertEqual((lead.visa, lead.state), ('H4 EAD', 'Texas'))
        self.assertEqual(Signup.objects.get().answers['marital'], 'married_kids')
        rows = dict(self.call(self.owner, 'get', f'/api/leads/{lead.lead_id}').json()['signup_answers'])
        self.assertEqual(rows['Marital status'], 'Married with children or dependents')
        self.assertIn('India bank or demat accounts', rows['Income'])
        self.assertIn('moved states', rows['State on 31 Dec'])
        case, _ = services.get_or_create_case(lead, self.agent)
        q = json.loads(Questionnaire.objects.get(case=case).answers)
        self.assertEqual({k: q.get(k) for k in ('marital', 'visa', 'spouse_visa', 'has_dependents', 'interest', 'foreign_accounts', 'ira', 'hsa', 'education', 'state')},
                         {'marital': 'Married', 'visa': 'H-4', 'spouse_visa': 'H-1B', 'has_dependents': 'yes', 'interest': 'yes',
                          'foreign_accounts': 'yes', 'ira': 'yes', 'hsa': 'yes', 'education': 'yes', 'state': 'Texas'})
        self.assertNotIn('stocks', q)  # not picked: left for the client or agent, never assumed "no"
        # and Take details / the client's questionnaire page open with them filled in
        page = self.call(self.agent, 'get', f'/api/cases/{case.case_id}/questionnaire').json()['questionnaire']
        self.assertIn({'label': 'Marital status', 'value': 'Married'}, page['sections'][0]['rows'])

    def test_answers_are_checked(self):
        r = self.ask_steps(marital='complicated')
        self.assertEqual((r.status_code, r.json()['field']), (400, 'answers'))
        self.assertEqual(self.ask_steps(income=[]).json()['detail'], 'Pick at least one kind of income.')
        self.assertEqual(self.ask_steps(immigration='visa', visa_type='Z-9').status_code, 400)
        self.ask_steps(immigration='nri', visa_type=None, state=None)
        self.verify()
        self.assertEqual(Lead.objects.get().visa, 'NRI')
        self.assertEqual(len(mail.outbox), 1)

    def test_the_old_one_page_form_still_works(self):
        self.assertEqual(self.ask().status_code, 200)
        self.assertEqual(self.verify().status_code, 200)
        self.assertEqual(Signup.objects.get().answers, {})

    def test_offer_is_the_referral_discount_and_feedback_is_kept(self):
        ReferralRule.objects.update_or_create(pk=1, defaults={'friend_off': 20})
        self.assertEqual(self.public.get('/api/portal/signup/offer').json()['friend_off'], '20')
        self.ask_steps()
        token = self.verify().json()['token']
        bad = self.public.post('/api/portal/signup/feedback', {'rating': 'meh'}, format='json', HTTP_AUTHORIZATION='Bearer ' + token)
        self.assertEqual(bad.status_code, 400)
        self.public.post('/api/portal/signup/feedback', {'rating': 'love', 'note': 'Easy'}, format='json', HTTP_AUTHORIZATION='Bearer ' + token)
        s = Signup.objects.get()
        self.assertEqual((s.feedback, s.feedback_note), ('love', 'Easy'))
        self.assertEqual(self.call(self.agent, 'post', '/api/portal/signup/feedback', {'rating': 'hate'}).status_code, 403)
        detail = self.call(self.owner, 'get', f'/api/admin/signups/{s.lead.lead_id}').json()
        self.assertIn(['Sign-up experience', 'Loved it'], detail['answers'])

    def test_an_existing_client_who_starts_signing_up_can_sign_in_with_the_code(self):
        self.ask_steps()
        self.verify()
        self.public.credentials()
        from signin.models import AuthEvent
        from django.utils import timezone
        from datetime import timedelta
        AuthEvent.objects.update(at=timezone.now() - timedelta(minutes=5))  # past the one-code-a-minute limit
        self.assertEqual(self.ask_steps().status_code, 200)  # the same email again: a normal sign-in code is sent
        code = __import__('re').search(r'\b(\d{6})\b', mail.outbox[-1].body).group(1)
        r = self.verify(code=code)
        self.assertEqual((r.status_code, r.json().get('role')), (200, 'client'), r.content)
        self.assertEqual(Lead.objects.count(), 1)


class AnswersVisibilityTests(OnboardingTests.__bases__[0]):
    """Client, 31 Dec 2026: the Owner decides per team whether staff see the sign-up answers or only the regular details."""

    def test_the_owner_can_hide_the_answers_from_agents(self):
        self.public.post('/api/portal/signup/request', {**STEPS, 'answers': ANSWERS}, format='json')
        self.verify()
        lead = Lead.objects.get()
        lead.owner = self.agent
        lead.save()
        see = lambda who: self.call(who, 'get', f'/api/leads/{lead.lead_id}').json()
        self.assertTrue(see(self.agent)['signup_answers'])  # shown until the Owner says otherwise
        teams = {t['role']: t for t in self.call(self.owner, 'get', '/api/admin/phone-visibility').json()['teams']}
        self.assertTrue(teams['caller']['signup_answers'])
        self.assertEqual(self.call(self.agent, 'put', '/api/admin/phone-visibility', {'role': 'caller', 'signup_answers': False}).status_code, 403)
        r = self.call(self.owner, 'put', '/api/admin/phone-visibility', {'role': 'caller', 'signup_answers': False})
        self.assertEqual(r.status_code, 200, r.content)
        agent_view = see(self.agent)
        self.assertEqual(agent_view['signup_answers'], [])
        self.assertEqual((agent_view['name'], agent_view['email'], agent_view['visa'], agent_view['state']), ('Aditi Rao', 'aditi@example.com', 'H4 EAD', 'Texas'))  # the regular details stay
        self.assertTrue(see(self.owner)['signup_answers'])
        self.call(self.owner, 'put', '/api/admin/phone-visibility', {'role': 'caller', 'signup_answers': True})
        self.assertTrue(see(self.agent)['signup_answers'])
