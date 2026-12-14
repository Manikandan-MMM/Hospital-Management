from datetime import datetime, timedelta

from django.conf import settings
from django.core.validators import FileExtensionValidator
from django.db import models
from django.db.models import Sum
from django.utils import timezone

User = settings.AUTH_USER_MODEL


class Profile(models.Model):
    ADMIN, DOCTOR, NURSE, LAB, PATIENT = 'admin', 'doctor', 'nurse', 'lab', 'patient'
    ROLES = [(ADMIN, 'Administrator'), (DOCTOR, 'Doctor'), (NURSE, 'Front desk / Nurse'),
             (LAB, 'Lab technician'), (PATIENT, 'Patient')]
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='profile')
    role = models.CharField(max_length=10, choices=ROLES)

    def __str__(self):
        return f'{self.user} ({self.role})'


class Department(models.Model):
    name = models.CharField(max_length=80, unique=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class Doctor(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='doctor')
    department = models.ForeignKey(Department, on_delete=models.PROTECT)
    specialty = models.CharField(max_length=80, blank=True)
    start_time = models.TimeField(default='09:00')
    end_time = models.TimeField(default='17:00')
    slot_minutes = models.PositiveSmallIntegerField(default=30)

    def __str__(self):
        return f'Dr. {self.user.get_full_name() or self.user.username}'


class Patient(models.Model):
    GENDERS = [('F', 'Female'), ('M', 'Male'), ('O', 'Other')]
    user = models.OneToOneField(User, null=True, blank=True, on_delete=models.SET_NULL,
                                related_name='patient')
    mrn = models.CharField('Patient ID', max_length=12, unique=True, editable=False)
    name = models.CharField(max_length=120)
    dob = models.DateField('Date of birth')
    gender = models.CharField(max_length=1, choices=GENDERS)
    phone = models.CharField(max_length=20)
    blood_group = models.CharField(max_length=3, blank=True)
    allergies = models.TextField(blank=True)
    chronic_conditions = models.TextField(blank=True)
    emergency_contact = models.CharField(max_length=120, blank=True)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']
        constraints = [models.UniqueConstraint(fields=['name', 'dob', 'phone'],
                                               name='uniq_patient_identity')]

    def save(self, *a, **kw):
        if not self.mrn:
            last = Patient.objects.order_by('-id').first()
            self.mrn = f'P{(last.id + 1 if last else 1):06d}'
        super().save(*a, **kw)

    @property
    def age(self):
        t = timezone.localdate()
        return t.year - self.dob.year - ((t.month, t.day) < (self.dob.month, self.dob.day))

    @property
    def initials(self):
        return ''.join(w[0] for w in self.name.split()[:2]).upper()

    def __str__(self):
        return f'{self.name} ({self.mrn})'


class Appointment(models.Model):
    BOOKED, DONE, CANCELLED, NOSHOW = 'booked', 'done', 'cancelled', 'noshow'
    STATUSES = [(BOOKED, 'Booked'), (DONE, 'Completed'), (CANCELLED, 'Cancelled'),
                (NOSHOW, 'No-show')]
    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name='appointments')
    doctor = models.ForeignKey(Doctor, on_delete=models.PROTECT, related_name='appointments')
    date = models.DateField()
    time = models.TimeField()
    reason = models.CharField(max_length=200, blank=True)
    status = models.CharField(max_length=10, choices=STATUSES, default=BOOKED)
    booked_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        ordering = ['date', 'time']
        constraints = [models.UniqueConstraint(
            fields=['doctor', 'date', 'time'], condition=models.Q(status='booked'),
            name='uniq_doctor_slot')]


def noshow_risk(visits, noshows, lead_days):
    """Predicted no-show probability: the patient's own attendance history, shrunk towards a
    clinic prior so new patients are not 0% or 100%, plus a bump for slots booked far ahead."""
    prior, weight = 0.15, 4  # shortcut: fixed prior; learn it from clinic history once data is large
    rate = (noshows + prior * weight) / (visits + weight)
    return round(min(rate + min(max(lead_days, 0), 30) / 300, 0.95), 2)


def with_risk(appts):
    """Attach .risk to each appointment using one query for all patients' history."""
    appts = list(appts)
    stats = {r['patient']: (r['n'], r['ns']) for r in Appointment.objects.filter(
        patient__in={a.patient_id for a in appts}, status__in=[Appointment.DONE, Appointment.NOSHOW],
    ).values('patient').annotate(n=models.Count('id'), ns=models.Count('id', filter=models.Q(status='noshow')))}
    for a in appts:
        a.risk = noshow_risk(*stats.get(a.patient_id, (0, 0)), (a.date - a.booked_at.date()).days)
    return appts


def free_slots(doctor, start, days=7):
    """Unbooked future slots for a doctor, earliest first."""
    taken = set(Appointment.objects.filter(doctor=doctor, status='booked', date__gte=start,
                                           date__lt=start + timedelta(days=days)).values_list('date', 'time'))
    now = timezone.localtime()
    for d in range(days):
        day = start + timedelta(days=d)
        t = datetime.combine(day, doctor.start_time)
        while t.time() < doctor.end_time:
            if (day, t.time()) not in taken and (day > now.date() or t.time() > now.time()):
                yield day, t.time()
            t += timedelta(minutes=doctor.slot_minutes)


