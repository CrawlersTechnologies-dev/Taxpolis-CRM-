from django.urls import path

from . import views

urlpatterns = [
    path('work/home', views.HomeView.as_view(), name='work-home'),
    path('work/tasks/<int:task_id>/toggle', views.TaskToggleView.as_view(), name='task-toggle'),
    path('work/notifications', views.NotificationsView.as_view(), name='notifications'),
    path('work/notifications/all', views.AllNotificationsView.as_view(), name='notifications-all'),
    path('work/badges', views.BadgesView.as_view(), name='badges'),
]
