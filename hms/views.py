import calendar
import csv
import math
import secrets
from collections import Counter
from datetime import date, datetime, timedelta
from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncMonth
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_POST

from . import ai
from .forms import (AppointmentForm, ClaimForm, EncounterForm, InvoiceForm, InvoiceItemFormSet,
                    LabOrderForm, LabResultForm, MedicineForm, PatientForm, RxFormSet, StockBatchForm,
                    WaitlistForm)
from .models import (Appointment, AuditLog, Department, Doctor, Encounter, Invoice, InvoiceItem, LabTest,
                     Medicine, Patient, PrescriptionItem, Profile, StockBatch, Waitlist, free_slots,
                     with_risk)

ADMIN, DOCTOR, NURSE, LAB, PATIENT = (Profile.ADMIN, Profile.DOCTOR, Profile.NURSE, Profile.LAB,
                                      Profile.PATIENT)
STAFF = (ADMIN, DOCTOR, NURSE, LAB)


def role_of(user):
    p = getattr(user, 'profile', None)
    return p.role if p else (ADMIN if user.is_superuser else None)


def roles(*allowed):
    def deco(view):
        @wraps(view)
        @login_required
        def inner(request, *a, **kw):
            if role_of(request.user) not in allowed:
                raise PermissionDenied
            return view(request, *a, **kw)
        return inner
    return deco


def audit(request, action):
    AuditLog.objects.create(user=request.user, action=action)


def doctor_of(user):
    return getattr(user, 'doctor', None)


def stock_status():
    """Medicines with .qty, .low and .expiring set, plus batches expiring within 30 days."""
    today = timezone.localdate()
    expiring = list(StockBatch.objects.filter(quantity__gt=0, expiry__lte=today + timedelta(days=30))
                    .select_related('medicine'))
    soon = {b.medicine_id for b in expiring}
    meds = list(Medicine.objects.annotate(qty=Sum('batches__quantity', filter=Q(batches__expiry__gte=today))))
    for m in meds:
        m.qty = m.qty or 0
        m.low, m.expiring = m.qty <= m.reorder_level, m.id in soon
    return meds, expiring


def with_payment(appts):
    """Attach .paid: False if the patient has an unpaid invoice, True if all paid, None if no invoices."""
    paid = {}
    for pid, ok in Invoice.objects.filter(patient__in={a.patient_id for a in appts}).values_list('patient', 'paid'):
        paid[pid] = paid.get(pid, True) and ok
    for a in appts:
        a.paid = paid.get(a.patient_id)
    return appts


