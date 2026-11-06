from django.urls import path

from . import data, signups_admin, views

urlpatterns = [
    path('portal/auth/request', views.RequestCodeView.as_view(), name='portal-request'),
    path('portal/auth/verify', views.VerifyView.as_view(), name='portal-verify'),
    path('portal/signup/request', views.SignupRequestView.as_view(), name='portal-signup-request'),
    path('portal/signup/verify', views.SignupVerifyView.as_view(), name='portal-signup-verify'),
    path('admin/signups', signups_admin.SignupsView.as_view(), name='admin-signups'),
    path('admin/signups/assign', signups_admin.AssignView.as_view(), name='admin-signups-assign'),
    path('admin/signups/export', signups_admin.ExportView.as_view(), name='admin-signups-export'),
    path('admin/signups/<str:lead_id>/seen', signups_admin.SeenView.as_view(), name='admin-signup-seen'),
    path('portal/case', data.MyCaseView.as_view(), name='portal-case'),
    path('portal/details', data.MyDetailsView.as_view(), name='portal-details'),
    path('portal/tickets', data.TicketsView.as_view(), name='portal-tickets'),
    path('portal/tickets/<str:ticket_id>/reply', data.TicketReplyView.as_view(), name='portal-ticket-reply'),
]
