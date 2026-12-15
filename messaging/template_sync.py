"""Fetch the WhatsApp templates from Invytra (with the API key) into the CRM's Templates screen.

Templates are made and approved in Invytra (and by Meta). This only reads them:
- the words come from Invytra, with its numbered blanks {{1}}, {{2}}, {{3}} turned into our names (see ORDER);
- the approval status (awaiting, approved, rejected) is Meta's, so nobody can tick it by hand for these;
- who may use a template, and whether it is draft or active, stay ours.
"""
import re

from django.core.cache import cache
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from audit import core as audit

from . import invytra, services, whatsapp_send
from .models import MessageTemplate

# Invytra's {{1}} is our {{first_name}}, {{2}} the invoice amount, {{3}} the document link.
ORDER = ['first_name', 'invoice_amount', 'doc_link']
CATEGORY = {'utility': 'Follow-up', 'marketing': 'Introduction', 'authentication': 'Support'}
DEFAULT_TEAMS = ['caller', 'support']
_NUMBER = re.compile(r'\{\{\s*(\d+)\s*\}\}')


def approval_of(status):
    status = str(status or '').lower()
    if status == 'approved':
        return MessageTemplate.Approval.APPROVED
    if status in ('rejected', 'disabled', 'paused', 'deleted'):
        return MessageTemplate.Approval.REJECTED
    return MessageTemplate.Approval.PENDING


def our_words(body):
    """Invytra's body with {{1}}.. changed to our names, or None when the blanks aren't {{1}}, {{2}}.. each once, in order, or there are too many."""
    numbers = [int(n) for n in _NUMBER.findall(body or '')]
    if numbers != list(range(1, len(numbers) + 1)) or len(numbers) > len(ORDER):
        return None
    return _NUMBER.sub(lambda m: '{{%s}}' % ORDER[int(m.group(1)) - 1], body)


def key_of(t):
    return f"{t.get('name')}|{t.get('language') or 'en'}"


@transaction.atomic
def sync(request, by):
    """Read every template in Invytra and add or update the CRM's WhatsApp templates. Returns a count of what happened."""
    if not services.can_manage_templates(by):
        raise ValidationError('Only people allowed to manage templates can do this.')
    if not invytra.configured():
        raise ValidationError('WhatsApp is not connected: add the Invytra key first.')
    try:
        found = invytra.templates(status=None) or []
    except invytra.InvytraError as error:
        raise ValidationError(error.message)
    result = {'created': 0, 'updated': 0, 'unchanged': 0, 'skipped': []}
    for t in found:
        words = our_words(t.get('body'))
        if not t.get('name') or words is None:
            result['skipped'].append(str(t.get('name') or '?'))
            continue
        approval = approval_of(t.get('status'))
        key = key_of(t)
        mine = MessageTemplate.objects.filter(channel='whatsapp', provider_key=key).first() \
            or MessageTemplate.objects.filter(channel='whatsapp', provider_key='', name__iexact=t['name']).first()
        if not mine:
            MessageTemplate.objects.create(
                name=str(t['name'])[:120], channel='whatsapp', category=CATEGORY.get(str(t.get('category') or '').lower(), 'Follow-up'),
                teams=list(DEFAULT_TEAMS), subject='', body=words, status=MessageTemplate.Status.ACTIVE, approval=approval,
                provider_key=key, created_by=by)
            result['created'] += 1
        elif (mine.body, mine.approval, mine.provider_key) == (words, approval, key):
            result['unchanged'] += 1
        else:
            mine.body, mine.approval, mine.provider_key, mine.updated_at = words, approval, key, timezone.now()
            mine.save()
            result['updated'] += 1
    cache.delete(whatsapp_send.CACHE_KEY)  # the next send asks Invytra afresh
    audit.record(request, 'template.sync', 'Fetched WhatsApp templates from Invytra',
                 f"{result['created']} new · {result['updated']} updated · {result['unchanged']} unchanged · {len(result['skipped'])} skipped")
    return result


def refresh_waiting(force=False):
    """Templates still shown as 'waiting for approval' follow Invytra/Meta by themselves: nobody has to press Fetch.

    Only the approval flag of templates we already have is updated (nothing is created, no words change). Asks Invytra at most once
    a minute, and only when something is waiting. Returns how many changed; never raises (the Templates screen must always open).
    """
    waiting = MessageTemplate.objects.filter(channel='whatsapp', approval=MessageTemplate.Approval.PENDING)
    if not invytra.configured() or not waiting.exists():
        return 0
    if not force and not cache.add('invytra:waiting-refresh', 1, 60):
        return 0
    try:
        found = invytra.templates(status=None) or []
    except invytra.InvytraError:
        return 0
    by_key = {key_of(t): t for t in found if t.get('name')}
    by_name = {str(t['name']).lower(): t for t in found if t.get('name')}
    changed = 0
    for mine in waiting:
        t = by_key.get(mine.provider_key) or (by_name.get(mine.name.lower()) if not mine.provider_key else None)
        if not t:
            continue
        approval = approval_of(t.get('status'))
        if approval != mine.approval or mine.provider_key != key_of(t):
            mine.approval, mine.provider_key, mine.updated_at = approval, key_of(t), timezone.now()
            mine.save()
            changed += 1
    if changed:
        cache.delete(whatsapp_send.CACHE_KEY)
        audit.record(None, 'template.sync.auto', 'WhatsApp template approval updated from Invytra', f'{changed} template(s)', label='System')
    return changed
