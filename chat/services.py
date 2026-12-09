"""Team chat rules, all enforced here on the server.

- Only staff with the Team chat switch (Roles & permissions) use chat, and only they can be added.
- A channel is private to its members. The Owner is in every group and reads staff direct chats read only (audited).
- Making a group needs the "Create group chats" switch; a group is edited by its creator or the Owner.
- Messages can't be edited or deleted, and never contain SSNs or account numbers.
- Creating, editing and leaving groups are audit-logged. Individual messages live in the chat table itself.
"""
from datetime import timedelta
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from accounts.models import Profile, Role
from accounts.roleperms import has
from audit import core as audit
from securedata.scan import sensitive_kind
from work.models import Notification

from .models import Channel, Member, Message

MAX_TEXT = 2000
MAX_MEMBERS = 60
PREVIEW = 80  # how much of a message the bell shows


def can_chat(profile):
    return has(profile, 'mod.chat')


def require_chat(profile):
    if not can_chat(profile):
        raise PermissionDenied('Your role can’t use Team chat.')


def chat_people(exclude=None):
    """Everyone who could be added to a chat: active staff with the Team chat switch."""
    people = Profile.objects.exclude(role=Role.CLIENT).exclude(status=Profile.Status.DEACTIVATED).order_by('full_name')
    return [p for p in people if p.pk != getattr(exclude, 'pk', None) and can_chat(p)]


def _members_from(ids, me, must_include_me=True):
    wanted = {int(i) for i in ids}
    if must_include_me:
        wanted.add(me.pk)
    people = {p.pk: p for p in chat_people()}
    missing = wanted - set(people)
    if missing:
        raise ValidationError('Some people can’t be added: they are not active staff with Team chat.')
    if len(wanted) > MAX_MEMBERS:
        raise ValidationError(f'A group can have at most {MAX_MEMBERS} people.')
    return [people[i] for i in sorted(wanted)]


def chat_owners():
    """The active Owners (Admin) who can use Team chat. They are in every group: the client's decision (8 Dec 2026)."""
    return [p for p in Profile.objects.filter(role=Role.OWNER, status=Profile.Status.ACTIVE) if can_chat(p)]


def owner_joins_all_groups(owner):
    """Put the Owner in any group they are not in yet (groups from before this rule, or a newly added Owner).
    Called when the Owner opens Team chat. Old messages don't count as unread; the group sees a line saying so."""
    if owner.role != Role.OWNER or not can_chat(owner):
        return
    now = timezone.now()
    for channel in Channel.objects.filter(kind=Channel.Kind.GROUP).exclude(members__profile=owner):
        Member.objects.get_or_create(channel=channel, profile=owner, defaults={'last_read_at': now})
        _system(channel, f'{owner.full_name} (Owner) was added automatically')


def _join(channel, person):
    """Add someone to a chat. Their "last read" mark is set just before now: on a coarse clock (Windows) a message sent
    in the same tick would otherwise look already read."""
    return Member.objects.create(channel=channel, profile=person, last_read_at=timezone.now() - timedelta(milliseconds=1))


def _system(channel, text):
    return Message.objects.create(channel=channel, by=None, text=text)


def member_of(profile, channel):
    return channel.members.filter(profile=profile).first()


@transaction.atomic
def open_dm(request, me, other_id):
    require_chat(me)
    try:
        other_id = int(other_id)
    except (TypeError, ValueError):
        raise ValidationError('Choose who to message.')
    if other_id == me.pk:
        raise ValidationError('Choose someone else.')
    [other] = _members_from([other_id], me, must_include_me=False)
    key = '-'.join(str(i) for i in sorted((me.pk, other.pk)))
    channel = Channel.objects.filter(dm_key=key).first()
    if channel:
        return channel
    channel = Channel.objects.create(kind=Channel.Kind.DM, dm_key=key, created_by=me)
    for person in (me, other):
        _join(channel, person)
    return channel


@transaction.atomic
def create_group(request, me, name, member_ids):
    require_chat(me)
    if not has(me, 'chat.groups'):
        raise PermissionDenied('Your role can’t create group chats.')
    name = (name or '').strip()
    if len(name) < 2:
        raise ValidationError('Name the group.')
    people = _members_from(member_ids, me)
    if len(people) < 2:
        raise ValidationError('Add at least one member.')
    channel = Channel.objects.create(kind=Channel.Kind.GROUP, name=name[:60], created_by=me)
    for person in people:
        _join(channel, person)
    _system(channel, f'{me.full_name} created the group')
    for owner in chat_owners():
        if owner.pk not in {p.pk for p in people}:
            _join(channel, owner)
            _system(channel, f'{owner.full_name} (Owner) was added automatically')
    audit.record(request, 'chat.group_create', 'Created a group chat', f'{channel.name} · {len(people)} people')
    return channel