@login_required
def home(request):
    role = role_of(request.user)
    if role == PATIENT:
        return redirect('portal')
    today, now = timezone.localdate(), timezone.localtime()
    try:
        day = parse_date(request.GET.get('day', '')) or today
    except ValueError:  # well-formed but impossible date, e.g. 2026-02-30
        day = today
    mine = doctor_of(request.user) if role == DOCTOR else None
    appts = Appointment.objects.filter(date=day).select_related('patient', 'doctor__user')
    if mine:
        appts = appts.filter(doctor=mine)
    if request.GET.get('format') == 'csv':
        resp = HttpResponse(content_type='text/csv')
        resp['Content-Disposition'] = f'attachment; filename="appointments-{day}.csv"'
        w = csv.writer(resp)
        w.writerow(['Time', 'Patient ID', 'Patient', 'Doctor', 'Reason', 'Status'])
        for a in appts:
            w.writerow([f'{a.time:%H:%M}', a.patient.mrn, a.patient.name, a.doctor, a.reason, a.get_status_display()])
        audit(request, f'Exported appointments for {day}')
        return resp
    appts = with_risk(appts)
    if role in (ADMIN, NURSE):
        with_payment(appts)
    booked = [a for a in appts if a.status == Appointment.BOOKED]
    n_done = sum(a.status == 'done' for a in appts)

    # Visit chart: last 14 days, or last 12 months.
    visits = Appointment.objects.exclude(status='cancelled')
    chart = 'months' if request.GET.get('chart') == 'months' else 'days'
    if chart == 'months':
        months = [date(today.year + (today.month - 1 - i) // 12, (today.month - 1 - i) % 12 + 1, 1)
                  for i in range(11, -1, -1)]
        per = dict(visits.filter(date__gte=months[0]).annotate(m=TruncMonth('date'))
                   .values_list('m').annotate(n=Count('id')))
        series = [(m, per.get(m, 0), f'{m:%b}') for m in months]
    else:
        start = today - timedelta(days=13)
        per = dict(visits.filter(date__range=(start, today)).values_list('date').annotate(n=Count('id')))
        series = [(d, per.get(d, 0), f'{d:%d}') for d in (start + timedelta(days=i) for i in range(14))]
    peak = max([n for _, n, _ in series] + [4])
    hours = Counter(t.hour for t in visits.filter(date__range=(today - timedelta(days=29), today))
                    .values_list('time', flat=True))
    h = max(range(23), key=lambda h: hours[h] + hours[h + 1]) if hours else None

    # Slot gauge for the selected day: completed / still booked / free.
    cap = sum(max(math.ceil((datetime.combine(day, d.end_time) - datetime.combine(day, d.start_time))
                            / timedelta(minutes=d.slot_minutes)), 0)
              for d in ([mine] if mine else Doctor.objects.all()))
    n_free = max(cap - n_done - len(booked), 0)
    total, acc, gauge = max(cap, n_done + len(booked)) or 1, 0, []
    for cls, n in (('done', n_done), ('booked', len(booked)), ('free', n_free)):
        if n:  # 3.5/7 leave room for the round line caps between segments
            gauge.append({'c': cls, 'start': round(acc + 3.5, 1), 'len': round(max(n * 100 / total - 7, 0), 1)})
            acc += n * 100 / total

    weeks = calendar.Calendar().monthdatescalendar(day.year, day.month)
    busy = visits.filter(date__range=(weeks[0][0], weeks[-1][-1]))
    if mine:
        busy = busy.filter(doctor=mine)
    month1 = day.replace(day=1)
    load = list(Appointment.objects.filter(status='booked', date__range=(today, today + timedelta(days=6)))
                .values('doctor__department__name').annotate(n=Count('id')).order_by('-n'))
    for d in load:
        d['pct'] = round(d['n'] * 100 / load[0]['n'])
    booked7, waiting = sum(d['n'] for d in load), Waitlist.objects.count()
    labs = dict(LabTest.objects.exclude(status='done').values_list('status').annotate(n=Count('id')))
    ctx = {'appts': appts, 'today': today, 'now': now, 'day': day, 'n_patients': Patient.objects.count(),
           'new_patients': Patient.objects.filter(created__date__gte=today - timedelta(days=6)).count(),
           'n_done': n_done, 'n_booked': len(booked), 'n_free': n_free, 'cap': cap, 'gauge': gauge,
           'peak_hours': f'{h:02d}:00–{h + 2:02d}:00' if h is not None else None,
           'weeks': weeks, 'busy': set(busy.values_list('date', flat=True)), 'chart': chart,
           'prev_month': (month1 - timedelta(days=1)).replace(day=1),
           'next_month': (month1 + timedelta(days=31)).replace(day=1),
           'booked7': booked7, 'booked_pct': round(booked7 * 100 / (booked7 + waiting)) if booked7 + waiting else 0,
           'labs_ordered': labs.get('ordered', 0), 'labs_collected': labs.get('collected', 0),
           'pending_labs': sum(labs.values()),
           'radiology': LabTest.objects.filter(kind='radiology').exclude(status='done').count(),
           'expected_noshow': round(sum(a.risk for a in booked), 1),
           'at_risk': sorted((a for a in booked if a.risk >= .25), key=lambda a: -a.risk)[:4],
           'bars': [{'d': d, 'n': n, 'label': lbl, 'h': round(n * 100 / peak)} for d, n, lbl in series],
           'n_window': sum(n for _, n, _ in series), 'load': load,
           'waiting': waiting, 'ai_on': bool(settings.GROQ_API_KEY)}
    if role in (ADMIN, NURSE):
        meds, expiring = stock_status()
        healthy = sum(not (m.low or m.expiring) for m in meds)
        ctx.update(
            unpaid=Invoice.objects.filter(paid=False).count(),
            revenue=(Invoice.objects.filter(paid=True, created__date=today)
                     .aggregate(t=Sum('items__amount'))['t'] or 0),
            open_claims=Invoice.objects.filter(claim_status__in=['submitted', 'approved']).count(),
            meds=len(meds), healthy=healthy, healthy_pct=round(healthy * 100 / len(meds)) if meds else 0,
            n_low=sum(m.low for m in meds), n_expiring=len({b.medicine_id for b in expiring}),
            reorder=[m for m in meds if m.low][:3], expiring=expiring[:3])
    return render(request, 'hms/dashboard.html', ctx)


# ---- patients -------------------------------------------------------------

@roles(*STAFF)
def patient_list(request):
    q = request.GET.get('q', '').strip()
    qs = Patient.objects.all()
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(mrn__icontains=q) | Q(phone__icontains=q))
    return render(request, 'hms/patient_list.html', {'patients': qs[:100], 'q': q})


