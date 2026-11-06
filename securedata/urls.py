from django.urls import path

from . import views

urlpatterns = [
    path('leads/<str:lead_id>/protected', views.ProtectedDetailsView.as_view(), name='protected-details'),
    path('leads/<str:lead_id>/refund-cheque', views.ChequeView.as_view(), name='refund-cheque'),
    path('leads/<str:lead_id>/protected/reveal', views.RevealView.as_view(), name='protected-reveal'),
]
