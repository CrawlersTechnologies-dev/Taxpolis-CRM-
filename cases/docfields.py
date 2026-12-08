"""Admin → Document fields: what clients are asked for on the upload link. Documents to upload, and short questions to answer
(text, number, date or dropdown), each added to new links for every return or some return types. Owner only.

The tax questionnaire (see the questionnaire app) is separate and the same for every client.
"""
from rest_framework import status as http
from rest_framework.response import Response
from rest_framework.views import APIView

from audit import core as audit
from signin.staff import IsOwner

from .models import CaseDocument, CaseQuestion, DocField

TYPES = ['PDF', 'JPG', 'PNG']
TAGS = [('State', 'State return'), ('FBAR', 'FBAR'), ('FATCA', 'FATCA'), ('Business', 'Business')]
AUTO_LABELS = {'none': 'Only when picked', 'all': 'Every link'}


def field_json(f):
    names = dict(TAGS)
    auto = AUTO_LABELS.get(f.auto) or (', '.join(names.get(t, t) for t in f.tags) + ' returns')
    used = CaseDocument.objects.filter(name=f.name).count() if f.kind == 'file' else CaseQuestion.objects.filter(field=f).count()
    return {'id': f.pk, 'name': f.name, 'kind': f.kind, 'kind_label': f.get_kind_display(), 'options': f.options, 'help': f.help, 'required': f.required,
            'auto': f.auto, 'auto_text': auto, 'tags': f.tags, 'accept': f.accept, 'active': f.active, 'used': used}


def snapshot():
    return {'fields': [field_json(f) for f in DocField.objects.all()], 'tags': [{'key': k, 'label': l} for k, l in TAGS], 'types': TYPES,
            'kinds': [{'key': k, 'label': l} for k, l in DocField.KINDS]}


def clean(data, current=None):
    name = ' '.join(str(data.get('name', '')).split())
    help_text = str(data.get('help', '')).strip()
    auto = data.get('auto', 'none')
    tags = [t for t in (data.get('tags') or []) if t in dict(TAGS)]
    accept = [t for t in TYPES if t in (data.get('accept') or [])]
    kind = data.get('kind', current.kind if current else 'file')
    if kind not in dict(DocField.KINDS):
        return None, 'Pick the type.'
    if current and kind != current.kind and (current.kind == 'file') != (kind == 'file') and field_json(current)['used']:
        return None, 'This field is already on existing links, so it can’t change between a document and a question. Add a new field instead.'
    options = []
    for o in (data.get('options') or []):
        o = ' '.join(str(o).split())[:60]
        if o and o.lower() not in {x.lower() for x in options}:
            options.append(o)
    if not 2 <= len(name) <= 60:
        return None, 'Name the field (2 to 60 characters).'
    if len(help_text) > 200:
        return None, 'Keep the help text under 200 characters.'
    if auto not in ('none', 'all', 'tags'):
        return None, 'Pick when it is added to new links.'
    if auto == 'tags' and not tags:
        return None, 'Pick at least one return type.'
    if kind == 'file' and not accept:
        return None, 'Allow at least one file type.'
    if kind != 'file' and auto == 'none':
        return None, 'Pick when the question is asked: every link, or some return types.'
    if kind == 'select' and not 2 <= len(options) <= 20:
        return None, 'Add 2 to 20 dropdown options.'
    others = DocField.objects.exclude(pk=current.pk) if current else DocField.objects.all()
    if others.filter(name__iexact=name).exists():
        return None, 'A field with this name already exists.'
    return {'name': name, 'kind': kind, 'help': help_text, 'auto': auto, 'tags': tags if auto == 'tags' else [], 'accept': accept if kind == 'file' else [],
            'options': options if kind == 'select' else [], 'required': bool(data.get('required', True)), 'active': bool(data.get('active', True))}, None


class FieldsView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def get(self, request):
        return Response(snapshot())

    def post(self, request):
        values, error = clean(request.data)
        if error:
            return Response({'detail': error}, status=http.HTTP_400_BAD_REQUEST)
        last = DocField.objects.order_by('-order').first()
        f = DocField.objects.create(order=(last.order + 1) if last else 0, **values)
        audit.record(request, 'admin.doc_field', 'Added a document field' if f.kind == 'file' else 'Added a client question', f.name)
        return Response(snapshot(), status=http.HTTP_201_CREATED)


class FieldView(APIView):
    permission_classes = APIView.permission_classes + [IsOwner]

    def put(self, request, pk):
        f = DocField.objects.filter(pk=pk).first()
        if not f:
            return Response({'detail': 'Document field not found.'}, status=http.HTTP_404_NOT_FOUND)
        if set(request.data) == {'active'}:  # the Hide / Show button
            f.active = bool(request.data['active'])
            f.save(update_fields=['active'])
            audit.record(request, 'admin.doc_field', 'Showed a document field' if f.active else 'Hid a document field', f.name)
            return Response(snapshot())
        values, error = clean(request.data, f)
        if error:
            return Response({'detail': error}, status=http.HTTP_400_BAD_REQUEST)
        for k, v in values.items():
            setattr(f, k, v)
        f.save()
        audit.record(request, 'admin.doc_field', 'Changed a document field', f.name)
        return Response(snapshot())

    def delete(self, request, pk):
        f = DocField.objects.filter(pk=pk).first()
        if not f:
            return Response({'detail': 'Document field not found.'}, status=http.HTTP_404_NOT_FOUND)
        name = f.name
        f.delete()  # documents already on cases keep what they were given
        audit.record(request, 'admin.doc_field', 'Deleted a document field', name)
        return Response(snapshot())


class FlowView(APIView):
    """The switch on Document fields: do documents from the link wait for the agent before Process sees them?"""

    permission_classes = APIView.permission_classes + [IsOwner]

    def get(self, request):
        from .services import link_review_on
        return Response({'link_review': link_review_on()})

    def put(self, request):
        from visibility.models import Rule
        on = request.data.get('link_review')
        if not isinstance(on, bool):
            return Response({'detail': 'Send true or false.'}, status=http.HTTP_400_BAD_REQUEST)
        Rule.objects.update_or_create(key='flow', defaults={'data': {'link_review': on}, 'updated_by': request.user})
        audit.record(request, 'admin.doc_flow', 'Link documents ' + ("wait for the agent's review" if on else 'go straight to Process'), 'link_review')
        return Response({'link_review': on})
