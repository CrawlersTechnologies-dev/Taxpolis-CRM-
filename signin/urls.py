from django.urls import path

from . import staff, views

urlpatterns = [
    path('staff', staff.StaffView.as_view(), name='staff'),
    path('auth/google', views.GoogleSignInView.as_view(), name='auth-google'),
]
