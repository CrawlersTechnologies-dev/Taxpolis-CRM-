from django.urls import path

from . import bookings, dialer, views

urlpatterns = [
    path('tickets/leads', dialer.LeadsView.as_view(), name='tickets-leads'),
    path('tickets/dialer', dialer.DialerView.as_view(), name='tickets-dialer'),
    path('tickets/<str:ticket_id>/call', dialer.CallView.as_view(), name='ticket-call'),
    path('support/calls', bookings.CallsView.as_view(), name='cpa-calls'),
    path('support/calls/<int:pk>', bookings.CallView.as_view(), name='cpa-call'),
    path('tickets', views.TicketListView.as_view(), name='tickets-list'),
    path('tickets/meta', views.TicketMetaView.as_view(), name='tickets-meta'),
    path('tickets/<str:ticket_id>', views.TicketDetailView.as_view(), name='ticket-detail'),
    path('tickets/<str:ticket_id>/reply', views.TicketReplyView.as_view(), name='ticket-reply'),
    path('tickets/<str:ticket_id>/close', views.TicketCloseView.as_view(), name='ticket-close'),
    path('tickets/<str:ticket_id>/resolve', views.TicketResolveView.as_view(), name='ticket-resolve'),
    path('tickets/<str:ticket_id>/reopen', views.TicketReopenView.as_view(), name='ticket-reopen'),
    path('tickets/<str:ticket_id>/convert', views.TicketConvertView.as_view(), name='ticket-convert'),
]
