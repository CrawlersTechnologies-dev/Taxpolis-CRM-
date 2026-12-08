from django.urls import path

from . import admin_views, views

urlpatterns = [
    path('admin/doc-links', admin_views.LinksView.as_view(), name='admin-doc-links'),
    path('admin/doc-links/<str:case_id>', admin_views.LinkView.as_view(), name='admin-doc-link'),
    # public: the secret link is the key
    path('upload/<str:token>', views.UploadPageView.as_view(), name='upload-page'),
    path('upload/<str:token>/docs', views.AddDocView.as_view(), name='upload-add-doc'),
    path('upload/<str:token>/docs/<int:doc_id>', views.UploadFileView.as_view(), name='upload-file'),
    path('upload/<str:token>/answers', views.AnswersView.as_view(), name='upload-answers'),
    path('upload/<str:token>/submit', views.UploadSubmitView.as_view(), name='upload-submit'),
    # staff
    path('cases/<str:case_id>/doc-link', views.StaffLinkView.as_view(), name='doc-link'),
    path('cases/<str:case_id>/doc-link/email', views.StaffLinkEmailView.as_view(), name='doc-link-email'),
    path('cases/<str:case_id>/doc-link/shared', views.StaffLinkSharedView.as_view(), name='doc-link-shared'),
    path('docs/<int:doc_id>/download', views.DownloadView.as_view(), name='doc-download'),
]
