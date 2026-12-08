from django.urls import path

from . import views

urlpatterns = [
    path('boards/all', views.AllBoardsView.as_view(), name='boards-all'),
    path('boards/<str:team>', views.BoardView.as_view(), name='board'),
    path('owner/team-report', views.TeamReportView.as_view(), name='owner-team-report'),
    path('owner/health', views.HealthView.as_view(), name='owner-health'),
    path('owner/people/<int:pk>', views.PersonView.as_view(), name='owner-person'),
]
