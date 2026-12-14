import io
import shutil
import tempfile
import json
from datetime import date, time, timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import ai
from .forms import AppointmentForm
from .models import (Appointment, Department, Doctor, Encounter, Invoice, LabTest, Medicine, Patient,
                     PrescriptionItem, Profile, StockBatch, Waitlist, noshow_risk)


def mk(username, role):
    u = User.objects.create_user(username, password='x')
    Profile.objects.create(user=u, role=role)
    return u


class HMSTests(TestCase):
    def setUp(self):
        self.doc = Doctor.objects.create(user=mk('doc', 'doctor'),
                                         department=Department.objects.create(name='GM'))
        self.nurse, self.lab = mk('nurse', 'nurse'), mk('lab', 'lab')
        self.p1 = Patient.objects.create(name='A', dob=date(1990, 1, 1), gender='F', phone='1')
        self.p2 = Patient.objects.create(name='B', dob=date(1991, 1, 1), gender='M', phone='2')
        self.pu = mk('pat', 'patient')
        self.p1.user = self.pu
        self.p1.save()
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)

    def test_mrn_unique_sequence(self):
        self.assertNotEqual(self.p1.mrn, self.p2.mrn)

    def test_slot_conflict_and_hours(self):
        d = timezone.localdate() + timedelta(days=1)
        Appointment.objects.create(patient=self.p1, doctor=self.doc, date=d, time=time(9, 0))
        def valid(t):
            return AppointmentForm(dict(patient=self.p2.pk, doctor=self.doc.pk, date=d, time=t)).is_valid()
        self.assertFalse(valid('09:00'))  # taken
        self.assertFalse(valid('08:00'))  # outside hours
        self.assertFalse(valid('09:10'))  # off-grid
        self.assertTrue(valid('09:30'))

    def test_patient_cannot_use_staff_pages(self):
        self.client.force_login(self.pu)
        self.assertEqual(self.client.get(reverse('patient_list')).status_code, 403)
        self.assertEqual(self.client.get(reverse('patient_detail', args=[self.p2.pk])).status_code, 403)

    def test_portal_hides_notes_and_unresulted_labs(self):
        Encounter.objects.create(patient=self.p1, doctor=self.doc, complaint='c', notes='SECRET-NOTE')
        LabTest.objects.create(patient=self.p1, ordered_by=self.doc, test_name='PENDING-TEST')
        self.client.force_login(self.pu)
        r = self.client.get(reverse('portal'))
        self.assertNotContains(r, 'SECRET-NOTE')
        self.assertNotContains(r, 'PENDING-TEST')

    def test_roles_enforced(self):
        self.client.force_login(self.nurse)
        self.assertEqual(self.client.get(reverse('audit')).status_code, 403)
        self.assertEqual(self.client.get(reverse('encounter_new', args=[self.p1.pk])).status_code, 403)
        self.client.force_login(self.lab)
        self.assertEqual(self.client.get(reverse('invoice_list')).status_code, 403)

    def test_lab_flag(self):
        t = LabTest(result_value=9, ref_low=4, ref_high=5.6)
        self.assertEqual(t.flag, 'high')

    @override_settings(GROQ_API_KEY='')
    def test_ai_without_key_degrades(self):
        self.client.force_login(self.doc.user)
        r = self.client.post(reverse('patient_detail', args=[self.p1.pk]))
        self.assertContains(r, 'GROQ_API_KEY is not set')

    @override_settings(GROQ_API_KEY='k')
    def test_ai_reads_groq_reply(self):
        reply = {'choices': [{'message': {'content': '{"urgency": "soon"}'}}]}
        with mock.patch('urllib.request.urlopen', return_value=io.BytesIO(json.dumps(reply).encode())) as m:
            self.assertEqual(ai.triage('cough', 30, ['GM']), {'urgency': 'soon', 'mitigation': [], 'red_flags': []})
        sent = json.loads(m.call_args[0][0].data)
        self.assertEqual(sent['response_format']['type'], 'json_object')

    def test_patient_login_creation(self):
        self.client.force_login(self.nurse)
        self.client.post(reverse('patient_login', args=[self.p2.pk]))
        self.p2.refresh_from_db()
        self.assertEqual(self.p2.user.profile.role, 'patient')

    @override_settings(GROQ_API_KEY='k')
    def test_triage_mitigation_always_a_list(self):
        reply = {'choices': [{'message': {'content': json.dumps(
            {'urgency': 'soon', 'mitigation': 'Sit upright', 'red_flags': ['Fainting']})}}]}
        with mock.patch('urllib.request.urlopen', return_value=io.BytesIO(json.dumps(reply).encode())):
            r = ai.triage('cough', 30, ['GM'])
        self.assertEqual((r['mitigation'], r['red_flags']), (['Sit upright'], ['Fainting']))

    def test_noshow_risk(self):
        self.assertAlmostEqual(noshow_risk(0, 0, 0), 0.15)          # new patient = clinic prior
        self.assertGreater(noshow_risk(4, 3, 0), noshow_risk(4, 0, 0))  # history matters
        self.assertGreater(noshow_risk(0, 0, 30), noshow_risk(0, 0, 0))  # far-ahead bookings riskier
        self.assertLessEqual(noshow_risk(50, 50, 30), 0.95)

    def test_cancel_backfills_from_waitlist(self):
        d = timezone.localdate() + timedelta(days=1)
        a = Appointment.objects.create(patient=self.p1, doctor=self.doc, date=d, time=time(9, 0))
        Waitlist.objects.create(patient=self.p2, department=self.doc.department)
        self.client.force_login(self.nurse)
        self.client.post(reverse('appointment_status', args=[a.pk, 'cancelled']))
        self.assertTrue(Appointment.objects.filter(patient=self.p2, date=d, time=time(9, 0), status='booked').exists())
        self.assertFalse(Waitlist.objects.exists())

    def test_dispense_fefo_and_bills(self):
        today = timezone.localdate()
        m = Medicine.objects.create(name='Para', price=2, reorder_level=1)
        StockBatch.objects.create(medicine=m, batch_no='old', quantity=5, expiry=today - timedelta(days=1))
        soon = StockBatch.objects.create(medicine=m, batch_no='soon', quantity=3, expiry=today + timedelta(days=5))
        late = StockBatch.objects.create(medicine=m, batch_no='late', quantity=10, expiry=today + timedelta(days=90))
        e = Encounter.objects.create(patient=self.p1, doctor=self.doc, complaint='c')
        rx = PrescriptionItem.objects.create(encounter=e, medicine='Para', dosage='1', duration='5d')
        self.client.force_login(self.nurse)
        self.client.post(reverse('dispense', args=[rx.pk]), {'medicine': m.pk, 'qty': 20})  # more than usable 13
        rx.refresh_from_db()
        self.assertFalse(rx.dispensed)
        self.client.post(reverse('dispense', args=[rx.pk]), {'medicine': m.pk, 'qty': 5})
        soon.refresh_from_db(), late.refresh_from_db(), rx.refresh_from_db()
        self.assertEqual((soon.quantity, late.quantity, rx.dispensed), (0, 8, True))
        self.assertEqual(Invoice.objects.get(patient=self.p1).total, 10)

    def test_report_only_for_staff_or_owner(self):
        from django.core.files.base import ContentFile
        t = LabTest.objects.create(patient=self.p2, ordered_by=self.doc, test_name='X', status='done')
        with self.settings(MEDIA_ROOT=self.tmp):
            t.report.save('r.pdf', ContentFile(b'%PDF'))
            self.client.force_login(self.pu)  # owns p1, not p2
            self.assertEqual(self.client.get(reverse('lab_report', args=[t.pk])).status_code, 404)
            self.client.force_login(self.lab)
            self.assertEqual(self.client.get(reverse('lab_report', args=[t.pk])).status_code, 200)

    def test_dashboard_renders(self):
        self.client.force_login(self.nurse)
        self.assertContains(self.client.get(reverse('home')), 'Visit activity')
        self.assertEqual(self.client.get(reverse('home') + '?format=csv')['Content-Type'], 'text/csv')
        self.assertEqual(self.client.get(reverse('pharmacy')).status_code, 200)
        self.assertEqual(self.client.get(reverse('scheduling')).status_code, 200)

    def test_dashboard_day_picker_and_payment(self):
        d = timezone.localdate() + timedelta(days=3)
        Appointment.objects.create(patient=self.p1, doctor=self.doc, date=d, time=time(9, 0), reason='Cough')
        Invoice.objects.create(patient=self.p1)  # unpaid
        self.client.force_login(self.nurse)
        r = self.client.get(reverse('home') + f'?day={d:%Y-%m-%d}&chart=months')
        self.assertContains(r, 'Cough')
        self.assertContains(r, 'Pending')
        self.assertEqual(r.context['cap'], 16)  # 09:00-17:00 in 30-min slots
        self.assertNotContains(self.client.get(reverse('home') + '?day=2026-02-30'), 'Cough')  # bad date -> today