@roles(ADMIN, NURSE, DOCTOR)
def patient_form(request, pk=None):
    patient = get_object_or_404(Patient, pk=pk) if pk else None
    form = PatientForm(request.POST or None, instance=patient)
    if form.is_valid():
        p = form.save()
        audit(request, f'{"Edited" if pk else "Registered"} patient {p.mrn}')
        return redirect('patient_detail', p.pk)
    return render(request, 'hms/form.html', {'form': form, 'title': 'Edit patient' if pk else 'Register patient'})


@roles(*STAFF)
def patient_detail(request, pk):
    p = get_object_or_404(Patient, pk=pk)
    role = role_of(request.user)
    summary = error = None
    if request.method == 'POST' and role in (DOCTOR, ADMIN):
        try:
            summary = ai.summarize(p)
            audit(request, f'AI summary for {p.mrn}')
        except ai.AIUnavailable as e:
            error = str(e)
    audit(request, f'Viewed patient {p.mrn}')
    return render(request, 'hms/patient_detail.html', {
        'p': p, 'summary': summary, 'error': error, 'disclaimer': ai.DISCLAIMER,
        'encounters': p.encounters.select_related('doctor__user').prefetch_related('prescriptions'),
        'labs': p.labtests.all(), 'appts': p.appointments.select_related('doctor__user')[:8],
        'can_clinical': role in (DOCTOR, ADMIN, NURSE)})


@roles(ADMIN, NURSE)
@require_POST
def patient_login(request, pk):
    """Create a portal login for a patient; the temporary password is shown once."""
    p = get_object_or_404(Patient, pk=pk, user__isnull=True)
    pw = secrets.token_urlsafe(8)
    with transaction.atomic():
        u = User.objects.create_user(p.mrn.lower(), password=pw, first_name=p.name)
        Profile.objects.create(user=u, role=PATIENT)
        p.user = u
        p.save()
    audit(request, f'Created portal login for {p.mrn}')
    messages.success(request, f'Portal login created. Username: {u.username}  Temporary password: {pw}  (shown once)')
    return redirect('patient_detail', p.pk)


# ---- appointments ---------------------------------------------------------

@roles(*STAFF)
def appointment_list(request):
    qs = Appointment.objects.select_related('patient', 'doctor__user').filter(
        date__gte=timezone.localdate() - timedelta(days=1))
    if role_of(request.user) == DOCTOR and doctor_of(request.user):
        qs = qs.filter(doctor=doctor_of(request.user))
    appts = with_risk(qs[:200])
    if role_of(request.user) in (ADMIN, NURSE):
        with_payment(appts)
    return render(request, 'hms/appointment_list.html', {'appts': appts})


@roles(ADMIN, NURSE)
def appointment_create(request):
    form = AppointmentForm(request.POST or None, initial={'patient': request.GET.get('patient')})
    if form.is_valid():
        a = form.save()
        audit(request, f'Booked appointment for {a.patient.mrn}')
        return redirect('appointment_list')
    return render(request, 'hms/form.html', {'form': form, 'title': 'Book appointment'})


