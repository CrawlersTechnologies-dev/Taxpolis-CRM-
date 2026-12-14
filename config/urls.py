"""
URL configuration for config project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import include, path

from accounts.phone_admin import PhoneVisibilityView
from cases import caserules
from portal import control as portal_control
from accounts.rolesapi import RoleResetView, RolesView, RoleView
from accounts.views import MeView, ScreenView

urlpatterns = [
    path('admin/', admin.site.urls),
    path('api/me', MeView.as_view(), name='me'),
    path('api/screens/<slug:screen>', ScreenView.as_view(), name='screen'),
    path('api/admin/roles', RolesView.as_view(), name='roles'),
    path('api/admin/phone-visibility', PhoneVisibilityView.as_view(), name='phone-visibility'),
    path('api/admin/case-rules', caserules.CaseRulesView.as_view(), name='admin-case-rules'),
    path('api/admin/portal', portal_control.PortalControlView.as_view(), name='admin-portal'),
    path('api/admin/portal/banners', portal_control.BannersView.as_view(), name='admin-portal-banners'),
    path('api/admin/portal/banners/<int:pk>', portal_control.BannerView.as_view(), name='admin-portal-banner'),
    path('api/admin/roles/<slug:role>', RoleView.as_view(), name='role'),
    path('api/admin/roles/<slug:role>/reset', RoleResetView.as_view(), name='role-reset'),
    path('api/', include('leads.urls')),
    path('api/', include('work.urls')),
    path('api/', include('signin.urls')),
    path('api/', include('audit.urls')),
    path('api/', include('cases.urls')),
    path('api/', include('securedata.urls')),
    path('api/', include('tickets.urls')),
    path('api/', include('compliance.urls')),
    path('api/', include('ownerdesk.urls')),
    path('api/', include('boards.urls')),
    path('api/', include('search.urls')),
    path('api/', include('hr.urls')),
    path('api/', include('portal.urls')),
    path('api/', include('doclinks.urls')),
    path('api/', include('messaging.urls')),
    path('api/', include('esign.urls')),
    path('api/', include('chat.urls')),
    path('api/', include('billing.urls')),
    path('api/', include('questionnaire.urls')),
    path('api/', include('quicklinks.urls')),
    path('api/', include('filing.urls')),
    path('api/', include('visibility.urls')),
    path('api/', include('inhouse.urls')),
    path('api/', include('devtools.urls')),
    path('api/', include('telephony.urls')),
]
