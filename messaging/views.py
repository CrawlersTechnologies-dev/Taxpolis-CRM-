from django.http import Http404
from rest_framework import serializers, status as http
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from . import services
from .models import CATEGORIES, CHANNELS, PLACEHOLDERS, TEAMS, Article, MessageTemplate


def template_json(t, channels):
    return {
        'id': t.code, 'name': t.name, 'channel': t.channel, 'category': t.category, 'teams': t.teams, 'subject': t.subject,
        'body': t.body, 'status': t.status, 'approval': t.approval, 'state': services.state_of(t, channels), 'uses': t.uses,
        'updated_at': t.updated_at, 'from_invytra': bool(t.provider_key),
    }


ARTICLE_CATEGORIES = ['Filing & FBAR', 'Documents', 'Signing', 'Refunds', 'General']


def article_json(a):
    return {'id': a.pk, 'title': a.title, 'body': a.body, 'body_hi': a.body_hi, 'hindi': a.hindi, 'languages': 'EN, HI' if a.hindi else 'EN',
            'category': a.category, 'uses': a.uses, 'updated_at': a.updated_at}


class TemplateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=120)
    channel = serializers.CharField(max_length=10)
    category = serializers.CharField(max_length=30)
    teams = serializers.ListField(child=serializers.CharField(max_length=20), max_length=10)
    subject = serializers.CharField(required=False, allow_blank=True, max_length=200)
    body = serializers.CharField(max_length=4000)
    status = serializers.CharField(required=False, max_length=10)


class ArticleSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=200)
    body = serializers.CharField(max_length=4000)
    hindi = serializers.BooleanField(required=False)
    body_hi = serializers.CharField(max_length=4000, required=False, allow_blank=True)
    category = serializers.ChoiceField(choices=ARTICLE_CATEGORIES, required=False)


def get_template(request, code):
    try:
        pk = int(code.upper().removeprefix('TPL-'))
    except ValueError:
        raise Http404
    template = MessageTemplate.objects.filter(pk=pk).first()
    if not template or template not in services.visible_templates(request.user, MessageTemplate.objects.all()):
        raise Http404  # we don't say whether it exists
    return template


class TemplateListView(APIView):
    def get(self, request):
        channels = services.channel_status()
        manage = services.can_manage_templates(request.user)
        if not manage:  # the account behind each channel is for managers
            channels = {k: {**v, 'account': ''} for k, v in channels.items()}
        from . import template_sync
        template_sync.refresh_waiting()  # waiting templates follow Meta's decision without anyone pressing Fetch
        rows = list(services.visible_templates(request.user, MessageTemplate.objects.all()))
        return Response({
            'templates': [template_json(t, services.channel_status()) for t in rows],
            'channels': channels, 'can_manage': manage, 'read_only': services.can_see_all_templates(request.user) and not manage,
            'categories': CATEGORIES, 'teams': [[k, v] for k, v in TEAMS.items()], 'placeholders': PLACEHOLDERS,
            'channel_names': CHANNELS,
        })

    def post(self, request):
        s = TemplateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        t = services.create_template(request, request.user, s.validated_data)
        return Response(template_json(t, services.channel_status()), status=http.HTTP_201_CREATED)


class TemplateDetailView(APIView):
    def put(self, request, code):
        template = get_template(request, code)
        s = TemplateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        t = services.update_template(request, request.user, template, s.validated_data)
        return Response(template_json(t, services.channel_status()))

    def delete(self, request, code):
        services.delete_template(request, request.user, get_template(request, code))
        return Response(status=http.HTTP_204_NO_CONTENT)


class TemplateDuplicateView(APIView):
    def post(self, request, code):
        t = services.duplicate_template(request, request.user, get_template(request, code))
        return Response(template_json(t, services.channel_status()), status=http.HTTP_201_CREATED)


class TemplateSyncView(APIView):
    """Fetch the WhatsApp templates from Invytra with the API key."""

    def post(self, request):
        from . import template_sync
        return Response(template_sync.sync(request, request.user))


class TemplateApproveView(APIView):
    def post(self, request, code):
        template = get_template(request, code)
        services.approve_template(request, request.user, template)
        template.refresh_from_db()
        return Response(template_json(template, services.channel_status()))


class ArticleListView(APIView):
    def get(self, request):
        if not services.can_read_articles(request.user):
            raise PermissionDenied('Your role can’t open the Knowledge base.')
        return Response({'articles': [article_json(a) for a in Article.objects.all()], 'categories': ARTICLE_CATEGORIES,
                         'can_manage': services.can_manage_articles(request.user)})

    def post(self, request):
        s = ArticleSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        a = services.create_article(request, request.user, s.validated_data)
        return Response(article_json(a), status=http.HTTP_201_CREATED)


class ArticleDetailView(APIView):
    def _get(self, request, pk):
        if not services.can_read_articles(request.user):
            raise PermissionDenied('Your role can’t open the Knowledge base.')
        article = Article.objects.filter(pk=pk).first()
        if not article:
            raise Http404
        return article

    def put(self, request, pk):
        article = self._get(request, pk)
        s = ArticleSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        return Response(article_json(services.update_article(request, request.user, article, s.validated_data)))

    def delete(self, request, pk):
        services.delete_article(request, request.user, self._get(request, pk))
        return Response(status=http.HTTP_204_NO_CONTENT)


class ArticleUseView(ArticleDetailView):
    """Count one use (the answer was copied or pasted into a WhatsApp reply), so the most useful answers rise to the top."""

    def post(self, request, pk):
        article = self._get(request, pk)
        Article.objects.filter(pk=article.pk).update(uses=article.uses + 1)
        article.refresh_from_db()
        return Response({'uses': article.uses})
