import re

from django.conf import settings
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from accounts.models import Role
from accounts.roleperms import has
from audit import core as audit
from securedata.scan import sensitive_kind

from .models import CATEGORIES, CHANNELS, PLACEHOLDERS, TEAMS, Article, MessageTemplate

_TOKEN = re.compile(r'\{\{\s*(\w+)\s*\}\}')


# ---- who may do what ----

def can_manage_templates(profile):
    return has(profile, 'tpl.manage')


def can_see_all_templates(profile):
    return can_manage_templates(profile) or profile.role == Role.COMPLIANCE


def visible_templates(profile, queryset):
    """Everything for managers and Compliance; others get the active templates made for their team."""
    if can_see_all_templates(profile):
        return queryset
    if has(profile, 'tpl.use'):
        return [t for t in queryset.filter(status=MessageTemplate.Status.ACTIVE) if profile.role in t.teams]
    return []


def can_manage_articles(profile):
    return has(profile, 'mod.support')


def can_read_articles(profile):
    return can_manage_articles(profile) or profile.role == Role.COMPLIANCE


# ---- channels ----

def channel_status():
    """Which channels can really send. Email goes out through the configured mail account; WhatsApp and
    SMS have no provider connected yet, so templates for them are saved but can't be sent."""
    email_on = bool(settings.EMAIL_HOST_USER) and 'smtp' in settings.EMAIL_BACKEND
    from telephony import provider
    from . import invytra
    _sms = provider.status()
    whatsapp_on = invytra.configured()
    return {
        'email': {'connected': email_on, 'name': 'Gmail / SMTP', 'account': settings.EMAIL_HOST_USER or ''},
        'whatsapp': {'connected': whatsapp_on, 'name': 'WhatsApp (Invytra)' if whatsapp_on else 'WhatsApp Business API',
                     'account': ('+' + invytra.digits(settings.INVYTRA_NUMBER)) if whatsapp_on and settings.INVYTRA_NUMBER else ''},
        'sms': {'connected': _sms['ready'], 'name': _sms['name'] if _sms['ready'] else 'SMS gateway', 'account': _sms['number']},
    }


def state_of(template, channels):
    if template.status == MessageTemplate.Status.DRAFT:
        return 'draft'
    if template.channel == 'whatsapp' and template.approval == MessageTemplate.Approval.REJECTED:
        return 'rejected'
    if template.channel == 'whatsapp' and template.approval != MessageTemplate.Approval.APPROVED:
        return 'awaiting_approval'
    return 'active' if channels[template.channel]['connected'] else 'channel_off'


# ---- templates ----

def _clean_template(data):
    name = (data.get('name') or '').strip()
    body = (data.get('body') or '').strip()
    subject = (data.get('subject') or '').strip()
    channel, category, status = data.get('channel'), data.get('category'), data.get('status') or 'active'
    teams = [t for t in TEAMS if t in (data.get('teams') or [])]
    if len(name) < 2:
        raise ValidationError('Name the template.')
    if channel not in CHANNELS:
        raise ValidationError('Choose a channel.')
    if category not in CATEGORIES:
        raise ValidationError('Choose a category.')
    if status not in ('active', 'draft'):
        raise ValidationError('Choose a status.')
    if not teams:
        raise ValidationError('Choose at least one team.')
    if not body:
        raise ValidationError('Write the message.')
    if channel == 'email' and not subject:
        raise ValidationError('Add a subject for the email.')
    if channel != 'email':
        subject = ''
    unknown = sorted({m for m in _TOKEN.findall(body + ' ' + subject) if m not in PLACEHOLDERS})
    if unknown:
        raise ValidationError('Unknown placeholder: ' + ', '.join('{{' + u + '}}' for u in unknown))
    for text in (name, subject, body):
        kind = sensitive_kind(text)
        if kind:
            raise ValidationError(f'The template seems to contain a {kind}. Remove it: templates are for everyone to use.')
    return dict(name=name, channel=channel, category=category, teams=teams, subject=subject, body=body, status=status)


