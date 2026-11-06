from django.urls import path

from . import views

urlpatterns = [
    path('inhouse', views.ListView.as_view(), name='inhouse'),
    path('inhouse/meta', views.MetaView.as_view(), name='inhouse-meta'),
    path('inhouse/for/<str:kind>/<str:ref>', views.ForCaseView.as_view(), name='inhouse-for'),
    path('inhouse/<str:ticket_id>', views.DetailView.as_view(), name='inhouse-ticket'),
    path('inhouse/<str:ticket_id>/remind', views.RemindView.as_view(), name='inhouse-remind'),
    path('tickets/<str:ticket_id>/send-to-team', views.SendToTeamView.as_view(), name='ticket-send-to-team'),
]
