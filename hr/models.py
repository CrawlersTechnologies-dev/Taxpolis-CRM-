from django.db import models
from django.utils import timezone

from accounts.models import Profile
from securedata.fields import EncryptedTextField

STATUSES = ['Active', 'Probation', 'Notice period']
DESIGNATIONS = ['Calling agent', 'Document process executive', 'Billing executive', 'Client support executive',
                'Tax preparer (CPA)', 'Compliance officer', 'HR executive']
BREAK_KINDS = ['Lunch', 'Tea', 'Other']


class Employee(models.Model):
    """The HR record for one staff member. The monthly gross is stored encrypted and is only read on the server."""

    profile = models.OneToOneField(Profile, on_delete=models.CASCADE, related_name='employee')
    emp_id = models.CharField(max_length=20, unique=True, blank=True)
    designation = models.CharField(max_length=60)
    status = models.CharField(max_length=20, default='Probation')
    join_date = models.DateField()
    gross = EncryptedTextField(null=True, blank=True)  # monthly, in rupees
    bank_name = models.CharField(max_length=80, blank=True)
    bank_last4 = models.CharField(max_length=4, blank=True)
    shift_start = models.TimeField(null=True, blank=True)  # India time; empty means no late tracking
    break_extra = models.PositiveIntegerField(null=True, blank=True)  # this person's monthly extra-break minutes, if not the team default
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['emp_id']

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if not self.emp_id:
            self.emp_id = f'TP-E{100 + self.pk}'
            super().save(update_fields=['emp_id'])

    @property
    def gross_amount(self):
        return int(self.gross) if self.gross else 0


class BreakPolicy(models.Model):
    """The one set of break rules for the whole team (the row with id 1)."""

    daily = models.PositiveIntegerField(default=60)    # minutes of break per day with no penalty
    extra = models.PositiveIntegerField(default=120)   # extra minutes per month before a penalty
    mode = models.CharField(max_length=10, default='lop')  # 'lop' (loss of pay) or 'deduct' (per minute)
    block = models.PositiveIntegerField(default=30)    # loss of pay: half a day for every this many minutes over

    @classmethod
    def get(cls):
        return cls.objects.get_or_create(pk=1)[0]


class Attendance(models.Model):
    """One working day for one person: when they clocked in and out and how long they were on break."""

    profile = models.ForeignKey(Profile, on_delete=models.CASCADE, related_name='attendance')
    date = models.DateField()  # the shift's day in India time
    clock_in = models.DateTimeField()
    clock_out = models.DateTimeField(null=True, blank=True)
    late_minutes = models.PositiveIntegerField(default=0)
    break_minutes = models.PositiveIntegerField(default=0)
    break_kind = models.CharField(max_length=10, blank=True)
    break_started = models.DateTimeField(null=True, blank=True)
    auto_closed = models.BooleanField(default=False)  # they forgot to clock out and the system closed the day

    class Meta:
        ordering = ['-date']
        constraints = [models.UniqueConstraint(fields=['profile', 'date'], name='one_attendance_per_day')]


LEAVE_QUOTA = {'Casual': 12, 'Sick': 8, 'Earned': 15}  # days per calendar year
TEAMS = ['Calling agents', 'Document process', 'Billing', 'Support', 'CPA', 'HR and admin']
TEAM_OF = {'Calling agent': 'Calling agents', 'Document process executive': 'Document process', 'Billing executive': 'Billing',
           'Client support executive': 'Support', 'Tax preparer (CPA)': 'CPA', 'Compliance officer': 'HR and admin', 'HR executive': 'HR and admin'}


class ShiftTeam(models.Model):
    """When one team works, in India time. Anyone without their own shift start uses their team's."""

    team = models.CharField(max_length=30, unique=True)
    start = models.TimeField()
    end = models.TimeField()
    days = models.CharField(max_length=30, default='Mon-Fri')

    class Meta:
        ordering = ['id']


class LeaveRequest(models.Model):
    profile = models.ForeignKey(Profile, on_delete=models.CASCADE, related_name='leave_requests')
    kind = models.CharField(max_length=10)  # Casual, Sick or Earned
    from_date = models.DateField()
    to_date = models.DateField()
    half = models.BooleanField(default=False)
    days = models.DecimalField(max_digits=4, decimal_places=1)
    reason = models.CharField(max_length=300, blank=True)
    status = models.CharField(max_length=10, default='pending', db_index=True)  # pending, approved, rejected
    decided_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    decided_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-created_at', '-id']


class PunchRequest(models.Model):
    """A request to fix a missed clock-in or clock-out."""

    profile = models.ForeignKey(Profile, on_delete=models.CASCADE, related_name='punch_requests')
    date = models.DateField()
    kind = models.CharField(max_length=10)  # 'in' or 'out'
    at_time = models.TimeField()  # India time
    reason = models.CharField(max_length=300)
    status = models.CharField(max_length=10, default='pending', db_index=True)
    decided_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    decided_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-created_at', '-id']


class Payslip(models.Model):
    """A payslip that has been sent. The figures are frozen at that moment and stored encrypted."""

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name='payslips')
    month = models.CharField(max_length=7)  # 2026-09
    data = EncryptedTextField()  # JSON of every figure on the slip
    sent_at = models.DateTimeField(default=timezone.now)
    sent_by = models.ForeignKey(Profile, null=True, on_delete=models.SET_NULL, related_name='+')
    viewed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-month']
        constraints = [models.UniqueConstraint(fields=['employee', 'month'], name='one_payslip_per_month')]
