from django.urls import path

from . import views

urlpatterns = [
    path('quick-links', views.QuickLinksView.as_view(), name='quick-links'),
    path('admin/quick-links', views.AdminQuickLinksView.as_view(), name='admin-quick-links'),
    path('admin/quick-links/<int:pk>', views.AdminQuickLinkView.as_view(), name='admin-quick-link'),
]
