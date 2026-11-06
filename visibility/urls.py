from django.urls import path

from . import views

urlpatterns = [path('admin/visibility', views.VisibilityView.as_view(), name='admin-visibility')]
