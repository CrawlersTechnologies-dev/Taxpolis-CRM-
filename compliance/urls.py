from django.urls import path

from . import archive, comms, incidents, loginalerts, overview, review, signins, warnings, watch

urlpatterns = [
    path('compliance/warnings', warnings.WarningListView.as_view(), name='cmp-warnings'),
    path('compliance/warnings/mine', warnings.MyWarningsView.as_view(), name='cmp-warnings-mine'),
    path('compliance/warnings/<str:warning_id>/ack', warnings.AcknowledgeView.as_view(), name='cmp-warning-ack'),
]
urlpatterns += [
    path('compliance/incidents', incidents.IncidentListView.as_view(), name='cmp-incidents'),
    path('compliance/incidents/<str:incident_id>/status', incidents.IncidentStatusView.as_view(), name='cmp-incident-status'),
]
urlpatterns += [
    path('compliance/review', review.ReviewListView.as_view(), name='cmp-review'),
    path('compliance/review/<str:kind>/<int:ref>', review.ReviewVerdictView.as_view(), name='cmp-review-verdict'),
]
urlpatterns += [path('compliance/archive', archive.ArchiveView.as_view(), name='cmp-archive')]
urlpatterns += [
    path('compliance/comms', comms.CommsView.as_view(), name='cmp-comms'),
    path('compliance/comms/<str:kind>/<int:ref>', comms.CommsVerdictView.as_view(), name='cmp-comms-verdict'),
    path('compliance/rules', comms.RulesView.as_view(), name='cmp-rules'),
    path('compliance/rules/<int:pk>', comms.RuleView.as_view(), name='cmp-rule'),
]
urlpatterns += [
    path('compliance/lead-watch', watch.LeadWatchView.as_view(), name='cmp-lead-watch'),
    path('compliance/response-sla', watch.ResponseSlaView.as_view(), name='cmp-response-sla'),
]
urlpatterns += [
    path('compliance/signins', signins.SigninListView.as_view(), name='cmp-signins'),
    path('compliance/signins/<int:event_id>/review', signins.SigninReviewView.as_view(), name='cmp-signin-review'),
]
urlpatterns += [
    path('compliance/agents', overview.AgentActivityView.as_view(), name='cmp-agents'),
    path('compliance/overview', overview.OverviewView.as_view(), name='cmp-overview'),
]
urlpatterns += [
    path('admin/login-alerts', loginalerts.LoginAlertsView.as_view(), name='login-alerts'),
    path('admin/login-alerts/test', loginalerts.TestAlertView.as_view(), name='login-alerts-test'),
]
