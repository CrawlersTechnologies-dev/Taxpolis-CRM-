from django.urls import path

from . import leave, payroll, shifts, views

urlpatterns = [
    path('hr/employees', views.EmployeeListView.as_view(), name='hr-employees'),
    path('hr/employees/<str:emp_id>', views.EmployeeDetailView.as_view(), name='hr-employee'),
    path('hr/employees/<str:emp_id>/break-allowance', views.AllowanceView.as_view(), name='hr-allowance'),
    path('hr/employees/<str:emp_id>/break-notify', views.BreakNotifyView.as_view(), name='hr-break-notify'),
    path('hr/breaks', views.BreaksView.as_view(), name='hr-breaks'),
    path('hr/live', views.LiveBoardView.as_view(), name='hr-live'),
    path('hr/me/attendance', views.MyAttendanceView.as_view(), name='hr-me'),
    path('hr/me/clock-in', views.ClockInView.as_view(), name='hr-clock-in'),
    path('hr/me/clock-out', views.ClockOutView.as_view(), name='hr-clock-out'),
    path('hr/me/break/start', views.BreakStartView.as_view(), name='hr-break-start'),
    path('hr/me/break/end', views.BreakEndView.as_view(), name='hr-break-end'),
    path('hr/leave', leave.LeaveView.as_view(), name='hr-leave'),
    path('hr/leave/<int:pk>/decide', leave.LeaveDecideView.as_view(), name='hr-leave-decide'),
    path('hr/shifts', shifts.ShiftsView.as_view(), name='hr-shifts'),
    path('hr/me/punch', shifts.PunchRequestView.as_view(), name='hr-punch'),
    path('hr/punch/<int:pk>/decide', shifts.PunchDecideView.as_view(), name='hr-punch-decide'),
    path('hr/payroll', payroll.PayrollView.as_view(), name='hr-payroll'),
    path('hr/payroll/send', payroll.SendView.as_view(), name='hr-payroll-send'),
    path('hr/payroll/<str:emp_id>/<str:month>', payroll.SlipView.as_view(), name='hr-slip'),
]
