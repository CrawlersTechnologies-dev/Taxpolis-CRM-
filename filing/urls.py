from django.urls import path

from . import admin_tools, sheets, views

urlpatterns = [
    path('admin/sheet-import', sheets.ImportView.as_view(), name='admin-sheet-import'),
    path('admin/sheet-import/check', sheets.CheckView.as_view(), name='admin-sheet-check'),
    path('admin/cpa-files', admin_tools.CpaFilesView.as_view(), name='admin-cpa-files'),
    path('admin/cpa-files/move', admin_tools.MoveCpaFilesView.as_view(), name='admin-cpa-move'),
    path('admin/filed-archive', admin_tools.ArchiveView.as_view(), name='admin-archive'),
    path('admin/filed-archive/export', admin_tools.ArchiveExportView.as_view(), name='admin-archive-export'),
    path('admin/filed-archive/<str:case_id>', admin_tools.ArchiveFileView.as_view(), name='admin-archive-file'),
    path('filing/<str:case_id>/file', views.FileView.as_view(), name='filing-file'),
    path('filing/<str:case_id>/irs', views.IrsView.as_view(), name='filing-irs'),
    path('filing/<str:case_id>/inform', views.InformView.as_view(), name='filing-inform'),
]
