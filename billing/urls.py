from django.urls import path

from . import dialer, referrals, views

urlpatterns = [
    path('billing/dialer', dialer.DialerView.as_view(), name='billing-dialer'),
    path('billing/referrals', referrals.ReferralsView.as_view(), name='billing-referrals'),
    path('billing/referrals/pay', referrals.PayReferrerView.as_view(), name='billing-referrals-pay'),
    path('leads/<str:lead_id>/referral', referrals.LeadReferralView.as_view(), name='lead-referral'),
    path('portal/invoice/pay', views.PayView.as_view(), name='portal-invoice-pay'),
    path('billing/stripe/webhook', views.StripeWebhookView.as_view(), name='stripe-webhook'),
    path('cases/<str:case_id>/invoice', views.ShareInvoiceView.as_view(), name='case-invoice'),
    path('cases/<str:case_id>/payments', views.RecordPaymentView.as_view(), name='case-payment'),
    path('cases/<str:case_id>/invoice/remind', views.RemindView.as_view(), name='case-invoice-remind'),
    path('cases/<str:case_id>/confirm-payment', views.ConfirmPaymentView.as_view(), name='case-confirm-payment'),
]
