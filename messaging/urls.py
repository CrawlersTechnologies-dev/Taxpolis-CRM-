from django.urls import path

from . import conversation_views as cv, views

urlpatterns = [
    path('templates', views.TemplateListView.as_view(), name='templates-list'),
    path('templates/<str:code>', views.TemplateDetailView.as_view(), name='template-detail'),
    path('templates/<str:code>/duplicate', views.TemplateDuplicateView.as_view(), name='template-duplicate'),
    path('templates/<str:code>/approve', views.TemplateApproveView.as_view(), name='template-approve'),
    path('conversations', cv.ConversationListView.as_view(), name='conversations-list'),
    path('conversations/<str:lead_id>', cv.ConversationView.as_view(), name='conversation'),
    path('conversations/<str:lead_id>/send', cv.ConversationSendView.as_view(), name='conversation-send'),
    path('conversations/<str:lead_id>/read', cv.ConversationReadView.as_view(), name='conversation-read'),
    path('articles', views.ArticleListView.as_view(), name='articles-list'),
    path('articles/<int:pk>', views.ArticleDetailView.as_view(), name='article-detail'),
]
