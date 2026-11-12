from unittest import mock

from accounts.models import RolePermissions
from audit.models import AuditEntry
from leads.test_api import LeadApiTestCase

from .models import Article, MessageTemplate


def tpl(**over):
    return {'name': 'First contact', 'channel': 'sms', 'category': 'Introduction', 'teams': ['caller', 'support'],
            'subject': '', 'body': 'Hi {{first_name}}, this is {{sender_name}} from {{company}}.', 'status': 'active', **over}


class TemplateTestCase(LeadApiTestCase):
    def create(self, who=None, **over):
        r = self.as_(who or self.owner).post('/api/templates', tpl(**over), format='json')
        self.assertEqual(r.status_code, 201, r.content)
        return r.json()


class ManagingTemplatesTests(TemplateTestCase):
    def test_owner_creates_edits_and_deletes(self):
        t = self.create()
        self.assertEqual((t['id'], t['state'], t['approval']), (f'TPL-{MessageTemplate.objects.get().pk}', 'channel_off', None))
        r = self.as_(self.owner).put(f"/api/templates/{t['id']}", tpl(name='Renamed', teams=['support']), format='json')
        self.assertEqual((r.status_code, r.json()['name'], r.json()['teams']), (200, 'Renamed', ['support']))
        self.assertEqual(self.as_(self.owner).delete(f"/api/templates/{t['id']}").status_code, 204)
        self.assertFalse(MessageTemplate.objects.exists())

    def test_nobody_else_can_change_templates_by_default(self):
        t = self.create()
        for who in (self.support, self.anita, self.process, self.compliance, self.cpa):
            c = self.as_(who)
            self.assertEqual(c.post('/api/templates', tpl(), format='json').status_code, 403, who.role)
        for who in (self.support, self.compliance):
            c = self.as_(who)
            self.assertEqual(c.put(f"/api/templates/{t['id']}", tpl(name='Hacked'), format='json').status_code, 403, who.role)
            self.assertEqual(c.delete(f"/api/templates/{t['id']}").status_code, 403, who.role)
            self.assertEqual(c.post(f"/api/templates/{t['id']}/duplicate").status_code, 403, who.role)
        self.assertEqual(MessageTemplate.objects.get().name, 'First contact')

    def test_roles_screen_switch_lets_support_manage(self):
        RolePermissions.objects.create(role='support', changes={'tpl.manage': True})
        self.assertEqual(self.as_(self.support).post('/api/templates', tpl(), format='json').status_code, 201)

    def test_bad_input_is_refused(self):
        bad = [dict(name=' '), dict(channel='fax'), dict(category='Nope'), dict(teams=['hr']), dict(teams=[]), dict(body=' '),
               dict(status='gone'), dict(channel='email', subject=''), dict(body='Hi {{nickname}}'),
               dict(body='Your SSN is 123-45-6789'), dict(subject='x', channel='email', body='acct 0012345678901234')]
        for over in bad:
            self.assertEqual(self.as_(self.owner).post('/api/templates', tpl(**over), format='json').status_code, 400, over)
        self.assertFalse(MessageTemplate.objects.exists())

    def test_email_keeps_its_subject_others_drop_it(self):
        self.assertEqual(self.create(channel='email', subject='Hello')['subject'], 'Hello')
        self.assertEqual(self.create(channel='sms', subject='Ignored')['subject'], '')

    def test_duplicate_is_a_draft_copy(self):
        t = self.create(channel='whatsapp')
        r = self.as_(self.owner).post(f"/api/templates/{t['id']}/duplicate")
        self.assertEqual(r.status_code, 201)
        self.assertEqual((r.json()['name'], r.json()['status'], r.json()['approval'], r.json()['uses']), ('First contact (copy)', 'draft', 'pending', 0))


