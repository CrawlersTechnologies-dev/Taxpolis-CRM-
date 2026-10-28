from django.urls import path

from . import warnings

urlpatterns = [
    path('compliance/warnings', warnings.WarningListView.as_view(), name='cmp-warnings'),
    path('compliance/warnings/mine', warnings.MyWarningsView.as_view(), name='cmp-warnings-mine'),
    path('compliance/warnings/<str:warning_id>/ack', warnings.AcknowledgeView.as_view(), name='cmp-warning-ack'),
]
