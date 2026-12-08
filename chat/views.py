import re

from django.http import Http404
from rest_framework import serializers, status as http
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Profile, Role
from accounts.roleperms import has
from audit import core as audit
from cases.models import Case
from cases.permissions import visible_cases_queryset

from . import services
from .models import Channel, Message

CASE_REF = re.compile(r'\bTX-\d{4,}\b')


def person(p):
    return {'id': p.pk, 'name': p.full_name, 'role': p.get_role_display()}


def message_json(m):
    return {'id': m.pk, 'by': m.by_id, 'text': m.text, 'at': m.at}


def channel_json(channel, me, members=None, last=None, unread=0):
    members = members if members is not None else list(channel.members.select_related('profile'))
    people = [m.profile for m in members]
    other = next((p for p in people if p.pk != me.pk), None) if channel.kind == Channel.Kind.DM else None
    is_group = channel.kind == Channel.Kind.GROUP
    return {
        'id': channel.pk, 'kind': channel.kind,
        'name': channel.name if is_group else (other.full_name if other else 'Unknown'),
        'subtitle': f'{len(people)} members' if is_group else (other.get_role_display() if other else ''),
        'members': [{**person(p), 'creator': p.pk == channel.created_by_id} for p in people],
        'can_edit': is_group and (me.role == Role.OWNER or channel.created_by_id == me.pk),
        'can_leave': is_group and len(people) > 2 and me.role != Role.OWNER,
        'last': {'by': last.by_id, 'text': last.text[:80], 'at': last.at} if last else None,
        'unread': unread, 'created_at': channel.created_at,
    }


def my_channel(request, channel_id):
    """A channel this person belongs to; otherwise not found. (The Owner reads other people's direct chats only
    through the read-only "Staff direct chats" view below, and each opening is audited.)"""
    services.require_chat(request.user)
    channel = Channel.objects.filter(pk=channel_id, members__profile=request.user).first()
    if not channel:
        raise Http404
    return channel


def detail(channel, me, after=0):
    members = list(channel.members.select_related('profile'))
    messages = list(channel.messages.filter(pk__gt=after)) if after else list(channel.messages.all())
    refs = {r for m in messages for r in CASE_REF.findall(m.text)}
    openable = set(visible_cases_queryset(me, Case.objects.filter(case_id__in=refs)).values_list('case_id', flat=True)) if refs else set()
    mine = next((m for m in members if m.profile_id == me.pk), None)
    last = channel.messages.order_by('-at', '-id').first()
    unread = channel.messages.filter(at__gte=mine.last_read_at).exclude(by=me).exclude(by__isnull=True).count() if mine else 0
    authors = {p.pk: person(p) for p in Profile.objects.filter(pk__in={m.by_id for m in messages if m.by_id})}  # includes people who have left
    return {**channel_json(channel, me, members, last, unread), 'messages': [message_json(m) for m in messages], 'authors': authors, 'cases': sorted(openable)}


class GroupSerializer(serializers.Serializer):
    name = serializers.CharField(allow_blank=True, max_length=60)
    members = serializers.ListField(child=serializers.IntegerField(), max_length=100)


class DmSerializer(serializers.Serializer):
    user_id = serializers.IntegerField()


class TextSerializer(serializers.Serializer):
    text = serializers.CharField(allow_blank=True, max_length=5000)


class PeopleView(APIView):
    def get(self, request):
        services.require_chat(request.user)
        return Response({'people': [person(p) for p in services.chat_people(exclude=request.user)],
                         'can_create_groups': has(request.user, 'chat.groups')})


