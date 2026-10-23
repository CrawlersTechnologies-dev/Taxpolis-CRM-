from django.urls import path

from . import views

urlpatterns = [
    path('leads', views.LeadListView.as_view(), name='leads'),
    path('leads/meta', views.LeadMetaView.as_view(), name='leads-meta'),
    path('leads/assign', views.LeadAssignView.as_view(), name='leads-assign'),
    path('leads/import', views.LeadImportView.as_view(), name='leads-import'),
    path('leads/import/preview', views.LeadImportPreviewView.as_view(), name='leads-import-preview'),
    path('leads/import/sample', views.LeadImportSampleView.as_view(), name='leads-import-sample'),
    path('leads/<str:lead_id>', views.LeadDetailView.as_view(), name='lead'),
    path('leads/<str:lead_id>/status', views.LeadStatusView.as_view(), name='lead-status'),
    path('leads/<str:lead_id>/remarks', views.LeadRemarkView.as_view(), name='lead-remarks'),
    path('leads/<str:lead_id>/notify', views.LeadNotifyView.as_view(), name='lead-notify'),
    path('leads/<str:lead_id>/second-agent', views.LeadSecondAgentView.as_view(), name='lead-second-agent'),
    path('leads/<str:lead_id>/lead-id', views.LeadIdView.as_view(), name='lead-id'),
]
