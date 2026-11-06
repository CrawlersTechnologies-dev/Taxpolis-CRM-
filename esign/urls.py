from django.urls import path

from . import views

urlpatterns = [
    path('esign/<str:case_id>/start', views.StartView.as_view(), name='esign-start'),
    path('esign/<str:case_id>/contact', views.ContactView.as_view(), name='esign-contact'),
    path('esign/<str:case_id>/signed', views.SignedView.as_view(), name='esign-signed'),
    path('esign/<str:case_id>/verify', views.VerifyView.as_view(), name='esign-verify'),
    path('esign/<str:case_id>/unlock', views.UnlockView.as_view(), name='esign-unlock'),
    path('portal/sign/<str:case_id>', views.MySignatureView.as_view(), name='portal-sign'),
]
