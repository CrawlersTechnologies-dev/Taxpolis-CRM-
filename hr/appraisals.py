"""Appraisals: a yearly self review, the manager's rating, and the increment letter."""
from datetime import timedelta

from django.utils import timezone
from rest_framework import serializers, status as http
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Role
from audit import core as audit
from compliance.models import Warning

from . import calc
from .models import INCREMENT_BY_RATING, Appraisal, Employee, Letter
from .views import get_employee, own_employee, require_manager


def cycle_name(now=None):
    return f'Annual appraisal {calc.ist(now or timezone.now()).year}'


def current(employee):
    return Appraisal.objects.get_or_create(employee=employee, cycle=cycle_name())[0]


def recent_stats(employee, now):
    since = now - timedelta(days=14)
    rows = list(employee.profile.attendance.filter(clock_in__gte=since))
    warnings = Warning.objects.filter(person=employee.profile, created_at__gte=since).exclude(severity='Notice').count()
    warnings += Letter.objects.filter(employee=employee, kind='warning').exclude(status='Draft').count()
    return {'days': len(rows), 'late': sum(1 for r in rows if r.late_minutes), 'warnings': warnings}


def suggested(employee, rating):
    pct = INCREMENT_BY_RATING[rating]
    return pct, round(employee.gross_amount * (1 + pct / 100) / 100) * 100


class AppraisalsView(APIView):
    def get(self, request):
        require_manager(request.user)
        now = timezone.now()
        rows = []
        for e in Employee.objects.select_related('profile'):
            a = current(e)
            r = {'id': e.emp_id, 'name': e.profile.full_name, 'designation': e.designation, 'gross': e.gross_amount, 'self': a.self_rating, 'self_comment': a.self_comment,
                 'manager': a.manager_rating, 'status': a.status, 'recent': recent_stats(e, now), 'increment': None, 'new_gross': None}
            if a.manager_rating:
                r['increment'], r['new_gross'] = suggested(e, a.manager_rating)
            rows.append(r)
        counts = {s: sum(1 for r in rows if r['status'] == s) for s in ('Not started', 'Self review done', 'Manager review', 'Letter sent')}
        return Response({'cycle': cycle_name(), 'rows': rows, 'counts': counts, 'guide': INCREMENT_BY_RATING})


class RateView(APIView):
    def post(self, request, emp_id):
        require_manager(request.user)
        e = get_employee(emp_id)
        rating = serializers.IntegerField(min_value=1, max_value=5).run_validation(request.data.get('rating'))
        a = current(e)
        if a.status == 'Letter sent':
            raise ValidationError('The letter has already been sent for this cycle.')
        a.manager_rating, a.status = rating, 'Manager review'
        a.save(update_fields=['manager_rating', 'status'])
        audit.record(request, 'hr.appraisal.rate', 'Rated an employee', f'{e.emp_id} · {e.profile.full_name}')
        return Response(status=http.HTTP_204_NO_CONTENT)


class SelfReviewView(APIView):
    def post(self, request):
        e = own_employee(request.user)
        rating = serializers.IntegerField(min_value=1, max_value=5).run_validation(request.data.get('rating'))
        comment = (request.data.get('comment') or '').strip()[:500]
        a = current(e)
        if a.status in ('Manager review', 'Letter sent'):
            raise ValidationError('Your manager has already started the review.')
        a.self_rating, a.self_comment, a.status = rating, comment, 'Self review done'
        a.save(update_fields=['self_rating', 'self_comment', 'status'])
        audit.record(request, 'hr.appraisal.self', 'Submitted a self review', e.emp_id)
        return Response(status=http.HTTP_204_NO_CONTENT)