class Waitlist(models.Model):
    patient = models.ForeignKey(Patient, on_delete=models.CASCADE)
    department = models.ForeignKey(Department, on_delete=models.CASCADE)
    note = models.CharField(max_length=200, blank=True)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created']


class Encounter(models.Model):
    """One clinical visit: vitals, diagnosis, notes. The core of the EHR."""
    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name='encounters')
    doctor = models.ForeignKey(Doctor, on_delete=models.PROTECT)
    date = models.DateTimeField(default=timezone.now)
    complaint = models.CharField(max_length=200)
    bp = models.CharField('Blood pressure', max_length=10, blank=True)
    pulse = models.PositiveSmallIntegerField(null=True, blank=True)
    temperature = models.DecimalField('Temp (°C)', max_digits=4, decimal_places=1, null=True, blank=True)
    weight = models.DecimalField('Weight (kg)', max_digits=5, decimal_places=1, null=True, blank=True)
    diagnosis = models.CharField(max_length=200, blank=True)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ['-date']


class PrescriptionItem(models.Model):
    encounter = models.ForeignKey(Encounter, on_delete=models.CASCADE, related_name='prescriptions')
    medicine = models.CharField(max_length=120)
    dosage = models.CharField(max_length=80)
    duration = models.CharField(max_length=60)
    dispensed = models.BooleanField(default=False)


class LabTest(models.Model):
    ORDERED, COLLECTED, DONE = 'ordered', 'collected', 'done'
    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name='labtests')
    ordered_by = models.ForeignKey(Doctor, on_delete=models.PROTECT)
    kind = models.CharField(max_length=10, default='lab', choices=[('lab', 'Laboratory'), ('radiology', 'Radiology')])
    test_name = models.CharField(max_length=100)
    ordered = models.DateTimeField(auto_now_add=True)
    status = models.CharField(max_length=10, default=ORDERED,
                              choices=[(ORDERED, 'Ordered'), (COLLECTED, 'Sample collected'), (DONE, 'Resulted')])
    sample_id = models.CharField(max_length=12, blank=True)
    collected_at = models.DateTimeField(null=True, blank=True)
    report = models.FileField(upload_to='reports/', blank=True, validators=[
        FileExtensionValidator(['pdf', 'png', 'jpg', 'jpeg'])])
    pacs_url = models.URLField('Imaging / PACS link', blank=True)
    result_value = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    unit = models.CharField(max_length=20, blank=True)
    ref_low = models.DecimalField('Reference low', max_digits=10, decimal_places=2, null=True, blank=True)
    ref_high = models.DecimalField('Reference high', max_digits=10, decimal_places=2, null=True, blank=True)
    remarks = models.TextField(blank=True)

    class Meta:
        ordering = ['-ordered']

    @property
    def flag(self):
        """Rule-based abnormal flag (not AI): 'low', 'high' or ''."""
        v = self.result_value
        if v is None:
            return ''
        if self.ref_low is not None and v < self.ref_low:
            return 'low'
        if self.ref_high is not None and v > self.ref_high:
            return 'high'
        return ''


class Invoice(models.Model):
    CLAIM = [('none', 'No claim'), ('submitted', 'Submitted'), ('approved', 'Approved'),
             ('rejected', 'Rejected'), ('settled', 'Settled')]
    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name='invoices')
    created = models.DateTimeField(auto_now_add=True)
    paid = models.BooleanField(default=False)
    insurer = models.CharField(max_length=80, blank=True)
    policy_no = models.CharField('Policy no.', max_length=40, blank=True)
    claim_status = models.CharField(max_length=10, choices=CLAIM, default='none')
    claim_amount = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)

    class Meta:
        ordering = ['-created']

    @property
    def total(self):
        return self.items.aggregate(t=Sum('amount'))['t'] or 0


class InvoiceItem(models.Model):
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name='items')
    description = models.CharField(max_length=150)
    amount = models.DecimalField(max_digits=10, decimal_places=2)


class Medicine(models.Model):
    name = models.CharField(max_length=120, unique=True)
    unit = models.CharField(max_length=20, default='tablet')
    price = models.DecimalField('Unit price', max_digits=8, decimal_places=2)
    reorder_level = models.PositiveIntegerField(default=50)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name

    @property
    def stock(self):
        """Usable stock: expired batches do not count."""
        return self.batches.filter(expiry__gte=timezone.localdate()).aggregate(
            t=Sum('quantity'))['t'] or 0

    def dispense(self, qty):
        """Take qty from unexpired batches, first-expiring first. Call inside a transaction."""
        batches = list(self.batches.select_for_update().filter(expiry__gte=timezone.localdate(), quantity__gt=0))
        if sum(b.quantity for b in batches) < qty:
            raise ValueError(f'Only {sum(b.quantity for b in batches)} {self.unit} of {self} in stock.')
        for b in batches:
            take = min(b.quantity, qty)
            b.quantity -= take
            b.save()
            qty -= take
            if not qty:
                break


class StockBatch(models.Model):
    medicine = models.ForeignKey(Medicine, on_delete=models.CASCADE, related_name='batches')
    batch_no = models.CharField(max_length=30)
    quantity = models.PositiveIntegerField()
    expiry = models.DateField()

    class Meta:
        ordering = ['expiry']


class AuditLog(models.Model):
    user = models.ForeignKey(User, null=True, on_delete=models.SET_NULL)
    action = models.CharField(max_length=200)
    time = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-time']
