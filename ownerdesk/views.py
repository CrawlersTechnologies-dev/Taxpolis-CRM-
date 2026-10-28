from django.conf import settings
from django.core.mail import send_mail
from django.utils import timezone
from rest_framework import status as http
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.roleperms import has
from audit import core as audit

from . import summary


def require(user):
    if not has(user, 'mod.owner'):
        raise PermissionDenied('Only the Owner can open this screen.')


class DashboardView(APIView):
    def get(self, request):
        require(request.user)
        return Response(summary.dashboard(timezone.now()))


class DailyView(APIView):
    def get(self, request):
        require(request.user)
        return Response(summary.daily(timezone.now()))


class DailySendView(APIView):
    """Emails the summary to the person who pressed the button. (WhatsApp is not connected yet.)"""

    def post(self, request):
        require(request.user)
        now = timezone.now()
        d = summary.daily(now)
        body = '\n'.join(d['lines']) + f'\n\nExceptions ({len(d["exceptions"])})\n' + ('\n'.join(f'- {e[1]} ({e[2]})' for e in d['exceptions'][:15]) or 'None')
        try:
            send_mail(f'Taxpolis daily summary · {now:%b %d}', body, settings.DEFAULT_FROM_EMAIL, [request.user.email], fail_silently=False)
        except Exception:
            raise ValidationError('The email could not be sent. Check the email settings and try again.')
        audit.record(request, 'owner.daily.send', 'Emailed the daily summary to themselves', request.user.email)
        return Response({'sent_to': request.user.email}, status=http.HTTP_200_OK)


class ScorecardsView(APIView):
    def get(self, request):
        require(request.user)
        return Response({'rows': summary.scorecards(timezone.now())})
