"""Admin → Client portal: which sections and pages clients get, and the banner notices shown at the top of their portal. Owner only.

Only what the real portal has is listed. Hiding a section removes its data from what the server sends, not just from the screen.
"""
from datetime import date

from django.utils import timezone
from rest_framework import status as http
from rest_framework.response import Response
from rest_framework.views import APIView

from audit import core as audit
from cases.models import CaseStatus
from signin.staff import IsOwner

from .models import PortalBanner, PortalSettings

SECTIONS = [
    ('docs', 'Your documents', 'The list of documents and their upload status'),
    ('fee', 'Taxpolis fee / invoice', 'The invoice, payments and the Pay now button'),
    ('estimate', 'Your tax estimate', 'The estimate tables the CPA prepared, once Billing has sent them'),
    ('refunds', 'Track your refunds', 'Refund status and the IRS refund link'),
    ('emails', 'Emails from Taxpolis', 'Copies of recent emails sent to the client'),
    ('help', 'Help & requests', 'Raising a ticket and seeing replies (also turns off the page)'),
]
# page key, label, description, the section that must also be on (or None)
PAGES = [
    ('phelp', 'Help & requests page', 'Sidebar page to raise and track tickets', 'help'),
    ('ptools', 'Tax tools page', 'IRS tools and forms (links managed in Quick links)', None),
]
AUDIENCES = [('all', 'All clients'), ('returning', 'Returning clients only'), ('new', 'New clients only'), ('unpaid', 'Clients with an unpaid invoice'),
             ('sign', 'Clients who need to sign'), ('docs', 'Clients still uploading documents')]
TONES = [('blue', 'Info (blue)'), ('green', 'Good news (green)'), ('amber', 'Reminder (amber)'), ('red', 'Urgent (red)')]


def current():
    return PortalSettings.objects.get_or_create(pk=1)[0]


def section_on(key):
    return key not in current().hidden_sections


def page_on(key):
    s = current()
    linked = next((p[3] for p in PAGES if p[0] == key), None)
    return key not in s.pages_off and not (linked and linked in s.hidden_sections)


def client_nav(nav):
    """The client's sidebar without the pages the Owner turned off."""
    return [(team, [s for s in screens if s in ('portal', 'pdetails') or page_on(s)]) for team, screens in nav]


def live(b, today=None):
    today = today or timezone.localdate()
    return b.on and (not b.starts or b.starts <= today) and (not b.ends or today <= b.ends)


def banner_json(b, today=None):
    return {'id': b.pk, 'title': b.title, 'text': b.text, 'tone': b.tone, 'aud': b.audience, 'on': b.on, 'starts': b.starts, 'ends': b.ends, 'link': b.link, 'link_text': b.link_text,
            'live': live(b, today)}


def matches(b, cases):
    """Does this banner apply to a client with these cases?"""
    a = b.audience
    returning = len(cases) > 1 or any(c.status == CaseStatus.CLOSED for c in cases)
    if a == 'all':
        return True
    if a == 'returning':
        return returning
    if a == 'new':
        return not returning
    if a == 'unpaid':
        return any(c.status == CaseStatus.INVOICED for c in cases)
    if a == 'sign':
        return any(c.status == CaseStatus.ESIGN for c in cases)
    if a == 'docs':
        return any(c.status in (CaseStatus.LINK_SHARED, CaseStatus.RESUBMISSION) for c in cases)
    return False


def banners_for(cases):
    return [{'id': b.pk, 'title': b.title, 'text': b.text, 'tone': b.tone, 'link': b.link, 'link_text': b.link_text} for b in PortalBanner.objects.all() if live(b) and matches(b, cases)]


def snapshot():
    s = current()
    return {'sections': [{'key': k, 'label': l, 'desc': d, 'shown': k not in s.hidden_sections} for k, l, d in SECTIONS],
            'pages': [{'key': k, 'label': l, 'desc': d, 'on': page_on(k), 'blocked_by_section': bool(sec and sec in s.hidden_sections)} for k, l, d, sec in PAGES],
            'banners': [banner_json(b) for b in PortalBanner.objects.all()],
            'audiences': [{'key': k, 'label': l} for k, l in AUDIENCES], 'tones': [{'key': k, 'label': l} for k, l in TONES]}


