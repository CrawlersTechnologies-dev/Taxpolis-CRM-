from django.urls import path

from . import views

urlpatterns = [
    path('telephony/status', views.StatusView.as_view(), name='telephony-status'),
    path('telephony/simulate/sms', views.SimulateSmsView.as_view(), name='telephony-simulate-sms'),
]
