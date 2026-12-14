from datetime import date, time, timedelta

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand
from django.utils import timezone

from hms.models import (Appointment, Department, Doctor, Encounter, Invoice, InvoiceItem, LabTest,
                        Medicine, Patient, PrescriptionItem, Profile, StockBatch, Waitlist)

PW = 'demo1234'


def user(username, first, last, role, **extra):
    u, _ = User.objects.get_or_create(username=username, defaults=dict(first_name=first, last_name=last, **extra))
    u.set_password(PW)
    u.save()
    Profile.objects.update_or_create(user=u, defaults={'role': role})
    return u


class Command(BaseCommand):
    help = 'Create demo data (all demo passwords: demo1234)'

    def handle(self, *a, **kw):
        user('admin', 'Asha', 'Rao', 'admin', is_staff=True, is_superuser=True)
        user('nurse', 'Meera', 'Nair', 'nurse')
        user('lab', 'Karan', 'Shah', 'lab')
        depts = {n: Department.objects.get_or_create(name=n)[0]
                 for n in ['General Medicine', 'Cardiology', 'Pediatrics', 'Orthopedics', 'Dermatology']}
        docs = []
        for un, f, l, d, sp in [('drsen', 'Ritu', 'Sen', 'General Medicine', 'Internal medicine'),
                                ('drpatel', 'Vikram', 'Patel', 'Cardiology', 'Interventional cardiology'),
                                ('drkhan', 'Zoya', 'Khan', 'Pediatrics', 'Neonatology')]:
            docs.append(Doctor.objects.get_or_create(user=user(un, f, l, 'doctor'),
                                                     defaults={'department': depts[d], 'specialty': sp})[0])
        people = [('Arjun Mehta', 1968, 'M', 'B+', 'Penicillin', 'Hypertension, Type 2 diabetes'),
                  ('Lakshmi Iyer', 1985, 'F', 'O+', '', 'Asthma'),
                  ('Rohan Das', 2016, 'M', 'A+', 'Peanuts', ''),
                  ('Fatima Sheikh', 1952, 'F', 'AB-', 'Sulfa drugs', 'Hypertension')]
        pats = []
        for i, (n, y, g, bg, al, ch) in enumerate(people):
            pats.append(Patient.objects.get_or_create(
                name=n, dob=date(y, 3, 14), phone=f'98765432{i:02d}',
                defaults=dict(gender=g, blood_group=bg, allergies=al, chronic_conditions=ch,
                              emergency_contact='Family member, 9000000000'))[0])
        if not Encounter.objects.exists():
            e = Encounter.objects.create(patient=pats[0], doctor=docs[0], complaint='Fatigue and thirst',
                                         bp='148/94', pulse=82, temperature=36.8, weight=82,
                                         diagnosis='Uncontrolled T2DM', notes='Advised diet review; recheck HbA1c.')
            PrescriptionItem.objects.create(encounter=e, medicine='Metformin 500mg', dosage='1-0-1', duration='30 days')
            LabTest.objects.create(patient=pats[0], ordered_by=docs[0], test_name='HbA1c', status='done',
                                   result_value=8.4, unit='%', ref_low=4, ref_high=5.6, remarks='Above target')
            LabTest.objects.create(patient=pats[1], ordered_by=docs[0], test_name='Serum creatinine')
            inv = Invoice.objects.create(patient=pats[0])
            InvoiceItem.objects.create(invoice=inv, description='Consultation', amount=500)
            InvoiceItem.objects.create(invoice=inv, description='HbA1c test', amount=450)
        today = timezone.localdate()
        for i, (p, d) in enumerate(zip(pats, docs * 2)):
            Appointment.objects.get_or_create(patient=p, doctor=d, date=today + timedelta(days=i % 2),
                                              time=time(9 + i, 0), defaults={'reason': 'Check-up'})
        if not Medicine.objects.exists():
            # one healthy, one low, one expiring, one split across batches
            for name, unit, price, reorder, batches in [
                    ('Metformin 500mg', 'tablet', 2.5, 100, [('MF-2401', 400, 200)]),
                    ('Paracetamol 650mg', 'tablet', 1.2, 200, [('PC-1107', 150, 300)]),
                    ('Amoxicillin 500mg', 'capsule', 6, 60, [('AX-0712', 80, 20)]),
                    ('Salbutamol inhaler', 'inhaler', 180, 10, [('SB-0310', 25, 400)]),
                    ('Atorvastatin 10mg', 'tablet', 4, 80, [('AT-0915', 60, 12), ('AT-1201', 200, 500)])]:
                m = Medicine.objects.create(name=name, unit=unit, price=price, reorder_level=reorder)
                for no, qty, days in batches:
                    StockBatch.objects.create(medicine=m, batch_no=no, quantity=qty, expiry=today + timedelta(days=days))
            # attendance history so no-show prediction and the activity chart have data
            for d in range(1, 14):
                p, doc = pats[d % 4], docs[d % 3]
                status = 'noshow' if p == pats[2] and d % 3 else 'done'
                Appointment.objects.create(patient=p, doctor=doc, date=today - timedelta(days=d),
                                           time=time(10 + d % 6, 0), status=status, reason='Follow-up',
                                           booked_at=timezone.now() - timedelta(days=d + 10))
            for d in range(2, 7):
                Appointment.objects.get_or_create(patient=pats[d % 4], doctor=docs[d % 3], date=today + timedelta(days=d),
                                                  time=time(11, 0), defaults={'reason': 'Review'})
            Appointment.objects.get_or_create(patient=pats[2], doctor=docs[2], date=today, time=time(15, 0),
                                              defaults={'reason': 'Vaccination', 'booked_at': timezone.now() - timedelta(days=25)})
            Waitlist.objects.create(patient=pats[3], department=depts['Cardiology'], note='Earlier echo review')
            Waitlist.objects.create(patient=pats[1], department=depts['General Medicine'], note='Asthma review')
            LabTest.objects.create(patient=pats[3], ordered_by=docs[1], kind='radiology', test_name='Chest X-ray')
            Invoice.objects.filter(patient=pats[0]).update(insurer='Star Health', policy_no='SH-448812',
                                                           claim_status='submitted', claim_amount=950)
        self.stdout.write(self.style.SUCCESS(f'Seeded. Users: admin, nurse, lab, drsen, drpatel, drkhan / {PW}'))
