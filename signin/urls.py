from django.urls import path

from . import staff

urlpatterns = [
    path('staff', staff.StaffView.as_view(), name='staff'),
]
