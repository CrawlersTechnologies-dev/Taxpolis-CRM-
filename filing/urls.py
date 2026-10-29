from django.urls import path

from . import views

urlpatterns = [
    path('filing/<str:case_id>/file', views.FileView.as_view(), name='filing-file'),
    path('filing/<str:case_id>/irs', views.IrsView.as_view(), name='filing-irs'),
    path('filing/<str:case_id>/inform', views.InformView.as_view(), name='filing-inform'),
]
