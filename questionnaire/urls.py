from django.urls import path

from . import views

urlpatterns = [
    path('upload/<str:token>/questionnaire', views.UploadQuestionnaireView.as_view(), name='upload-questionnaire'),
    path('cases/<str:case_id>/questionnaire', views.CaseQuestionnaireView.as_view(), name='case-questionnaire'),
    path('cases/<str:case_id>/questionnaire/fill', views.AgentFillView.as_view(), name='case-questionnaire-fill'),
    path('cases/<str:case_id>/questionnaire/export', views.CaseSheetExportView.as_view(), name='case-questionnaire-export'),
    path('portal/sheet', views.MySheetView.as_view(), name='portal-sheet'),
    path('portal/sheet/export', views.MySheetExportView.as_view(), name='portal-sheet-export'),
    path('portal/sheet/import', views.MySheetImportView.as_view(), name='portal-sheet-import'),
]
