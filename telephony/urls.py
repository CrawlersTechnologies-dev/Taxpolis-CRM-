from django.urls import path

from . import views

urlpatterns = [
    path('telephony/status', views.StatusView.as_view(), name='telephony-status'),
]