@roles(ADMIN, NURSE, DOCTOR)
@require_POST
def appointment_status(request, pk, status):
    a = get_object_or_404(Appointment, pk=pk)
    if status not in dict(Appointment.STATUSES):
        raise PermissionDenied
    a.status = status
    a.save()
    audit(request, f'Appointment {a.pk} for {a.patient.mrn} marked {status}')
    if status == Appointment.CANCELLED and timezone.make_aware(datetime.combine(a.date, a.time)) > timezone.now():
        w = backfill(a.doctor, a.date, a.time)
        if w:
            audit(request, f'Backfilled slot from waitlist with {w.patient.mrn}')
            messages.success(request, f'Freed slot given to {w.patient.name} from the waitlist.')
    return redirect('appointment_list')


def backfill(doctor, date, time):
    """Book the longest-waiting patient for this doctor's department into the slot."""
    w = Waitlist.objects.filter(department=doctor.department).select_related('patient').first()
    if w:
        Appointment.objects.create(patient=w.patient, doctor=doctor, date=date, time=time,
                                   reason=w.note or 'From waitlist')
        w.delete()
    return w


@roles(ADMIN, NURSE)
def scheduling(request):
    """Next 7 days per doctor: capacity vs expected attendance, plus the waitlist."""
    form = WaitlistForm(request.POST or None)
    if form.is_valid():
        w = form.save()
        audit(request, f'Waitlisted {w.patient.mrn} for {w.department}')
        return redirect('scheduling')
    today = timezone.localdate()
    upcoming = with_risk(Appointment.objects.filter(status='booked', date__gte=today,
                                                    date__lt=today + timedelta(days=7)))
    waiting = Counter(Waitlist.objects.values_list('department_id', flat=True))
    rows = []
    for d in Doctor.objects.select_related('user', 'department'):
        mine = [a for a in upcoming if a.doctor_id == d.id]
        free = sum(1 for _ in free_slots(d, today))
        cap = len(mine) + free
        expected = sum(1 - a.risk for a in mine)
        wl = waiting[d.department_id]
        if cap and len(mine) >= .9 * cap:
            advice, tone = 'Overloaded: extend hours or move routine cases', 'bad'
        elif wl and free:
            advice, tone = f'Fill {min(wl, free)} free slot(s) from waitlist', 'warn'
        elif cap and expected / cap < .3:
            advice, tone = 'Light week: can cover another clinic', ''
        else:
            advice, tone = 'Balanced', 'ok'
        rows.append({'doc': d, 'cap': cap, 'booked': len(mine), 'expected': round(expected, 1),
                     'noshow': round(len(mine) - expected, 1), 'util': round(expected * 100 / cap) if cap else 0,
                     'waiting': wl, 'free': free, 'advice': advice, 'tone': tone})
    return render(request, 'hms/scheduling.html', {
        'rows': rows, 'form': form, 'waitlist': Waitlist.objects.select_related('patient', 'department')})


@roles(ADMIN, NURSE)
@require_POST
def waitlist_fill(request, doctor_pk):
    doc = get_object_or_404(Doctor, pk=doctor_pk)
    n = 0
    with transaction.atomic():
        for slot in free_slots(doc, timezone.localdate()):
            if not backfill(doc, *slot):
                break
            n += 1
    audit(request, f'Filled {n} slot(s) for {doc} from waitlist')
    messages.success(request, f'Booked {n} waitlisted patient(s) with {doc}.')
    return redirect('scheduling')


@roles(ADMIN, NURSE)
@require_POST
def waitlist_remove(request, pk):
    get_object_or_404(Waitlist, pk=pk).delete()
    return redirect('scheduling')


# ---- clinical -------------------------------------------------------------

