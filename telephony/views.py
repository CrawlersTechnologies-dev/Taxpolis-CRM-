from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Role

from . import provider


class StatusView(APIView):
    """Is calling and texting connected, and in which mode? Staff only. The Owner also sees which settings are missing."""

    def get(self, request):
        data = provider.status()
        if request.user.role != Role.OWNER:
            data = {k: data[k] for k in ('mode', 'ready', 'simulated', 'name')}
        return Response(data)
