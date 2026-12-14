"""Groq helpers (free tier, OpenAI-compatible API). Output is decision support only, never a diagnosis.

Patient identity (name, phone, ID) is never sent: only age, sex and clinical text.
"""
import json
import urllib.error
import urllib.request

from django.conf import settings

GROQ_URL = 'https://api.groq.com/openai/v1/chat/completions'

DISCLAIMER = 'AI-generated suggestion. Must be reviewed by a qualified clinician.'


class AIUnavailable(Exception):
    pass


def _generate(prompt, as_json=False):
    if not settings.GROQ_API_KEY:
        raise AIUnavailable('GROQ_API_KEY is not set. Add it to the environment to enable AI features.')
    body = {'model': settings.GROQ_MODEL, 'messages': [{'role': 'user', 'content': prompt}]}
    if as_json:
        body['response_format'] = {'type': 'json_object'}
    req = urllib.request.Request(GROQ_URL, data=json.dumps(body).encode(), headers={
        'Authorization': f'Bearer {settings.GROQ_API_KEY}', 'Content-Type': 'application/json',
        'User-Agent': 'hms/1.0'})  # default urllib agent can be blocked by the API's CDN
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r)['choices'][0]['message']['content']
    except urllib.error.HTTPError as e:  # bad key, unknown model, rate limit: Groq explains in the body
        raise AIUnavailable(f'AI service error {e.code}: {e.read().decode(errors="replace")[:300]}') from e
    except Exception as e:  # network, unexpected reply
        raise AIUnavailable(f'AI service error: {e}') from e


def patient_context(p):
    """De-identified clinical text for a patient."""
    lines = [f'Age {p.age}, sex {p.get_gender_display()}, blood group {p.blood_group or "unknown"}',
             f'Allergies: {p.allergies or "none recorded"}',
             f'Chronic conditions: {p.chronic_conditions or "none recorded"}']
    for e in p.encounters.all()[:10]:
        rx = '; '.join(f'{i.medicine} {i.dosage} x {i.duration}' for i in e.prescriptions.all())
        lines.append(f'Visit {e.date:%Y-%m-%d}: complaint={e.complaint}; BP={e.bp}; pulse={e.pulse}; '
                     f'temp={e.temperature}; diagnosis={e.diagnosis}; notes={e.notes}; rx={rx}')
    for t in p.labtests.filter(status='done')[:10]:
        lines.append(f'Lab {t.test_name}: {t.result_value} {t.unit} (ref {t.ref_low}-{t.ref_high}) {t.remarks}')
    return '\n'.join(lines)


def summarize(patient):
    return _generate(
        'You assist a doctor. Summarize this patient record in at most 8 short bullet points: '
        'active problems, current medications, allergies, abnormal results, and items needing '
        'follow-up. Use only the facts given; do not diagnose or invent details.\n\n'
        + patient_context(patient))


def triage(symptoms, age, departments):
    raw = _generate(
        'You help a hospital receptionist route a patient. Given the symptoms, pick the single most '
        f'suitable department from this list: {", ".join(departments)}. Rate urgency as one of '
        '"routine", "soon", "urgent" (urgent = possible emergency). Also give "mitigation": 2-5 short, '
        'safe steps the patient or staff can take while the patient waits to be seen (first aid, '
        'positioning, fluids, what to avoid); never name prescription drugs or doses. And give '
        '"red_flags": 2-4 signs that mean the patient must be taken to emergency immediately. '
        'Reply as JSON with keys "department", "urgency", "rationale" (one sentence), '
        '"mitigation" (list of strings), "red_flags" (list of strings). Do not diagnose.\n\n'
        f'Patient age: {age}\nSymptoms: {symptoms}', as_json=True)
    try:
        result = json.loads(raw)
    except ValueError as e:
        raise AIUnavailable('AI returned an unreadable answer; try again.') from e
    for k in ('mitigation', 'red_flags'):  # the model sometimes returns one string instead of a list
        v = result.get(k) or []
        result[k] = [v] if isinstance(v, str) else list(v)
    return result
