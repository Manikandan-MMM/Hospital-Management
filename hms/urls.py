from django.contrib.auth import views as auth
from django.urls import path

from . import views as v

urlpatterns = [
    path('', v.home, name='home'),
    path('login/', auth.LoginView.as_view(template_name='hms/login.html'), name='login'),
    path('logout/', auth.LogoutView.as_view(), name='logout'),
    path('patients/', v.patient_list, name='patient_list'),
    path('patients/new/', v.patient_form, name='patient_new'),
    path('patients/<int:pk>/', v.patient_detail, name='patient_detail'),
    path('patients/<int:pk>/edit/', v.patient_form, name='patient_edit'),
    path('patients/<int:pk>/login/', v.patient_login, name='patient_login'),
    path('patients/<int:patient_pk>/visit/', v.encounter_create, name='encounter_new'),
    path('patients/<int:patient_pk>/lab/', v.lab_order, name='lab_order'),
    path('appointments/', v.appointment_list, name='appointment_list'),
    path('appointments/new/', v.appointment_create, name='appointment_new'),
    path('appointments/<int:pk>/<str:status>/', v.appointment_status, name='appointment_status'),
    path('lab/', v.lab_queue, name='lab_queue'),
    path('lab/<int:pk>/result/', v.lab_result, name='lab_result'),
    path('lab/<int:pk>/collect/', v.lab_collect, name='lab_collect'),
    path('lab/<int:pk>/report/', v.lab_report, name='lab_report'),
    path('scheduling/', v.scheduling, name='scheduling'),
    path('scheduling/fill/<int:doctor_pk>/', v.waitlist_fill, name='waitlist_fill'),
    path('scheduling/waitlist/<int:pk>/remove/', v.waitlist_remove, name='waitlist_remove'),
    path('pharmacy/', v.pharmacy, name='pharmacy'),
    path('pharmacy/<str:kind>/new/', v.stock_form, name='stock_new'),
    path('pharmacy/dispense/<int:pk>/', v.dispense, name='dispense'),
    path('billing/', v.invoice_list, name='invoice_list'),
    path('billing/new/', v.invoice_create, name='invoice_new'),
    path('billing/<int:pk>/', v.invoice_detail, name='invoice_detail'),
    path('triage/', v.triage, name='triage'),
    path('audit/', v.audit_log, name='audit'),
    path('me/', v.portal, name='portal'),
]
