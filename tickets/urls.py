from django.urls import path

from . import views

urlpatterns = [
    path('tickets', views.TicketListView.as_view(), name='tickets-list'),
    path('tickets/meta', views.TicketMetaView.as_view(), name='tickets-meta'),
    path('tickets/<str:ticket_id>', views.TicketDetailView.as_view(), name='ticket-detail'),
    path('tickets/<str:ticket_id>/reply', views.TicketReplyView.as_view(), name='ticket-reply'),
    path('tickets/<str:ticket_id>/close', views.TicketCloseView.as_view(), name='ticket-close'),
    path('tickets/<str:ticket_id>/reopen', views.TicketReopenView.as_view(), name='ticket-reopen'),
    path('tickets/<str:ticket_id>/convert', views.TicketConvertView.as_view(), name='ticket-convert'),
]