@roles(DOCTOR)
def encounter_create(request, patient_pk):
    p = get_object_or_404(Patient, pk=patient_pk)
    form = EncounterForm(request.POST or None)
    rx = RxFormSet(request.POST or None, instance=Encounter())
    if request.method == 'POST' and form.is_valid() and rx.is_valid():
        with transaction.atomic():
            e = form.save(commit=False)
            e.patient, e.doctor = p, request.user.doctor
            e.save()
            rx.instance = e
            for item in rx.save(commit=False):
                if item.medicine:
                    item.encounter = e
                    item.save()
        audit(request, f'Recorded visit for {p.mrn}')
        return redirect('patient_detail', p.pk)
    return render(request, 'hms/form.html', {'form': form, 'formset': rx, 'title': f'New visit · {p.name}'})


@roles(DOCTOR)
def lab_order(request, patient_pk):
    p = get_object_or_404(Patient, pk=patient_pk)
    form = LabOrderForm(request.POST or None)
    if form.is_valid():
        t = form.save(commit=False)
        t.patient, t.ordered_by = p, request.user.doctor
        t.save()
        audit(request, f'Ordered {t.test_name} for {p.mrn}')
        return redirect('patient_detail', p.pk)
    return render(request, 'hms/form.html', {'form': form, 'title': f'Order lab test · {p.name}'})


@roles(LAB, ADMIN, DOCTOR)
def lab_queue(request):
    return render(request, 'hms/lab_queue.html', {
        'pending': LabTest.objects.exclude(status='done').select_related('patient', 'ordered_by__user'),
        'recent': LabTest.objects.filter(status='done').select_related('patient')[:15]})


@roles(LAB)
def lab_result(request, pk):
    t = get_object_or_404(LabTest, pk=pk)
    form = LabResultForm(request.POST or None, request.FILES or None, instance=t)
    if form.is_valid():
        t = form.save(commit=False)
        t.status = 'done'
        t.save()
        audit(request, f'Resulted {t.test_name} for {t.patient.mrn}')
        return redirect('lab_queue')
    return render(request, 'hms/form.html', {'form': form, 'title': f'Result · {t.test_name} · {t.patient.name}'})


@roles(LAB)
@require_POST
def lab_collect(request, pk):
    t = get_object_or_404(LabTest, pk=pk, status=LabTest.ORDERED, kind='lab')
    t.status, t.collected_at, t.sample_id = LabTest.COLLECTED, timezone.now(), f'S{t.pk:06d}'
    t.save()
    audit(request, f'Collected sample {t.sample_id} ({t.test_name}) for {t.patient.mrn}')
    return redirect('lab_queue')


@login_required
def lab_report(request, pk):
    """Uploaded reports are served only through here, never as public media."""
    t = get_object_or_404(LabTest.objects.select_related('patient'), pk=pk)
    own = t.patient.user_id == request.user.id and t.status == LabTest.DONE
    if not t.report or not (role_of(request.user) in STAFF or own):
        raise Http404
    audit(request, f'Opened report for {t.test_name} ({t.patient.mrn})')
    return FileResponse(t.report.open('rb'))


# ---- pharmacy -------------------------------------------------------------

@roles(ADMIN, NURSE)
def pharmacy(request):
    meds, expiring = stock_status()
    queue = list(PrescriptionItem.objects.filter(dispensed=False)
                 .select_related('encounter__patient').order_by('encounter__date')[:50])
    for rx in queue:
        name = rx.medicine.lower()
        rx.match = next((m for m in meds if m.name.lower() in name or name in m.name.lower()), None)
    return render(request, 'hms/pharmacy.html', {'meds': meds, 'expiring': expiring, 'queue': queue,
                                                 'today': timezone.localdate()})


@roles(ADMIN, NURSE)
def stock_form(request, kind):
    Form = {'medicine': MedicineForm, 'batch': StockBatchForm}.get(kind)
    if not Form:
        raise Http404
    form = Form(request.POST or None, initial={'medicine': request.GET.get('medicine')})
    if form.is_valid():
        obj = form.save()
        audit(request, f'Added {kind} {getattr(obj, "batch_no", obj)}')
        return redirect('pharmacy')
    return render(request, 'hms/form.html', {'form': form, 'title': 'Add medicine' if kind == 'medicine' else 'Receive stock'})


