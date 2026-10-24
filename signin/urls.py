from django.urls import path

from . import staff, views

urlpatterns = [
    path('staff', staff.StaffView.as_view(), name='staff'),
    path('auth/google', views.GoogleSignInView.as_view(), name='auth-google'),
    path('auth/verify-otp/', views.VerifyCodeView.as_view(), name='auth-verify-otp'),
    path('auth/resend-otp/', views.ResendCodeView.as_view(), name='auth-resend-otp'),
]
