from django.urls import path

from . import data, views

urlpatterns = [
    path('portal/auth/request', views.RequestCodeView.as_view(), name='portal-request'),
    path('portal/auth/verify', views.VerifyView.as_view(), name='portal-verify'),
    path('portal/case', data.MyCaseView.as_view(), name='portal-case'),
    path('portal/details', data.MyDetailsView.as_view(), name='portal-details'),
    path('portal/tickets', data.TicketsView.as_view(), name='portal-tickets'),
    path('portal/tickets/<str:ticket_id>/reply', data.TicketReplyView.as_view(), name='portal-ticket-reply'),
]
