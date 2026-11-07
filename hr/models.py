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
    note = models.CharField(max_length=300, blank=True)  # why they clocked out early
    last_active = models.DateTimeField(null=True, blank=True)  # the last time the browser said they were working

    class Meta:
        ordering = ['-date']
        constraints = [models.UniqueConstraint(fields=['profile', 'date'], name='one_attendance_per_day')]


class AttendanceRules(models.Model):
    """Rules for idle time and automatic clock-in and clock-out (the row with id 1). 0 minutes means that rule is off."""

    idle_break = models.PositiveIntegerField(default=10)  # idle this long: an automatic break starts
    idle_out = models.PositiveIntegerField(default=60)    # idle this long: clocked out
    auto_in = models.BooleanField(default=False)          # clock in when they sign in
    auto_out = models.BooleanField(default=False)         # clock out when they sign out
    updated_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    @classmethod
    def get(cls):
        return cls.objects.get_or_create(pk=1)[0]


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


ADVANCE_STATUSES = ['Requested', 'Approved', 'Rejected']
APPRAISAL_STATES = ['Not started', 'Self review done', 'Manager review', 'Letter sent']
INCREMENT_BY_RATING = {5: 15, 4: 10, 3: 7, 2: 3, 1: 0}
LETTER_TYPES = {'offer': 'Offer letter', 'appointment': 'Appointment letter', 'warning': 'Warning letter', 'appraisal': 'Appraisal & increment letter',
                'showcause': 'Show-cause notice', 'relieving': 'Relieving & experience letter'}
SIGNED_TYPES = ('offer', 'appointment')  # the others are only acknowledged


class Advance(models.Model):
    """Salary paid early and taken back in equal parts from the next payslips."""

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name='advances')
    amount = EncryptedTextField()  # rupees
    reason = models.CharField(max_length=300)
    installments = models.PositiveSmallIntegerField(default=2)
    start_month = models.CharField(max_length=7)  # first month it is taken back
    status = models.CharField(max_length=10, default='Requested', db_index=True)
    requested_at = models.DateTimeField(default=timezone.now)
    decided_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    decided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-requested_at', '-id']

    @property
    def rupees(self):
        return int(self.amount)


class Appraisal(models.Model):
    """One person's review for one yearly cycle."""

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name='appraisals')
    cycle = models.CharField(max_length=40)
    self_rating = models.PositiveSmallIntegerField(null=True, blank=True)
    self_comment = models.CharField(max_length=500, blank=True)
    manager_rating = models.PositiveSmallIntegerField(null=True, blank=True)
    status = models.CharField(max_length=20, default='Not started')

    class Meta:
        constraints = [models.UniqueConstraint(fields=['employee', 'cycle'], name='one_appraisal_per_cycle')]


class Letter(models.Model):
    """An offer, appointment, warning, appraisal, show-cause or relieving letter."""

    kind = models.CharField(max_length=12)
    employee = models.ForeignKey(Employee, null=True, blank=True, on_delete=models.CASCADE, related_name='letters')
    cand_name = models.CharField(max_length=150, blank=True)   # offers go to a candidate who is not on the team yet
    cand_email = models.EmailField(blank=True)
    cand_designation = models.CharField(max_length=60, blank=True)
    amount = EncryptedTextField(null=True, blank=True)  # offer: monthly gross; appraisal: the new monthly gross
    join_on = models.DateField(null=True, blank=True)
    level = models.CharField(max_length=10, blank=True)
    reason = models.TextField(blank=True)
    increment = models.PositiveSmallIntegerField(null=True, blank=True)
    effective = models.DateField(null=True, blank=True)
    last_day = models.DateField(null=True, blank=True)
    note = models.CharField(max_length=300, blank=True)
    status = models.CharField(max_length=14, default='Draft', db_index=True)
    created_by = models.ForeignKey(Profile, null=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(default=timezone.now)
    sent_at = models.DateTimeField(null=True, blank=True)
    viewed_at = models.DateTimeField(null=True, blank=True)
    signed_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at', '-id']

    @property
    def letter_id(self):
        return f'HRL-{self.pk:03d}'


class IncentiveRates(models.Model):
    """The incentive rate per team (one row). Only differences from the shipped rates need to be stored."""

    data = models.JSONField(default=dict)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')


class Incentive(models.Model):
    """A reward added to one month's pay. HR adds it, the Owner approves it, and only approved ones reach the payslip."""

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name='incentives')
    month = models.CharField(max_length=7, db_index=True)  # 2026-10
    type = models.CharField(max_length=40)
    amount_enc = EncryptedTextField()  # rupees; pay figures are encrypted like salary
    reason = models.CharField(max_length=200)
    by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(default=timezone.now)
    status = models.CharField(max_length=10, default='pending', db_index=True)  # pending, approved, rejected
    approved_by = models.ForeignKey(Profile, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    approved_at = models.DateTimeField(null=True, blank=True)
    auto = models.BooleanField(default=False)  # added from the performance suggestions

    class Meta:
        ordering = ['-created_at', '-id']

    @property
    def amount(self):
        try:
            return int(self.amount_enc or 0)
        except ValueError:
            return 0

    @amount.setter
    def amount(self, v):
        self.amount_enc = str(int(v))
