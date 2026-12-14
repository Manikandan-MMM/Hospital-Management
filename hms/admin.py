from django.contrib import admin

from . import models

for m in (models.Profile, models.Department, models.Doctor, models.Patient, models.Appointment,
          models.Encounter, models.LabTest, models.Invoice, models.AuditLog,
          models.Medicine, models.StockBatch, models.Waitlist):
    admin.site.register(m)
