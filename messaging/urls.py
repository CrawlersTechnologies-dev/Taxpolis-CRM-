from django.urls import path

from . import bulk, conversation_views as cv, number_admin, views, whatsapp_views as wa

urlpatterns = [
    path('admin/whatsapp-numbers', number_admin.WhatsAppNumbersView.as_view(), name='whatsapp-numbers'),
    path('templates', views.TemplateListView.as_view(), name='templates-list'),
    path('templates/sync', views.TemplateSyncView.as_view(), name='templates-sync'),
    path('templates/<str:code>', views.TemplateDetailView.as_view(), name='template-detail'),
    path('templates/<str:code>/duplicate', views.TemplateDuplicateView.as_view(), name='template-duplicate'),
    path('templates/<str:code>/approve', views.TemplateApproveView.as_view(), name='template-approve'),
    path('conversations/bulk', bulk.BulkSendView.as_view(), name='conversations-bulk'),
    path('conversations', cv.ConversationListView.as_view(), name='conversations-list'),
    path('conversations/<str:lead_id>', cv.ConversationView.as_view(), name='conversation'),
    path('conversations/<str:lead_id>/send', cv.ConversationSendView.as_view(), name='conversation-send'),
    path('conversations/<str:lead_id>/read', cv.ConversationReadView.as_view(), name='conversation-read'),
    path('whatsapp/inbox', wa.InboxView.as_view(), name='whatsapp-inbox'),
    path('whatsapp/pull', wa.PullView.as_view(), name='whatsapp-pull'),
    path('whatsapp/simulate', wa.SimulateView.as_view(), name='whatsapp-simulate'),
    path('whatsapp/strays/<str:key>', wa.StrayView.as_view(), name='whatsapp-stray'),
    path('whatsapp/strays/<str:key>/link', wa.StrayLinkView.as_view(), name='whatsapp-stray-link'),
    path('webhooks/whatsapp', wa.WebhookView.as_view(), name='whatsapp-webhook'),
    path('webhooks/invytra', wa.InvytraWebhookView.as_view(), name='invytra-webhook'),
    path('articles', views.ArticleListView.as_view(), name='articles-list'),
    path('articles/<int:pk>', views.ArticleDetailView.as_view(), name='article-detail'),
    path('articles/<int:pk>/use', views.ArticleUseView.as_view(), name='article-use'),
]
