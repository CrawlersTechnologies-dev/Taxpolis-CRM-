from django.urls import path

from . import views

urlpatterns = [
    path('owner/dashboard', views.DashboardView.as_view(), name='owner-dashboard'),
    path('owner/daily', views.DailyView.as_view(), name='owner-daily'),
    path('owner/daily/send', views.DailySendView.as_view(), name='owner-daily-send'),
    path('owner/scorecards', views.ScorecardsView.as_view(), name='owner-scorecards'),
]
