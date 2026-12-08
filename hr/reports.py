"""HR's Excel reports: the payroll sheet, payable days and overtime for one month. HR and the Owner only; each download is written to the audit log
because the payroll sheet holds salaries."""
from datetime import timedelta

from django.utils import timezone
from rest_framework.views import APIView

import xlsxio
from audit import core as audit

from . import calc, payroll
from .models import BreakPolicy, Employee
from .views import require_manager

OVERTIME_AFTER = 9 * 60  # minutes worked in a day before the extra counts as overtime (a 9-hour working day)


def _month(request):
    now = timezone.now()
    return payroll.valid_month(request.query_params.get('month', payroll.month_list(now)[1]), now), now


class PayrollExportView(APIView):
    def get(self, request):
        require_manager(request.user)
        month, now = _month(request)
        policy = BreakPolicy.get()
        rows = []
        for e in Employee.objects.select_related('profile'):
            if not e.gross_amount or not payroll.joined_by(e, month):
                continue
            c = payroll.compute(e, month, now, policy)
            rows.append([e.emp_id, e.profile.full_name, e.designation, c['gross'], c['basic'], c['hra'], c['special'], c['days'], c['lop'], c['lop_amt'],
                         c['brk_over'], c['brk_amt'], c['pf'], c['pt'], c['adv'], c['inc'], c['net']])
        head = ['Emp ID', 'Name', 'Designation', 'Gross', 'Basic', 'HRA', 'Special', 'Payable days', 'Loss of pay days', 'Loss of pay amount',
                'Extra break minutes', 'Break deduction', 'PF', 'Professional tax', 'Advance', 'Incentives', 'Net pay']
        audit.record(request, 'hr.payroll.export', f'Downloaded the payroll sheet for {payroll.month_label(month)} ({len(rows)} people)', month, result='alert')
        return xlsxio.response(xlsxio.build(head, rows, 'Payroll'), f'taxpolis_payroll_{month}.xlsx')


class PayableDaysExportView(APIView):
    def get(self, request):
        require_manager(request.user)
        month, now = _month(request)
        policy = BreakPolicy.get()
        rows = []
        for e in Employee.objects.select_related('profile'):
            if not payroll.joined_by(e, month):
                continue
            att = list(calc.month_rows(e.profile, month))
            b = calc.break_month(e, month=month, now=now, policy=policy)
            rows.append([e.emp_id, e.profile.full_name, e.designation, len(att), sum(1 for a in att if a.late_minutes), b['lop'], 30 - b['lop']])
        head = ['Emp ID', 'Name', 'Designation', 'Days present', 'Late days', 'Loss of pay days', 'Payable days']
        if request.query_params.get('as') == 'pdf':
            import pdfmini
            audit.record(request, 'hr.payable_days.export', f'Downloaded payable days (PDF) for {payroll.month_label(month)}', month)
            data = pdfmini.build(f'Payable days · {payroll.month_label(month)}', f'Taxpolis · {len(rows)} employees · loss of pay from extra break time, 30-day month',
                                 head, rows)
            return pdfmini.response(data, f'taxpolis_payable_days_{month}.pdf')
        audit.record(request, 'hr.payable_days.export', f'Downloaded payable days for {payroll.month_label(month)}', month)
        return xlsxio.response(xlsxio.build(head, rows, 'Payable days'), f'taxpolis_payable_days_{month}.xlsx')


class OvertimeExportView(APIView):
    def get(self, request):
        require_manager(request.user)
        month, now = _month(request)
        rows = []
        for e in Employee.objects.select_related('profile'):
            for a in calc.month_rows(e.profile, month).order_by('date'):
                if a.clock_out is None:
                    continue
                worked = calc.worked_minutes(a, now) + calc.day_break(a, now)  # time at the desk including breaks, against a 9-hour day
                if worked > OVERTIME_AFTER:
                    extra = worked - OVERTIME_AFTER
                    rows.append([e.emp_id, e.profile.full_name, a.date.isoformat(), round(worked / 60, 2), extra, round(extra / 60, 2)])
        head = ['Emp ID', 'Name', 'Date', 'Hours at work', 'Overtime minutes', 'Overtime hours']
        audit.record(request, 'hr.overtime.export', f'Downloaded the overtime report for {payroll.month_label(month)}', month)
        return xlsxio.response(xlsxio.build(head, rows, 'Overtime'), f'taxpolis_overtime_{month}.xlsx')
