from django.urls import path

from . import views

urlpatterns = [
    path('chat/people', views.PeopleView.as_view(), name='chat-people'),
    path('chat/channels', views.ChannelListView.as_view(), name='chat-channels'),
    path('chat/dm', views.DmView.as_view(), name='chat-dm'),
    path('chat/groups', views.GroupCreateView.as_view(), name='chat-group-create'),
    path('chat/channels/<int:channel_id>', views.ChannelView.as_view(), name='chat-channel'),
    path('chat/channels/<int:channel_id>/send', views.SendView.as_view(), name='chat-send'),
    path('chat/channels/<int:channel_id>/read', views.ReadView.as_view(), name='chat-read'),
    path('chat/channels/<int:channel_id>/leave', views.LeaveView.as_view(), name='chat-leave'),
    path('chat/staff-dms', views.StaffDmListView.as_view(), name='chat-staff-dms'),
    path('chat/staff-dms/<int:channel_id>', views.StaffDmView.as_view(), name='chat-staff-dm'),
]
