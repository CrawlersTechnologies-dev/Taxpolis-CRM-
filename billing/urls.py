from django.urls import path

from . import views

urlpatterns = [
    path('cases/<str:case_id>/invoice', views.ShareInvoiceView.as_view(), name='case-invoice'),
    path('cases/<str:case_id>/payments', views.RecordPaymentView.as_view(), name='case-payment'),
    path('cases/<str:case_id>/invoice/remind', views.RemindView.as_view(), name='case-invoice-remind'),
    path('cases/<str:case_id>/confirm-payment', views.ConfirmPaymentView.as_view(), name='case-confirm-payment'),
]
