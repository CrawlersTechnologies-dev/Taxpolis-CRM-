from django.urls import path

from messaging import mailboxes

from . import staff, totp_views, views

urlpatterns = [
    path('staff', staff.StaffView.as_view(), name='staff'),
    path('auth/google', views.GoogleSignInView.as_view(), name='auth-google'),
    path('auth/verify-otp/', views.VerifyCodeView.as_view(), name='auth-verify-otp'),
    path('auth/resend-otp/', views.ResendCodeView.as_view(), name='auth-resend-otp'),
    path('auth/totp/verify', totp_views.VerifyTotpView.as_view(), name='auth-totp-verify'),
    path('auth/totp/setup', totp_views.SetupTotpView.as_view(), name='auth-totp-setup'),
    path('auth/totp/confirm', totp_views.ConfirmTotpView.as_view(), name='auth-totp-confirm'),
    path('me/security', totp_views.SecurityView.as_view(), name='me-security'),
    path('me/security/setup', totp_views.SecuritySetupView.as_view(), name='me-security-setup'),
    path('me/security/confirm', totp_views.SecurityConfirmView.as_view(), name='me-security-confirm'),
    path('me/email', mailboxes.MyEmailView.as_view(), name='me-email'),
    path('me/email/test', mailboxes.MyEmailTestView.as_view(), name='me-email-test'),
    path('admin/staff/<int:pk>/email', mailboxes.MyEmailView.as_view(), name='staff-email'),
    path('admin/staff/<int:pk>/email/test', mailboxes.MyEmailTestView.as_view(), name='staff-email-test'),
    path('me/security/recovery-codes', totp_views.NewRecoveryCodesView.as_view(), name='me-recovery-codes'),
    path('admin/security', totp_views.PolicyView.as_view(), name='admin-security'),
    path('staff/<int:profile_id>', staff.StaffDetailView.as_view(), name='staff-detail'),
    path('staff/<int:profile_id>/holding', staff.StaffHoldingView.as_view(), name='staff-holding'),
    path('staff/<int:profile_id>/deactivate', staff.DeactivateStaffView.as_view(), name='staff-deactivate'),
    path('staff/<int:profile_id>/reactivate', staff.ReactivateStaffView.as_view(), name='staff-reactivate'),
    path('staff/<int:profile_id>/totp/setup', totp_views.StaffTotpSetupView.as_view(), name='staff-totp-setup'),
    path('staff/<int:profile_id>/totp/confirm', totp_views.StaffTotpConfirmView.as_view(), name='staff-totp-confirm'),
    path('staff/<int:profile_id>/reset-totp', totp_views.ResetTotpView.as_view(), name='staff-reset-totp'),
    path('staff/<int:profile_id>/team-lead', staff.TeamLeadView.as_view(), name='staff-team-lead'),
]