@roles(ADMIN, NURSE)
@require_POST
def dispense(request, pk):
    """Deduct stock first-expiring-first and bill it to the patient's open invoice, atomically."""
    rx = get_object_or_404(PrescriptionItem.objects.select_related('encounter__patient'), pk=pk, dispensed=False)
    med = get_object_or_404(Medicine, pk=request.POST.get('medicine') or 0)
    qty = request.POST.get('qty', '')
    if not qty.isdigit() or int(qty) == 0:
        messages.error(request, 'Enter a whole quantity above zero.')
        return redirect('pharmacy')
    qty, p = int(qty), rx.encounter.patient
    try:
        with transaction.atomic():
            med.dispense(qty)
            inv = p.invoices.filter(paid=False).first() or Invoice.objects.create(patient=p)
            InvoiceItem.objects.create(invoice=inv, description=f'{med} × {qty} {med.unit}', amount=med.price * qty)
            rx.dispensed = True
            rx.save()
    except ValueError as e:
        messages.error(request, str(e))
        return redirect('pharmacy')
    audit(request, f'Dispensed {qty} {med} to {p.mrn}')
    messages.success(request, f'Dispensed {qty} {med.unit} of {med} to {p.name}; billed on invoice {inv.pk}.')
    return redirect('pharmacy')


# ---- billing --------------------------------------------------------------

@roles(ADMIN, NURSE)
def invoice_list(request):
    return render(request, 'hms/invoice_list.html',
                  {'invoices': Invoice.objects.select_related('patient').prefetch_related('items')[:100]})


@roles(ADMIN, NURSE)
def invoice_create(request):
    form = InvoiceForm(request.POST or None, initial={'patient': request.GET.get('patient')})
    fs = InvoiceItemFormSet(request.POST or None, instance=Invoice())
    if request.method == 'POST' and form.is_valid() and fs.is_valid():
        with transaction.atomic():
            inv = form.save()
            fs.instance = inv
            for item in fs.save(commit=False):
                item.invoice = inv
                item.save()
        return redirect('invoice_detail', inv.pk)
    return render(request, 'hms/form.html', {'form': form, 'formset': fs, 'title': 'New invoice'})


@roles(ADMIN, NURSE)
def invoice_detail(request, pk):
    inv = get_object_or_404(Invoice.objects.select_related('patient'), pk=pk)
    claim = ClaimForm(request.POST if 'claim' in request.POST else None, instance=inv)
    if claim.is_valid():
        claim.save()
        audit(request, f'Updated claim on invoice {inv.pk}: {inv.get_claim_status_display()}')
        return redirect('invoice_detail', pk)
    if request.method == 'POST' and 'claim' not in request.POST:
        inv.paid = True
        inv.save()
        audit(request, f'Marked invoice {inv.pk} paid')
        return redirect('invoice_detail', pk)
    return render(request, 'hms/invoice_detail.html', {'inv': inv, 'claim': claim})


# ---- AI triage, audit, portal ----------------------------------------------

@roles(ADMIN, NURSE, DOCTOR)
def triage(request):
    result = error = None
    if request.method == 'POST':
        try:
            result = ai.triage(request.POST.get('symptoms', '')[:1000], request.POST.get('age', '?'),
                               list(Department.objects.values_list('name', flat=True)))
        except ai.AIUnavailable as e:
            error = str(e)
    return render(request, 'hms/triage.html', {'result': result, 'error': error,
                                               'disclaimer': ai.DISCLAIMER})


@roles(ADMIN)
def audit_log(request):
    return render(request, 'hms/audit.html', {'logs': AuditLog.objects.select_related('user')[:200]})


@roles(PATIENT)
def portal(request):
    """Patients see only their own limited data: no clinician notes or diagnoses text."""
    p = get_object_or_404(Patient, user=request.user)
    return render(request, 'hms/portal.html', {
        'p': p, 'appts': p.appointments.select_related('doctor__user'),
        'rx': [i for e in p.encounters.prefetch_related('prescriptions') for i in e.prescriptions.all()],
        'labs': p.labtests.filter(status='done'), 'invoices': p.invoices.prefetch_related('items')})