def _require_manage(profile):
    if not can_manage_templates(profile):
        raise PermissionDenied('Only people allowed to manage templates can do this.')


def create_template(request, by, data):
    _require_manage(by)
    clean = _clean_template(data)
    template = MessageTemplate.objects.create(
        **clean, created_by=by, approval='pending' if clean['channel'] == 'whatsapp' else None)
    audit.record(request, 'template.create', 'Created a message template', f'{template.code} · {template.name}')
    return template


def update_template(request, by, template, data):
    _require_manage(by)
    clean = _clean_template(data)
    if template.provider_key and (clean['body'] != template.body or clean['channel'] != 'whatsapp'):
        raise ValidationError('This template comes from Invytra. Change its words there, then press “Fetch from Invytra”.')
    # Meta approves the exact words, so changing a WhatsApp message (or moving a template onto WhatsApp) needs approval again.
    reapprove = clean['channel'] == 'whatsapp' and (clean['body'] != template.body or template.channel != 'whatsapp')
    for field, value in clean.items():
        setattr(template, field, value)
    if clean['channel'] != 'whatsapp':
        template.approval = None
    elif reapprove or not template.approval:
        template.approval = 'pending'
    template.updated_at = timezone.now()
    template.save()
    audit.record(request, 'template.update', 'Edited a message template', f'{template.code} · {template.name}')
    return template


def duplicate_template(request, by, template):
    _require_manage(by)
    copy = MessageTemplate.objects.create(
        name=f'{template.name} (copy)'[:120], channel=template.channel, category=template.category, teams=list(template.teams),
        subject=template.subject, body=template.body, status=MessageTemplate.Status.DRAFT, created_by=by,
        approval='pending' if template.channel == 'whatsapp' else None)
    audit.record(request, 'template.create', 'Copied a message template', f'{copy.code} · from {template.code}')
    return copy


def approve_template(request, by, template):
    _require_manage(by)
    if template.channel != 'whatsapp':
        raise ValidationError('Only WhatsApp templates need approval.')
    if template.provider_key:
        raise ValidationError('This template’s approval comes from WhatsApp. Press “Fetch from Invytra” to update it.')
    template.approval = 'approved'
    template.save(update_fields=['approval'])
    audit.record(request, 'template.approve', 'Marked a WhatsApp template approved', f'{template.code} · {template.name}')


def delete_template(request, by, template):
    _require_manage(by)
    label = f'{template.code} · {template.name}'
    template.delete()
    audit.record(request, 'template.delete', 'Deleted a message template', label)


# ---- articles ----

def _clean_article(data):
    title, body = (data.get('title') or '').strip(), (data.get('body') or '').strip()
    if len(title) < 3 or not body:
        raise ValidationError('Add a title and the answer.')
    body_hi = (data.get('body_hi') or '').strip()
    for text in (title, body, body_hi):
        kind = sensitive_kind(text)
        if kind:
            raise ValidationError(f'The article seems to contain a {kind}. Remove it.')
    return dict(title=title, body=body, body_hi=body_hi, hindi=bool(body_hi) or bool(data.get('hindi')), category=data.get('category') or 'General')


def _require_articles(profile):
    if not can_manage_articles(profile):
        raise PermissionDenied('Only the Support team can change articles.')


def create_article(request, by, data):
    _require_articles(by)
    article = Article.objects.create(**_clean_article(data), created_by=by)
    audit.record(request, 'article.create', 'Added a knowledge-base article', article.title)
    return article


def update_article(request, by, article, data):
    _require_articles(by)
    for field, value in _clean_article(data).items():
        setattr(article, field, value)
    article.updated_at = timezone.now()
    article.save()
    audit.record(request, 'article.update', 'Edited a knowledge-base article', article.title)
    return article


def delete_article(request, by, article):
    _require_articles(by)
    title = article.title
    article.delete()
    audit.record(request, 'article.delete', 'Deleted a knowledge-base article', title)