class ChannelListView(APIView):
    def get(self, request):
        services.require_chat(request.user)
        me = request.user
        services.owner_joins_all_groups(me)
        channels = list(Channel.objects.filter(members__profile=me).prefetch_related('members__profile'))
        q = request.query_params.get('q', '').strip().lower()
        matching = set(Message.objects.filter(channel__in=channels, text__icontains=q).values_list('channel_id', flat=True)) if q else set()
        reads = {m.channel_id: m.last_read_at for ch in channels for m in ch.members.all() if m.profile_id == me.pk}
        rows = []
        for ch in channels:
            last = ch.messages.order_by('-at', '-id').first()
            unread = ch.messages.filter(at__gte=reads[ch.pk]).exclude(by=me).exclude(by__isnull=True).count()
            data = channel_json(ch, me, list(ch.members.all()), last, unread)
            if q and q not in data['name'].lower() and ch.pk not in matching:
                continue
            rows.append(data)
        rows.sort(key=lambda r: (r['last']['at'] if r['last'] else r['created_at']), reverse=True)
        return Response({'channels': rows, 'can_create_groups': has(me, 'chat.groups'), 'me': me.pk, 'can_read_all': me.role == Role.OWNER})


class DmView(APIView):
    def post(self, request):
        s = DmSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        channel = services.open_dm(request, request.user, s.validated_data['user_id'])
        return Response(detail(channel, request.user), status=http.HTTP_201_CREATED)


class GroupCreateView(APIView):
    def post(self, request):
        s = GroupSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        channel = services.create_group(request, request.user, s.validated_data['name'], s.validated_data['members'])
        return Response(detail(channel, request.user), status=http.HTTP_201_CREATED)


class ChannelView(APIView):
    def get(self, request, channel_id):
        after = request.query_params.get('after', '0')
        return Response(detail(my_channel(request, channel_id), request.user, int(after) if after.isdigit() else 0))

    def put(self, request, channel_id):
        channel = my_channel(request, channel_id)
        s = GroupSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        services.edit_group(request, request.user, channel, s.validated_data['name'], s.validated_data['members'])
        return Response(detail(channel, request.user))


class SendView(APIView):
    def post(self, request, channel_id):
        channel = my_channel(request, channel_id)
        s = TextSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        message = services.send(request.user, channel, s.validated_data['text'])
        return Response(message_json(message), status=http.HTTP_201_CREATED)


class ReadView(APIView):
    def post(self, request, channel_id):
        services.mark_read(request.user, my_channel(request, channel_id))
        return Response(status=http.HTTP_204_NO_CONTENT)


class LeaveView(APIView):
    def post(self, request, channel_id):
        services.leave_group(request, request.user, my_channel(request, channel_id))
        return Response(status=http.HTTP_204_NO_CONTENT)


def require_owner(me):
    services.require_chat(me)
    if me.role != Role.OWNER:
        raise Http404


def staff_dm_name(channel):
    return ' ↔ '.join(sorted(m.profile.full_name for m in channel.members.all())) or 'Direct message'


class StaffDmListView(APIView):
    """The Owner's read-only list of direct chats between other staff (the client's decision, 8 Dec 2026)."""

    def get(self, request):
        me = request.user
        require_owner(me)
        rows = []
        for ch in Channel.objects.filter(kind=Channel.Kind.DM).exclude(members__profile=me).prefetch_related('members__profile'):
            last = ch.messages.order_by('-at', '-id').first()
            if not last:
                continue
            rows.append({'id': ch.pk, 'name': staff_dm_name(ch), 'members': [person(m.profile) for m in ch.members.all()],
                         'last': {'by': last.by_id, 'text': last.text[:80], 'at': last.at}, 'count': ch.messages.count()})
        rows.sort(key=lambda r: r['last']['at'], reverse=True)
        return Response({'channels': rows})


class StaffDmView(APIView):
    """One direct chat between two other staff members, read only. Every opening goes to the audit log."""

    def get(self, request, channel_id):
        me = request.user
        require_owner(me)
        channel = Channel.objects.filter(pk=channel_id, kind=Channel.Kind.DM).exclude(members__profile=me).first()
        if not channel:
            raise Http404
        name = staff_dm_name(channel)
        audit.record(request, 'chat.owner_read', 'Read a direct chat between staff', name)
        return Response({**detail(channel, me), 'name': name, 'subtitle': 'Direct message · read only', 'read_only': True})
