# Caduceus: AI-Powered Smart Hospital Management System & EHR

A Django web app that keeps patients, appointments, electronic health records, lab results and billing in one place, with optional AI decision support via Groq (free tier). Academic project; the original project document is in [`docs/`](docs/AI_Powered_Smart_Hospital_Management_System_EHR-1.docx).

## Features

| Module | What it does |
|---|---|
| **Roles & access** | Admin, Doctor, Front desk/Nurse, Lab technician, Patient. Every page is role-restricted server-side. |
| **Patients** | Registration, auto-generated patient ID, duplicate guard, allergy banner, search by name/ID/phone. |
| **Appointments** | Booking against each doctor's working hours and slot length; double-booking is blocked (form check + DB constraint). |
| **EHR** | Per-visit vitals, complaint, diagnosis, notes and prescriptions, shown as a clinical timeline. |
| **Laboratory & radiology** | Doctors order lab or imaging tests; lab techs collect samples (sample ID + time), enter results, upload PDF/image reports and add PACS/imaging links. Out-of-range values are flagged (rule-based). Reports are served only to staff and the owning patient. |
| **Billing & insurance** | Itemised invoices, mark paid, printable; insurer, policy number and claim status/amount tracked per invoice. |
| **Pharmacy & inventory** | Medicines with batch-level stock, low-stock and 30-day expiry alerts; dispensing from the prescription queue deducts first-expiring stock and adds the charge to the patient's open invoice. |
| **Smart scheduling** | Per-appointment no-show prediction from attendance history and booking lead time; waitlist per department; cancelled future slots auto-backfilled from the waitlist; 7-day doctor load vs expected attendance with suggestions. |
| **Operations dashboard** | Schedule calendar with a day picker and that day's patient list, peak activity hours, patient and no-show KPIs, 14-day / 12-month visit chart, slot-usage gauge, appointments with payment status, lab, department load, pharmacy stock, billing, CSV export. |
| **Patient portal** | Patients log in to see their own appointments, prescriptions, resulted labs and bills, with **no clinician notes or diagnoses**. Staff create the login from the patient page. |
| **Audit log** | Records who viewed or changed which patient (admin only). |
| **AI summary** | Doctor/admin button on a patient: short bullet summary of the record. |
| **AI triage assistant** | Suggests department + urgency from described symptoms, safe interim steps while waiting, and red-flag signs that mean go to emergency now. |

AI output is always labelled as a suggestion for clinician review, never a diagnosis. Patient name, phone and ID are **not** sent to the API, only age, sex and clinical text.

## Stack
Django 6 · SQLite · plain HTML/CSS (no framework) · Groq API (free, no card; Python standard library, no SDK).

## Run it

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python manage.py migrate
python manage.py seed            # demo data
export GROQ_API_KEY=gsk_your-key  # optional; free at https://console.groq.com/keys
python manage.py runserver
```

### Windows

Needs Python 3.12+ (Django 6 requirement). In PowerShell:

```powershell
git clone https://github.com/Manikandan-MMM/Hospital-Management.git
cd Hospital-Management
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python manage.py migrate
python manage.py seed
$env:GROQ_API_KEY = "gsk_your-key"   # optional; lasts for this window only
python manage.py runserver
```

If PowerShell blocks activation, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once.

In Command Prompt (cmd):

```bat
git clone https://github.com/Manikandan-MMM/Hospital-Management.git
cd Hospital-Management
python -m venv .venv
.venv\Scripts\activate.bat
pip install -r requirements.txt
python manage.py migrate
python manage.py seed
set GROQ_API_KEY=gsk_your-key
python manage.py runserver
```

`set` lasts for that window only (no quotes or spaces around `=`). To keep the key for every new window, run `setx GROQ_API_KEY gsk_your-key` once and open a new window.

Next time, from the project folder, just activate the venv, set the key, and run `python manage.py runserver`.

Open http://localhost:8000. Demo logins (password `demo1234`):

| User | Role |
|---|---|
| `admin` | Administrator |
| `nurse` | Front desk |
| `drsen`, `drpatel`, `drkhan` | Doctors |
| `lab` | Lab technician |

Create a patient login from any patient page (**Create login**); the temporary password is shown once.

Without `GROQ_API_KEY` everything works except the two AI features, which show a clear message. Get a free key (no card) at https://console.groq.com/keys. Optional: `GROQ_MODEL` (default `openai/gpt-oss-120b`; see https://console.groq.com/docs/models).

## Tests
```bash
python manage.py test
```
Covers slot conflicts, role enforcement, patient-portal privacy, lab flags, patient login creation, and AI fallback.

## Layout
```
config/            Django project settings and root URLs
hms/models.py      all data models
hms/views.py       views + role decorator
hms/ai.py          Groq calls (de-identified prompts)
hms/templates/     UI templates      hms/static/hms/app.css   stylesheet
hms/management/commands/seed.py   demo data
docs/              original project document
```

## Known limits (prototype)
- Single hospital; SQLite; `DEBUG=True` and a development `SECRET_KEY` in `settings.py`. Change both before any real deployment.
- No encryption at rest, consent management or backups; not suitable for real patient data.
- Prescriptions are not checked against allergies; the AI is not given that job.
- Fonts load from Google Fonts (falls back to system fonts offline).
