"""The four money cards on Billing → Invoices and payments, worked out in the database so the screen does not need every case."""
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Role
from accounts.roleperms import has
from ownerdesk import summary


class BillingSummaryView(APIView):
    def get(self, request):
        if request.user.role not in (Role.BILLING, Role.OWNER):
            raise PermissionDenied('Only Billing can open this.')
        r = summary.revenue(timezone.now())
        if not has(request.user, 'bill.money'):  # the Owner keeps revenue totals to themselves (Admin → Roles & permissions → Billing)
            return Response({'money': False, 'to_confirm': r['to_confirm']})
        return Response({'money': True, 'collected_month': r['month'], 'outstanding': r['outstanding'], 'outstanding_count': r['outstanding_count'],
                         'discounts': r['discounts'], 'to_confirm': r['to_confirm']})