@transaction.atomic
def edit_group(request, me, channel, name, member_ids):
    if channel.kind != Channel.Kind.GROUP:
        raise ValidationError('Only groups can be edited.')
    if me.role != Role.OWNER and channel.created_by_id != me.pk:
        raise PermissionDenied('Only the creator or the Owner can edit this group.')
    name = (name or '').strip()
    if len(name) < 2:
        raise ValidationError('Name the group.')
    people = _members_from(member_ids, me, must_include_me=me.role != Role.OWNER)
    # Two people at least; the automatic Owner doesn't count unless the Owner is the one editing.
    counted = people if me.role == Role.OWNER else [p for p in people if p.role != Role.OWNER]
    if len(counted) < 2:
        raise ValidationError('A group needs at least two people.')
    # The Owner can't be taken out of a group (they stay in every group).
    people += [o for o in chat_owners() if o.pk not in {p.pk for p in people}]
    now_ids = {p.pk for p in people}
    before = {m.profile_id: m.profile for m in channel.members.select_related('profile')}
    added = [p for p in people if p.pk not in before]
    removed = [p for pid, p in before.items() if pid not in now_ids]
    for person in added:
        _join(channel, person)
    channel.members.filter(profile__in=removed).delete()
    if name != channel.name:
        _system(channel, f'{me.full_name} renamed the group to “{name[:60]}”')
        channel.name = name[:60]
        channel.save(update_fields=['name'])
    if added:
        _system(channel, f'{me.full_name} added {", ".join(p.full_name for p in added)}')
    if removed:
        _system(channel, f'{me.full_name} removed {", ".join(p.full_name for p in removed)}')
    audit.record(request, 'chat.group_edit', 'Edited a group chat', f'{channel.name} · {len(people)} people')
    return channel


@transaction.atomic
def leave_group(request, me, channel):
    if channel.kind != Channel.Kind.GROUP:
        raise ValidationError('You can’t leave a direct message.')
    if me.role == Role.OWNER:
        raise ValidationError('The Owner stays in every group.')
    if channel.members.exclude(profile__role=Role.OWNER).count() <= 2:
        raise ValidationError('A group needs at least two people.')
    channel.members.filter(profile=me).delete()
    _system(channel, f'{me.full_name} left the group')
    audit.record(request, 'chat.group_leave', 'Left a group chat', channel.name)


def send(me, channel, text):
    require_chat(me)
    text = (text or '').strip()
    if not text:
        raise ValidationError('Write a message first.')
    if len(text) > MAX_TEXT:
        raise ValidationError(f'Messages can be at most {MAX_TEXT} characters.')
    kind = sensitive_kind(text)
    if kind:
        raise ValidationError(f'This message seems to contain a {kind}. Remove it: never share SSNs or account numbers in chat.')
    message = Message.objects.create(channel=channel, by=me, text=text)
    # Sending counts as having read everything so far.
    channel.members.filter(profile=me).update(last_read_at=message.at)
    _clear_notice(me, channel)
    notify_members(me, channel, message)
    return message


def mark_read(me, channel):
    channel.members.filter(profile=me).update(last_read_at=timezone.now())
    _clear_notice(me, channel)


def _target(channel):
    return f'chat/{channel.pk}'


def _clear_notice(me, channel):
    """Opening (or writing in) a chat clears its bell item."""
    Notification.objects.filter(recipient=me, target=_target(channel), read_at__isnull=True).update(read_at=timezone.now())


def notify_members(me, channel, message):
    """Tell the other people in the chat, in their bell. While someone hasn't opened the chat, new messages update that one
    bell item ("Anita K.: ... (+2 more)") instead of adding a new line every time."""
    now = timezone.now()
    where = f'{me.full_name} in {channel.name}' if channel.kind == Channel.Kind.GROUP and channel.name else me.full_name
    preview = message.text if len(message.text) <= PREVIEW else message.text[:PREVIEW - 1].rstrip() + '…'
    for member in channel.members.exclude(profile=me).select_related('profile'):
        if member.profile.status == Profile.Status.DEACTIVATED or not can_chat(member.profile):
            continue
        # Messages after they last looked, this one included (never less than 1, even if two clock ticks coincide).
        unread = max(1, channel.messages.filter(at__gt=member.last_read_at).exclude(by=member.profile).exclude(by__isnull=True).count())
        text = (f'{where}: {preview}' + (f' (+{unread - 1} more)' if unread > 1 else ''))[:300]
        pending = Notification.objects.filter(recipient=member.profile, target=_target(channel), read_at__isnull=True).first()
        if pending:
            Notification.objects.filter(pk=pending.pk).update(text=text, created_at=now)
        else:
            Notification.objects.create(recipient=member.profile, text=text, target=_target(channel))


def unread_total(me):
    """How many chat messages are waiting for this person across all their chats (the sidebar counter). One query."""
    if not can_chat(me):
        return 0
    from django.db.models import F, OuterRef, Subquery
    last_read = Member.objects.filter(profile=me, channel=OuterRef('channel')).values('last_read_at')[:1]
    return (Message.objects.filter(channel__members__profile=me).annotate(read_to=Subquery(last_read))
            .filter(at__gte=F('read_to')).exclude(by=me).exclude(by__isnull=True).count())
