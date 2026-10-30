from urllib.parse import urlparse

from rest_framework import status as http
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from audit import core as audit
from portal import control
from signin.staff import IsOwner

from .models import QuickLink

ICONS = ['link', 'user', 'search', 'file', 'receipt', 'chart', 'map', 'shield', 'gear', 'folder', 'info', 'mail']


def link_json(q):
    return {'id': q.pk, 'group': q.group, 'label': q.label, 'url': q.url, 'icon': q.icon, 'on': q.on}


def clean(data):
    """The checked group, label, address and icon, or (None, message)."""
    group, label, url = (str(data.get(k, '')).strip() for k in ('group', 'label', 'url'))
    icon = data.get('icon') if data.get('icon') in ICONS else 'link'
    if not label or len(label) > 120:
        return None, 'Add a label of up to 120 characters.'
    if len(group) > 60:
        return None, 'Keep the group name under 60 characters.'
    parts = urlparse(url)
    if parts.scheme != 'https' or '.' not in parts.netloc or ' ' in url or len(url) > 300:
        return None, 'Enter a full https:// link.'
    return (group or 'Other', label, url, icon), None


class QuickLinksView(APIView):
    """Everyone signed in (clients too) can read the links that are switched on; the Owner reads all of them."""

    allow_clients = True

    def get(self, request):
        if getattr(request.user, 'role', None) == 'client' and not control.page_on('ptools'):
            raise PermissionDenied('The tax tools page is not available right now.')
        owner = getattr(request.user, 'role', None) == 'owner' and request.query_params.get('all') == '1'
        qs = QuickLink.objects.all() if owner else QuickLink.objects.filter(on=True)
        return Response({'links': [link_json(q) for q in qs], 'icons': ICONS})


class AdminQuickLinksView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def post(self, request):
        values, error = clean(request.data)
        if error:
            return Response({'detail': error}, status=http.HTTP_400_BAD_REQUEST)
        group, label, url, icon = values
        last = QuickLink.objects.order_by('-order').first()
        q = QuickLink.objects.create(group=group, label=label, url=url, icon=icon, order=(last.order + 1) if last else 0)
        audit.record(request, 'admin.quick_link', 'Added a quick link', label)
        return Response(link_json(q), status=http.HTTP_201_CREATED)


class AdminQuickLinkView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def put(self, request, pk):
        q = QuickLink.objects.filter(pk=pk).first()
        if not q:
            return Response({'detail': 'Link not found.'}, status=http.HTTP_404_NOT_FOUND)
        if set(request.data) == {'on'}:  # just the Show switch
            q.on = bool(request.data['on'])
            q.save(update_fields=['on'])
            audit.record(request, 'admin.quick_link', 'Showed a quick link' if q.on else 'Hid a quick link', q.label)
            return Response(link_json(q))
        values, error = clean(request.data)
        if error:
            return Response({'detail': error}, status=http.HTTP_400_BAD_REQUEST)
        q.group, q.label, q.url, q.icon = values
        q.save()
        audit.record(request, 'admin.quick_link', 'Changed a quick link', q.label)
        return Response(link_json(q))

    def delete(self, request, pk):
        q = QuickLink.objects.filter(pk=pk).first()
        if not q:
            return Response({'detail': 'Link not found.'}, status=http.HTTP_404_NOT_FOUND)
        label = q.label
        q.delete()
        audit.record(request, 'admin.quick_link', 'Removed a quick link', label)
        return Response(status=http.HTTP_204_NO_CONTENT)
