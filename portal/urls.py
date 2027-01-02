from django.urls import path

from . import existing, activity, data, extras, signups_admin, views

urlpatterns = [
    path('portal/auth/request', views.RequestCodeView.as_view(), name='portal-request'),
    path('portal/auth/verify', views.VerifyView.as_view(), name='portal-verify'),
    path('portal/signup/request', views.SignupRequestView.as_view(), name='portal-signup-request'),
    path('portal/signup/offer', views.SignupOfferView.as_view(), name='portal-signup-offer'),
    path('portal/signup/feedback', views.SignupFeedbackView.as_view(), name='portal-signup-feedback'),
    path('portal/signup/verify', views.SignupVerifyView.as_view(), name='portal-signup-verify'),
    path('admin/existing-clients/preview', existing.ExistingPreviewView.as_view(), name='existing-preview'),
    path('admin/existing-clients/sample', existing.ExistingSampleView.as_view(), name='existing-sample'),
    path('admin/existing-clients/import', existing.ExistingRunView.as_view(), name='existing-import'),
    path('admin/client-logins', existing.ClientLoginsView.as_view(), name='client-logins'),
    path('admin/client-logins/invite', existing.InviteView.as_view(), name='client-invite'),
    path('admin/signups', signups_admin.SignupsView.as_view(), name='admin-signups'),
    path('admin/signups/assign', signups_admin.AssignView.as_view(), name='admin-signups-assign'),
    path('admin/signups/export', signups_admin.ExportView.as_view(), name='admin-signups-export'),
    path('admin/signups/<str:lead_id>', signups_admin.DetailView.as_view(), name='admin-signup-detail'),
    path('admin/signups/<str:lead_id>/seen', signups_admin.SeenView.as_view(), name='admin-signup-seen'),
    path('portal/cases/<str:case_id>/documents', extras.AddDocumentView.as_view(), name='portal-add-document'),
    path('portal/inbox', extras.InboxView.as_view(), name='portal-inbox'),
    path('portal/previous', extras.PreviousYearsView.as_view(), name='portal-previous'),
    path('portal/previous/ask', extras.AskOlderYearView.as_view(), name='portal-previous-ask'),
    path('portal/activity', activity.ClientEventView.as_view(), name='portal-activity'),
    path('owner/client-activity', activity.ReportView.as_view(), name='owner-client-activity'),
    path('leads/<str:lead_id>/activity', activity.LeadActivityView.as_view(), name='lead-activity'),
    path('cases/<str:case_id>/activity', activity.CaseActivityView.as_view(), name='case-activity'),
    path('portal/case', data.MyCaseView.as_view(), name='portal-case'),
    path('portal/details', data.MyDetailsView.as_view(), name='portal-details'),
    path('portal/tickets', data.TicketsView.as_view(), name='portal-tickets'),
    path('portal/tickets/<str:ticket_id>/reply', data.TicketReplyView.as_view(), name='portal-ticket-reply'),
]
