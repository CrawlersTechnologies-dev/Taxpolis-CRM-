from django.urls import path

from . import admin_tools, dues, returncopy, sheets, views

urlpatterns = [
    path('admin/sheet-import', sheets.ImportView.as_view(), name='admin-sheet-import'),
    path('admin/sheet-import/check', sheets.CheckView.as_view(), name='admin-sheet-check'),
    path('admin/sheet-import/sample', sheets.SampleView.as_view(), name='admin-sheet-sample'),
    path('admin/sheet-import/excel', sheets.ExcelView.as_view(), name='admin-sheet-excel'),
    path('admin/cpa-files', admin_tools.CpaFilesView.as_view(), name='admin-cpa-files'),
    path('admin/cpa-files/move', admin_tools.MoveCpaFilesView.as_view(), name='admin-cpa-move'),
    path('admin/filed-archive', admin_tools.ArchiveView.as_view(), name='admin-archive'),
    path('admin/filed-archive/export', admin_tools.ArchiveExportView.as_view(), name='admin-archive-export'),
    path('admin/filed-archive/<str:case_id>', admin_tools.ArchiveFileView.as_view(), name='admin-archive-file'),
    path('cases/<str:case_id>/dues', dues.DuesView.as_view(), name='case-dues'),
    path('cases/<str:case_id>/dues/status', dues.DuesStatusView.as_view(), name='case-dues-status'),
    path('cases/<str:case_id>/dues/debit', dues.DebitView.as_view(), name='case-dues-debit'),
    path('cases/<str:case_id>/dues/debit/added', dues.DebitAddedView.as_view(), name='case-dues-debit-added'),
    path('cases/<str:case_id>/dues/debit/reveal', dues.DebitRevealView.as_view(), name='case-dues-debit-reveal'),
    path('support/irs-dues', dues.SupportListView.as_view(), name='support-irs-dues'),
    path('cases/<str:case_id>/return-copy', returncopy.ReturnCopyView.as_view(), name='case-return-copy'),
    path('cases/<str:case_id>/return-copy/download', returncopy.ReturnCopyDownloadView.as_view(), name='case-return-copy-download'),
    path('portal/cases/<str:case_id>/return-copy', returncopy.ClientReturnCopyView.as_view(), name='portal-return-copy'),
    path('filing/<str:case_id>/file', views.FileView.as_view(), name='filing-file'),
    path('filing/<str:case_id>/irs', views.IrsView.as_view(), name='filing-irs'),
    path('filing/<str:case_id>/inform', views.InformView.as_view(), name='filing-inform'),
]
