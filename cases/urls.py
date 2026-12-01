from django.urls import path

from . import docfields, firms, ownertools, views

urlpatterns = [
    path('admin/doc-fields', docfields.FieldsView.as_view(), name='admin-doc-fields'),
    path('admin/doc-flow', docfields.FlowView.as_view(), name='admin-doc-flow'),
    path('admin/doc-fields/<int:pk>', docfields.FieldView.as_view(), name='admin-doc-field'),
    path('admin/cpa-firms', firms.FirmsView.as_view(), name='admin-cpa-firms'),
    path('admin/cpa-firms/<int:pk>', firms.FirmView.as_view(), name='admin-cpa-firm'),
    path('admin/cpa-firms/<int:pk>/default', firms.DefaultFirmView.as_view(), name='admin-cpa-firm-default'),
    path('admin/cases/<str:case_id>/override', ownertools.CaseOverrideView.as_view(), name='case-override'),
    path('cases', views.CaseListView.as_view(), name='cases-list'),
    path('cases/meta', views.CaseMetaView.as_view(), name='cases-meta'),
    path('cases/review-stats', views.ReviewStatsView.as_view(), name='cases-review-stats'),
    path('cases/from-lead/<str:lead_id>', views.CaseFromLeadView.as_view(), name='cases-from-lead'),
    path('cases/<str:case_id>', views.CaseDetailView.as_view(), name='case-detail'),
    path('cases/<str:case_id>/docs', views.CaseAddDocView.as_view(), name='case-doc-add'),
    path('cases/<str:case_id>/docs/<int:doc_id>/review', views.CaseReviewDocView.as_view(), name='case-doc-review'),
    path('cases/<str:case_id>/docs/approve-all', views.CaseApproveAllDocsView.as_view(), name='case-docs-approve-all'),
    path('cases/<str:case_id>/external-docs', views.CaseExternalDocsView.as_view(), name='case-external-docs'),
    path('cases/<str:case_id>/file-info', views.CaseFileInfoView.as_view(), name='case-file-info'),
    path('cases/<str:case_id>/send-to-process', views.CaseSendToProcessView.as_view(), name='case-send-to-process'),
    path('cases/<str:case_id>/reopen-upload', views.CaseReopenView.as_view(), name='case-reopen-upload'),
    path('cases/<str:case_id>/cpa-back', views.CaseCpaBackView.as_view(), name='case-cpa-back'),
    path('cases/<str:case_id>/billing-note', views.CaseBillingNoteView.as_view(), name='case-billing-note'),
    path('cases/<str:case_id>/take', views.CaseTakeView.as_view(), name='case-take'),
    path('cases/<str:case_id>/approve', views.CaseApproveView.as_view(), name='case-approve'),
    path('cases/<str:case_id>/quote', views.CaseQuoteView.as_view(), name='case-quote'),
    path('cases/<str:case_id>/estimate', views.CaseEstimateView.as_view(), name='case-estimate'),
    path('cases/<str:case_id>/return', views.CaseReturnView.as_view(), name='case-return'),
    path('cases/<str:case_id>/resubmit', views.CaseResubmitView.as_view(), name='case-resubmit'),
    path('cases/<str:case_id>/submit', views.CaseSubmitView.as_view(), name='case-submit'),
]
