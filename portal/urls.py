from django.urls import path

from . import views

urlpatterns = [
    path('portal/auth/request', views.RequestCodeView.as_view(), name='portal-request'),
    path('portal/auth/verify', views.VerifyView.as_view(), name='portal-verify'),
]
