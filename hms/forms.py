from datetime import datetime, timedelta

from django import forms
from django.forms import inlineformset_factory

from .models import (Appointment, Encounter, Invoice, InvoiceItem, LabTest, Medicine, Patient,
                     PrescriptionItem, StockBatch, Waitlist)


class Styled:
    """Give every widget the same CSS class; date/time inputs get native pickers."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        for f in self.fields.values():
            f.widget.attrs.setdefault('class', 'input')


class PatientForm(Styled, forms.ModelForm):
    class Meta:
        model = Patient
        exclude = ['user']
        widgets = {'dob': forms.DateInput(attrs={'type': 'date'}),
                   'allergies': forms.Textarea(attrs={'rows': 2}),
                   'chronic_conditions': forms.Textarea(attrs={'rows': 2})}


class AppointmentForm(Styled, forms.ModelForm):
    class Meta:
        model = Appointment
        fields = ['patient', 'doctor', 'date', 'time', 'reason']
        widgets = {'date': forms.DateInput(attrs={'type': 'date'}),
                   'time': forms.TimeInput(attrs={'type': 'time'})}

    def clean(self):
        d = super().clean()
        doc, date, time = d.get('doctor'), d.get('date'), d.get('time')
        if not (doc and date and time):
            return d
        if not doc.start_time <= time < doc.end_time:
            raise forms.ValidationError(
                f'{doc} works {doc.start_time:%H:%M}-{doc.end_time:%H:%M}.')
        offset = datetime.combine(date, time) - datetime.combine(date, doc.start_time)
        if offset % timedelta(minutes=doc.slot_minutes):
            raise forms.ValidationError(f'Slots start every {doc.slot_minutes} minutes from '
                                        f'{doc.start_time:%H:%M}.')
        if Appointment.objects.filter(doctor=doc, date=date, time=time, status='booked').exists():
            raise forms.ValidationError('That slot is already booked.')
        return d


class EncounterForm(Styled, forms.ModelForm):
    class Meta:
        model = Encounter
        exclude = ['patient', 'doctor', 'date']
        widgets = {'notes': forms.Textarea(attrs={'rows': 4})}


RxFormSet = inlineformset_factory(Encounter, PrescriptionItem, fields=['medicine', 'dosage', 'duration'],
                                  extra=3, can_delete=False)


class LabOrderForm(Styled, forms.ModelForm):
    class Meta:
        model = LabTest
        fields = ['kind', 'test_name']


class LabResultForm(Styled, forms.ModelForm):
    class Meta:
        model = LabTest
        fields = ['result_value', 'unit', 'ref_low', 'ref_high', 'remarks', 'report', 'pacs_url']
        widgets = {'remarks': forms.Textarea(attrs={'rows': 2})}

    def clean(self):
        d = super().clean()
        if self.instance.kind == 'lab' and d.get('result_value') is None:
            self.add_error('result_value', 'Enter the result value.')
        if self.instance.kind == 'radiology' and not (d.get('report') or d.get('pacs_url') or d.get('remarks')):
            raise forms.ValidationError('Add a report file, a PACS link or the findings in remarks.')
        return d


class InvoiceForm(Styled, forms.ModelForm):
    class Meta:
        model = Invoice
        fields = ['patient', 'insurer', 'policy_no']


class ClaimForm(Styled, forms.ModelForm):
    class Meta:
        model = Invoice
        fields = ['insurer', 'policy_no', 'claim_status', 'claim_amount']


InvoiceItemFormSet = inlineformset_factory(Invoice, InvoiceItem, fields=['description', 'amount'],
                                           extra=3, can_delete=False)


class MedicineForm(Styled, forms.ModelForm):
    class Meta:
        model = Medicine
        fields = '__all__'


class StockBatchForm(Styled, forms.ModelForm):
    class Meta:
        model = StockBatch
        fields = '__all__'
        widgets = {'expiry': forms.DateInput(attrs={'type': 'date'})}


class WaitlistForm(Styled, forms.ModelForm):
    class Meta:
        model = Waitlist
        fields = ['patient', 'department', 'note']