class WhatsAppApprovalTests(TemplateTestCase):
    def test_new_whatsapp_templates_wait_for_approval(self):
        t = self.create(channel='whatsapp')
        self.assertEqual((t['approval'], t['state']), ('pending', 'awaiting_approval'))

    def test_approve_then_edit_needs_approval_again(self):
        t = self.create(channel='whatsapp')
        r = self.as_(self.owner).post(f"/api/templates/{t['id']}/approve")
        self.assertEqual(r.json()['approval'], 'approved')
        same = self.as_(self.owner).put(f"/api/templates/{t['id']}", tpl(channel='whatsapp', name='Just renamed'), format='json')
        self.assertEqual(same.json()['approval'], 'approved')  # same words: still approved
        changed = self.as_(self.owner).put(f"/api/templates/{t['id']}", tpl(channel='whatsapp', body='New words {{first_name}}'), format='json')
        self.assertEqual(changed.json()['approval'], 'pending')

    def test_only_whatsapp_needs_approval_and_only_managers_approve(self):
        sms = self.create(channel='sms')
        self.assertEqual(self.as_(self.owner).post(f"/api/templates/{sms['id']}/approve").status_code, 400)
        wa = self.create(channel='whatsapp')
        self.assertEqual(self.as_(self.support).post(f"/api/templates/{wa['id']}/approve").status_code, 403)

    def test_moving_to_whatsapp_and_away(self):
        t = self.create(channel='sms')
        r = self.as_(self.owner).put(f"/api/templates/{t['id']}", tpl(channel='whatsapp'), format='json')
        self.assertEqual(r.json()['approval'], 'pending')
        r = self.as_(self.owner).put(f"/api/templates/{t['id']}", tpl(channel='sms'), format='json')
        self.assertIsNone(r.json()['approval'])


class WhoSeesTemplatesTests(TemplateTestCase):
    def setUp(self):
        super().setUp()
        self.agents = self.create(name='For agents', teams=['caller'])
        self.supports = self.create(name='For support', teams=['support'])
        self.draft = self.create(name='Draft one', teams=['caller'], status='draft')

    def names(self, who):
        return {t['name'] for t in self.as_(who).get('/api/templates').json()['templates']}

    def test_owner_and_compliance_see_everything(self):
        everything = {'For agents', 'For support', 'Draft one'}
        self.assertEqual(self.names(self.owner), everything)
        self.assertEqual(self.names(self.compliance), everything)
        data = self.as_(self.compliance).get('/api/templates').json()
        self.assertEqual((data['can_manage'], data['read_only']), (False, True))

    def test_teams_see_only_their_active_templates(self):
        self.assertEqual(self.names(self.anita), {'For agents'})
        self.assertEqual(self.names(self.support), {'For support'})
        self.assertEqual(self.names(self.process), set())

    def test_roles_without_the_use_switch_see_none(self):
        self.assertEqual(self.names(self.cpa), set())
        RolePermissions.objects.create(role='caller', changes={'tpl.use': False})
        self.assertEqual(self.names(self.anita), set())

    def test_hidden_template_is_not_found(self):
        self.assertEqual(self.as_(self.anita).put(f"/api/templates/{self.supports['id']}", tpl(), format='json').status_code, 404)
        self.assertEqual(self.as_(self.anita).post(f"/api/templates/{self.draft['id']}/approve").status_code, 404)

    def test_sign_in_and_two_factor_needed(self):
        self.client.credentials()
        self.assertEqual(self.client.get('/api/templates').status_code, 401)
        self.assertEqual(self.as_(self.owner, aal='aal1').get('/api/templates').status_code, 403)


class ChannelStatusTests(TemplateTestCase):
    def test_whatsapp_and_sms_are_never_connected_yet(self):
        ch = self.as_(self.owner).get('/api/templates').json()['channels']
        self.assertFalse(ch['whatsapp']['connected'])
        self.assertFalse(ch['sms']['connected'])

    def test_email_is_connected_only_with_a_real_mail_account(self):
        with self.settings(EMAIL_HOST_USER='', EMAIL_BACKEND='django.core.mail.backends.smtp.EmailBackend'):
            self.assertFalse(self.as_(self.owner).get('/api/templates').json()['channels']['email']['connected'])
        with self.settings(EMAIL_HOST_USER='a@b.test', EMAIL_BACKEND='django.core.mail.backends.console.EmailBackend'):
            self.assertFalse(self.as_(self.owner).get('/api/templates').json()['channels']['email']['connected'])
        with self.settings(EMAIL_HOST_USER='a@b.test', EMAIL_BACKEND='django.core.mail.backends.smtp.EmailBackend'):
            self.create(channel='email', subject='Hi', name='Mail one')
            data = self.as_(self.owner).get('/api/templates').json()
            self.assertTrue(data['channels']['email']['connected'])
            self.assertEqual(data['templates'][0]['state'], 'active')
            self.assertEqual(data['channels']['email']['account'], 'a@b.test')
            # the account is shown to managers only
            self.create(channel='email', subject='Hi', name='Mail two', teams=['caller'])
            self.assertEqual(self.as_(self.anita).get('/api/templates').json()['channels']['email']['account'], '')

    def test_draft_state_wins(self):
        self.assertEqual(self.create(status='draft')['state'], 'draft')