def clean_banner(d):
    title, text = str(d.get('title', '')).strip(), str(d.get('text', '')).strip()
    link, link_text = str(d.get('link', '')).strip(), str(d.get('link_text', '')).strip()
    try:
        starts = date.fromisoformat(d['starts']) if d.get('starts') else None
        ends = date.fromisoformat(d['ends']) if d.get('ends') else None
    except (ValueError, TypeError):
        return None, 'Enter valid dates.'
    if not title or not text:
        return None, 'Add a title and a message.'
    if len(title) > 80 or len(text) > 300 or len(link_text) > 40:
        return None, 'Keep the title under 80, the message under 300 and the link text under 40 characters.'
    if link and (not link.startswith('https://') or ' ' in link or len(link) > 300):
        return None, 'The link must be a full https:// address.'
    if d.get('tone') not in dict(TONES) or d.get('aud', 'all') not in dict(AUDIENCES):
        return None, 'Pick a style and who it is for.'
    if starts and ends and ends < starts:
        return None, 'The end date must be after the start date.'
    return {'title': title, 'text': text, 'tone': d['tone'], 'audience': d.get('aud', 'all'), 'starts': starts, 'ends': ends, 'link': link, 'link_text': link_text}, None


class PortalControlView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def get(self, request):
        return Response(snapshot())

    def put(self, request):
        """Turn one section or one page on or off."""
        kind, key, on = request.data.get('kind'), request.data.get('key'), request.data.get('on')
        names = {'section': dict((k, l) for k, l, _ in SECTIONS), 'page': dict((k, l) for k, l, *_ in PAGES)}
        if kind not in names or key not in names[kind] or not isinstance(on, bool):
            return Response({'detail': 'Pick a section or page and whether it is on.'}, status=http.HTTP_400_BAD_REQUEST)
        s = current()
        field = 'hidden_sections' if kind == 'section' else 'pages_off'
        values = set(getattr(s, field))
        values.discard(key) if on else values.add(key)
        setattr(s, field, sorted(values))
        s.save()
        audit.record(request, 'admin.portal', f'Client portal {kind} {"shown" if on else "hidden"}: {names[kind][key]}')
        return Response(snapshot())


class BannersView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def post(self, request):
        values, error = clean_banner(request.data)
        if error:
            return Response({'detail': error}, status=http.HTTP_400_BAD_REQUEST)
        b = PortalBanner.objects.create(**values)
        audit.record(request, 'admin.portal', 'Added a portal banner', b.title)
        return Response(snapshot(), status=http.HTTP_201_CREATED)


class BannerView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def put(self, request, pk):
        b = PortalBanner.objects.filter(pk=pk).first()
        if not b:
            return Response({'detail': 'Banner not found.'}, status=http.HTTP_404_NOT_FOUND)
        if set(request.data) == {'on'}:
            b.on = bool(request.data['on'])
            b.save(update_fields=['on'])
            audit.record(request, 'admin.portal', 'Turned a portal banner ' + ('on' if b.on else 'off'), b.title)
            return Response(snapshot())
        values, error = clean_banner(request.data)
        if error:
            return Response({'detail': error}, status=http.HTTP_400_BAD_REQUEST)
        for k, v in values.items():
            setattr(b, k, v)
        b.save()
        audit.record(request, 'admin.portal', 'Changed a portal banner', b.title)
        return Response(snapshot())

    def delete(self, request, pk):
        b = PortalBanner.objects.filter(pk=pk).first()
        if not b:
            return Response({'detail': 'Banner not found.'}, status=http.HTTP_404_NOT_FOUND)
        title = b.title
        b.delete()
        audit.record(request, 'admin.portal', 'Deleted a portal banner', title)
        return Response(snapshot())
