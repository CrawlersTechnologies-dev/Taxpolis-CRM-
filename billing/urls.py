from django.urls import path

from . import dialer, referral_leads, referral_rules, referrals, summary, views

urlpatterns = [
    path('admin/referral-rules', referral_rules.ReferralRulesView.as_view(), name='referral-rules'),
    path('admin/referral-rules/model', referral_rules.ModelView.as_view(), name='referral-model'),
    path('admin/referral-rules/program', referral_rules.ProgramView.as_view(), name='referral-program'),
    path('billing/referral-grants/apply', referral_rules.ApplyGrantView.as_view(), name='referral-grant-apply'),
    path('billing/dialer', dialer.DialerView.as_view(), name='billing-dialer'),
    path('billing/summary', summary.BillingSummaryView.as_view(), name='billing-summary'),
    path('admin/referral-leads', referral_leads.ReferralLeadsView.as_view(), name='admin-referral-leads'),
    path('admin/referral-leads/assign', referral_leads.AssignView.as_view(), name='admin-referral-leads-assign'),
    path('admin/referral-leads/export', referral_leads.ExportView.as_view(), name='admin-referral-leads-export'),
    path('referral-leads/approve', referral_leads.ApproveView.as_view(), name='referral-leads-approve'),
    path('portal/referrals', referral_leads.MyReferralsView.as_view(), name='portal-referrals'),
    path('portal/referrals/payout', referral_leads.PayoutMethodView.as_view(), name='portal-referral-payout'),
    path('portal/referrals/invite', referral_leads.InviteFriendView.as_view(), name='portal-referral-invite'),
    path('billing/referrals', referrals.ReferralsView.as_view(), name='billing-referrals'),
    path('billing/referrals/pay', referrals.PayReferrerView.as_view(), name='billing-referrals-pay'),
    path('leads/<str:lead_id>/referral', referrals.LeadReferralView.as_view(), name='lead-referral'),
    path('portal/invoice/pay', views.PayView.as_view(), name='portal-invoice-pay'),
    path('billing/stripe/webhook', views.StripeWebhookView.as_view(), name='stripe-webhook'),
    path('cases/<str:case_id>/invoice', views.ShareInvoiceView.as_view(), name='case-invoice'),
    path('cases/<str:case_id>/fee', views.FeeChangeView.as_view(), name='case-fee-change'),
    path('cases/<str:case_id>/pay-link', views.PayLinkView.as_view(), name='case-pay-link'),
    path('cases/<str:case_id>/client-copy', views.ClientCopyView.as_view(), name='case-client-copy'),
    path('cases/<str:case_id>/payments', views.RecordPaymentView.as_view(), name='case-payment'),
    path('cases/<str:case_id>/invoice/remind', views.RemindView.as_view(), name='case-invoice-remind'),
    path('cases/<str:case_id>/confirm-payment', views.ConfirmPaymentView.as_view(), name='case-confirm-payment'),
]