class ArticleTests(LeadApiTestCase):
    def post(self, who, **over):
        return self.as_(who).post('/api/articles', {'title': 'What is FBAR?', 'body': 'Foreign account report.', **over}, format='json')

    def test_support_and_owner_manage_articles(self):
        r = self.post(self.support, hindi=True)
        self.assertEqual((r.status_code, r.json()['languages']), (201, 'EN, HI'))
        aid = r.json()['id']
        r = self.as_(self.owner).put(f'/api/articles/{aid}', {'title': 'FBAR explained', 'body': 'New text.'}, format='json')
        self.assertEqual((r.json()['title'], r.json()['languages']), ('FBAR explained', 'EN'))
        self.assertEqual(self.as_(self.support).delete(f'/api/articles/{aid}').status_code, 204)
        self.assertFalse(Article.objects.exists())

    def test_an_article_has_a_category_and_a_hindi_answer_and_counts_its_uses(self):
        r = self.post(self.support, category='Refunds', body_hi='रिफंड 2–3 सप्ताह में आता है।')
        self.assertEqual(r.status_code, 201, r.content)
        a = r.json()
        self.assertEqual((a['category'], a['languages'], a['body_hi'][:6]), ('Refunds', 'EN, HI', 'रिफंड '))
        self.assertEqual(self.as_(self.support).post(f"/api/articles/{a['id']}/use").json()['uses'], 1)
        self.assertEqual(self.as_(self.support).post(f"/api/articles/{a['id']}/use").json()['uses'], 2)
        self.assertEqual(self.as_(self.compliance).post(f"/api/articles/{a['id']}/use").json()['uses'], 3)  # anyone who may read can count a use
        self.assertEqual(self.as_(self.anita).post(f"/api/articles/{a['id']}/use").status_code, 403)
        self.assertIn('Refunds', self.as_(self.support).get('/api/articles').json()['categories'])
        self.assertEqual(self.post(self.support, category='Weather').status_code, 400)
        self.assertEqual(self.post(self.support, body_hi='SSN 123-45-6789').status_code, 400)

    def test_compliance_reads_but_cannot_change(self):
        aid = self.post(self.support).json()['id']
        self.assertEqual(len(self.as_(self.compliance).get('/api/articles').json()['articles']), 1)
        self.assertEqual(self.as_(self.compliance).get('/api/articles').json()['can_manage'], False)
        self.assertEqual(self.post(self.compliance).status_code, 403)
        self.assertEqual(self.as_(self.compliance).delete(f'/api/articles/{aid}').status_code, 403)

    def test_other_roles_cannot_open_it(self):
        for who in (self.anita, self.process, self.cpa):
            self.assertEqual(self.as_(who).get('/api/articles').status_code, 403, who.role)
            self.assertEqual(self.post(who).status_code, 403, who.role)
        self.assertFalse(Article.objects.exists())

    def test_bad_articles_are_refused(self):
        for over in (dict(title='x'), dict(body=' '), dict(body='SSN 123-45-6789')):
            self.assertEqual(self.post(self.support, **over).status_code, 400, over)
        self.assertEqual(self.as_(self.support).put('/api/articles/999', {'title': 'Title', 'body': 'b'}, format='json').status_code, 404)

    def test_most_used_first(self):
        Article.objects.create(title='Quiet', body='b', uses=1)
        Article.objects.create(title='Popular', body='b', uses=40)
        titles = [a['title'] for a in self.as_(self.support).get('/api/articles').json()['articles']]
        self.assertEqual(titles, ['Popular', 'Quiet'])


class AuditTests(TemplateTestCase):
    def test_changes_are_logged_without_message_text(self):
        t = self.create(channel='whatsapp', body='Secret wording {{first_name}}')
        c = self.as_(self.owner)
        c.put(f"/api/templates/{t['id']}", tpl(channel='whatsapp', name='Renamed'), format='json')
        c.post(f"/api/templates/{t['id']}/approve")
        c.post(f"/api/templates/{t['id']}/duplicate")
        c.delete(f"/api/templates/{t['id']}")
        self.as_(self.support).post('/api/articles', {'title': 'An article', 'body': 'Private answer'}, format='json')
        actions = list(AuditEntry.objects.filter(action__regex=r'^(template|article)\.').order_by('id').values_list('action', flat=True))
        self.assertEqual(actions, ['template.create', 'template.update', 'template.approve', 'template.create', 'template.delete', 'article.create'])
        self.assertFalse(AuditEntry.objects.filter(record__contains='Secret').exists())
        self.assertFalse(AuditEntry.objects.filter(record__contains='Private').exists())
