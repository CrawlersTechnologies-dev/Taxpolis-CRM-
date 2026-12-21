from django.urls import path

from . import views

urlpatterns = [
    path('upload/<str:token>/questionnaire', views.UploadQuestionnaireView.as_view(), name='upload-questionnaire'),
    path('cases/<str:case_id>/questionnaire', views.CaseQuestionnaireView.as_view(), name='case-questionnaire'),
    path('cases/<str:case_id>/questionnaire/fill', views.AgentFillView.as_view(), name='case-questionnaire-fill'),
    path('cases/<str:case_id>/questionnaire/skip', views.AgentSkipView.as_view(), name='case-questionnaire-skip'),
    path('cases/<str:case_id>/questionnaire/fill/export', views.AgentSheetExportView.as_view(), name='case-questionnaire-fill-export'),
    path('cases/<str:case_id>/questionnaire/fill/import', views.AgentSheetImportView.as_view(), name='case-questionnaire-fill-import'),
    path('cases/<str:case_id>/questionnaire/export', views.CaseSheetExportView.as_view(), name='case-questionnaire-export'),
    path('portal/sheet', views.MySheetView.as_view(), name='portal-sheet'),
    path('portal/sheet/export', views.MySheetExportView.as_view(), name='portal-sheet-export'),
    path('portal/sheet/import', views.MySheetImportView.as_view(), name='portal-sheet-import'),
]
