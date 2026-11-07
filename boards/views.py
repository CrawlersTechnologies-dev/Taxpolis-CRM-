from django.utils import timezone
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

import xlsxio
from accounts.roleperms import has
from audit import core as audit

from . import stats


def owner_only(user):
    if not has(user, 'mod.owner'):
        raise PermissionDenied('Only the Owner can open this screen.')


def period_of(request):
    p = request.query_params.get('period', '30')
    return p if p in stats.PERIODS else '30'


class BoardView(APIView):
    def get(self, request, team):
        if team not in stats.TEAMS:
            raise NotFound()
        if not stats.allowed(request.user, team):
            raise PermissionDenied('This leaderboard is for that team and the Owner.')
        return Response(stats.board(team, period_of(request), request.query_params.get('rank', ''), request.user, timezone.now()))


class TeamReportView(APIView):
    def get(self, request):
        owner_only(request.user)
        period = period_of(request)
        if period == '30' and 'period' not in request.query_params:
            period = '1'
        teams = stats.team_report(period, timezone.now())
        if request.query_params.get('export') == 'xlsx':
            rows = []
            for t in teams:
                for r in t['rows']:
                    for c in t['columns']:
                        v = r.get(c['key'])
                        rows.append([t['title'], r['name'], c['label'], '' if v is None else v])
            audit.record(request, 'owner.team_report', 'Downloaded the team report', stats.PERIODS[period])
            name = stats.PERIODS[period].replace(' ', '_')
            return xlsxio.response(xlsxio.build(['Team', 'Person', 'Measure', 'Value'], rows, 'Team report'), f'taxpolis_team_report_{name}_{timezone.localdate()}.xlsx')
        return Response({'period': period, 'periods': [{'key': k, 'label': v} for k, v in stats.PERIODS.items()], 'season': stats.season(), 'teams': teams})


class HealthView(APIView):
    def get(self, request):
        owner_only(request.user)
        return Response({'rows': stats.health(timezone.now()), 'teams': [{'key': k, 'label': v[2]} for k, v in stats.TEAMS.items()]})
