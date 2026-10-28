from django.urls import path

from . import views

urlpatterns = [
    path('templates', views.TemplateListView.as_view(), name='templates-list'),
    path('templates/<str:code>', views.TemplateDetailView.as_view(), name='template-detail'),
    path('templates/<str:code>/duplicate', views.TemplateDuplicateView.as_view(), name='template-duplicate'),
    path('templates/<str:code>/approve', views.TemplateApproveView.as_view(), name='template-approve'),
    path('articles', views.ArticleListView.as_view(), name='articles-list'),
    path('articles/<int:pk>', views.ArticleDetailView.as_view(), name='article-detail'),
]
