from django.urls import path

from . import views

urlpatterns = [
    path('telephony/status', views.StatusView.as_view(), name='telephony-status'),
    path('portal/texts', views.MyTextsView.as_view(), name='portal-texts'),
    path('telephony/calls',views.CallStartView.as_view(), name='telephony-call-start'),
    path('telephony/calls/<uuid:call_id>/answered', views.CallAnsweredView.as_view(), name='telephony-call-answered'),
    path('telephony/calls/<uuid:call_id>/end', views.CallEndView.as_view(), name='telephony-call-end'),
    path('telephony/simulate/sms', views.SimulateSmsView.as_view(), name='telephony-simulate-sms'),
]
