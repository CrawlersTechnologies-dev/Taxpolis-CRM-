from django.urls import path

from . import dialer, referred, sources, views

urlpatterns = [
    path('admin/lead-sources', sources.LeadSourcesView.as_view(), name='lead-sources'),
    path('admin/lead-sources/<int:pk>', sources.LeadSourceView.as_view(), name='lead-source'),
    path('leads', views.LeadListView.as_view(), name='leads'),
    path('leads/dialer', dialer.DialerView.as_view(), name='leads-dialer'),
    path('leads/analytics', dialer.AnalyticsView.as_view(), name='leads-analytics'),
    path('leads/agent-referrals', dialer.AgentReferralsView.as_view(), name='leads-agent-referrals'),
    path('portal/ref-open', dialer.ReferralLinkOpenedView.as_view(), name='portal-ref-open'),
    path('leads/agent-referrals/ask', dialer.AgentReferralAskView.as_view(), name='leads-agent-referral-ask'),
    path('leads/meta', views.LeadMetaView.as_view(), name='leads-meta'),
    path('leads/assign', views.LeadAssignView.as_view(), name='leads-assign'),
    path('leads/import', views.LeadImportView.as_view(), name='leads-import'),
    path('leads/import/preview', views.LeadImportPreviewView.as_view(), name='leads-import-preview'),
    path('leads/referred', referred.ReferredLeadView.as_view(), name='leads-referred'),
    path('leads/referrers', referred.ReferrersView.as_view(), name='leads-referrers'),
    path('leads/import/sample', views.LeadImportSampleView.as_view(), name='leads-import-sample'),
    path('leads/<str:lead_id>', views.LeadDetailView.as_view(), name='lead'),
    path('leads/<str:lead_id>/alt-contact', views.LeadAltContactView.as_view(), name='lead-alt-contact'),
    path('leads/<str:lead_id>/status', views.LeadStatusView.as_view(), name='lead-status'),
    path('leads/<str:lead_id>/notes', views.LeadNotesView.as_view(), name='lead-notes'),
    path('leads/<str:lead_id>/remarks', views.LeadRemarkView.as_view(), name='lead-remarks'),
    path('leads/<str:lead_id>/outside-hours', views.LeadOutsideHoursView.as_view(), name='lead-outside-hours'),
    path('leads/<str:lead_id>/notify', views.LeadNotifyView.as_view(), name='lead-notify'),
    path('leads/<str:lead_id>/second-agent', views.LeadSecondAgentView.as_view(), name='lead-second-agent'),
    path('leads/<str:lead_id>/lead-id', views.LeadIdView.as_view(), name='lead-id'),
]
