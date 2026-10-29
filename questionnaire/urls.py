from django.urls import path

from . import views

urlpatterns = [
    path('upload/<str:token>/questionnaire', views.UploadQuestionnaireView.as_view(), name='upload-questionnaire'),
    path('cases/<str:case_id>/questionnaire', views.CaseQuestionnaireView.as_view(), name='case-questionnaire'),
]
