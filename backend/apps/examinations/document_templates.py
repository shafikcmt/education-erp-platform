"""The default document templates shipped with the module (Phase 9 M7b; plan §8), in English and
Bengali. They render through the same sandbox as tenant templates (ADR-056); a tenant may publish
its own template of the same kind and choose it instead. Page layout comes from
``apps.files.documents.BASE_CSS``.
"""

from __future__ import annotations

import re

_WORDS = {
    "en": {
        "report_card": "Report card", "transcript": "Academic transcript",
        "admit_card": "Admit card", "tabulation": "Tabulation sheet", "seat_plan": "Seat plan",
        "name": "Name", "number": "Student number", "roll": "Roll", "unit": "Class / section",
        "year": "Year", "exam": "Examination", "subject": "Subject", "marks": "Marks",
        "full": "Full marks", "percent": "%", "grade": "Grade", "point": "Point",
        "result": "Result", "passed": "Passed", "failed": "Failed", "total": "Total", "gpa": "GPA",
        "position": "Position", "section": "In section", "class_": "In class",
        "whole": "In institution", "cgpa": "CGPA", "issued": "Date of issue", "date": "Date",
        "time": "Start time", "duration": "Minutes", "room": "Room", "seat": "Seat",
        "draft": "DRAFT - not for distribution", "signature": "Controller of examinations",
    },
    "bn": {
        "report_card": "ফলাফল বিবরণী", "transcript": "একাডেমিক ট্রান্সক্রিপ্ট",
        "admit_card": "প্রবেশপত্র", "tabulation": "ট্যাবুলেশন শিট", "seat_plan": "আসন বিন্যাস",
        "name": "নাম", "number": "শিক্ষার্থী নম্বর", "roll": "রোল", "unit": "শ্রেণি / শাখা",
        "year": "শিক্ষাবর্ষ", "exam": "পরীক্ষা", "subject": "বিষয়", "marks": "প্রাপ্ত নম্বর",
        "full": "পূর্ণমান", "percent": "শতকরা", "grade": "গ্রেড", "point": "পয়েন্ট",
        "result": "ফলাফল", "passed": "উত্তীর্ণ", "failed": "অনুত্তীর্ণ", "total": "মোট",
        "gpa": "জিপিএ", "position": "মেধাক্রম", "section": "শাখায়", "class_": "শ্রেণিতে",
        "whole": "প্রতিষ্ঠানে", "cgpa": "সিজিপিএ", "issued": "প্রদানের তারিখ",
        "date": "তারিখ", "time": "শুরুর সময়", "duration": "মিনিট", "room": "কক্ষ", "seat": "আসন",
        "draft": "খসড়া - বিতরণের জন্য নয়", "signature": "পরীক্ষা নিয়ন্ত্রক",
    },
    "ar": {
        "report_card": "كشف الدرجات", "transcript": "السجل الأكاديمي",
        "admit_card": "بطاقة دخول الامتحان", "tabulation": "جدول النتائج",
        "seat_plan": "توزيع المقاعد", "name": "الاسم", "number": "رقم الطالب",
        "roll": "رقم القيد", "unit": "الصف / الشعبة", "year": "العام الدراسي",
        "exam": "الامتحان", "subject": "المادة", "marks": "الدرجة المحصلة",
        "full": "الدرجة الكاملة", "percent": "النسبة المئوية", "grade": "التقدير",
        "point": "النقاط", "result": "النتيجة", "passed": "ناجح", "failed": "راسب",
        "total": "المجموع", "gpa": "المعدل", "position": "الترتيب", "section": "في الشعبة",
        "class_": "في الصف", "whole": "في المؤسسة", "cgpa": "المعدل التراكمي",
        "issued": "تاريخ الإصدار", "date": "التاريخ", "time": "وقت البدء",
        "duration": "المدة بالدقائق", "room": "القاعة", "seat": "المقعد",
        "draft": "مسودة - ليست للتوزيع", "signature": "مراقب الامتحانات",
    },
}  # fmt: skip

_RIGHT_TO_LEFT = frozenset({"ar"})
# Codes, numbers and dates read left to right. Without a left-to-right mark on both sides a
# right-to-left paragraph prints "A+" as "+A" and reverses a date.
_LTR_VALUE = re.compile(
    r"\{\{ (?:\w\.)?(?:number|roll|marks|full_marks|percentage|letter|point|total|gpa|cgpa|"
    r"grade|position|issued_on|date|start_time|duration|room|seat|year) \}\}"
)
_LRM = "\u200e"

_HEAD = "<h1>{{ institution }}</h1>"

_REPORT_CARD = (
    _HEAD
    + """<h2>[report_card] - {{ exam }} ({{ year }})</h2>
{% if draft %}<p><strong>[draft]</strong></p>{% endif %}
<p>[name]: <strong>{{ name }}</strong> | [number]: {{ number }} | [roll]: {{ roll }} |
[unit]: {{ unit }}</p>
<table><thead><tr><th>[subject]</th><th>[marks]</th><th>[full]</th><th>[percent]</th>
<th>[grade]</th><th>[point]</th><th>[result]</th></tr></thead><tbody>
{% for s in subjects %}<tr><td>{{ s.name }}</td><td>{{ s.marks }}</td><td>{{ s.full_marks }}</td>
<td>{{ s.percentage }}</td><td>{{ s.letter }}</td><td>{{ s.point }}</td>
<td>{% if s.passed %}[passed]{% else %}[failed]{% endif %}</td></tr>{% endfor %}
</tbody></table>
<p>[total]: {{ total }} | [percent]: {{ percentage }}{% if gpa %} | [gpa]: {{ gpa }}{% endif %}
{% if grade %} | [grade]: {{ grade }}{% endif %} |
[result]: <strong>{% if passed %}[passed]{% else %}[failed]{% endif %}</strong></p>
{% if positions %}<p>[position]:
{% for p in positions %}{% if not loop.first %}, {% endif %}
{% if p.scope == "section" %}[section]{% elif p.scope == "class" %}[class_]
{% else %}[whole]{% endif %}
{{ p.position }}{% endfor %}</p>{% endif %}
<p>[issued]: {{ issued_on }}</p><p style="margin-top: 18mm">________________<br>[signature]</p>"""
)

_TRANSCRIPT = (
    _HEAD
    + """<h2>[transcript]</h2>
<p>[name]: <strong>{{ name }}</strong> | [number]: {{ number }}</p>
{% for e in exams %}<h2>{{ e.exam }} ({{ e.year }})</h2>
<table><thead><tr><th>[subject]</th><th>[percent]</th><th>[grade]</th><th>[point]</th></tr></thead>
<tbody>{% for s in e.subjects %}<tr><td>{{ s.name }}</td><td>{{ s.percentage }}</td>
<td>{{ s.letter }}</td><td>{{ s.point }}</td></tr>{% endfor %}</tbody></table>
<p>{% if e.gpa %}[gpa]: {{ e.gpa }} | {% endif %}
[result]: {% if e.passed %}[passed]{% else %}[failed]{% endif %}</p>{% endfor %}
{% if cgpa %}<p><strong>[cgpa]: {{ cgpa }}</strong></p>{% endif %}
<p>[issued]: {{ issued_on }}</p><p style="margin-top: 18mm">________________<br>[signature]</p>"""
)

_ADMIT_CARD = (
    _HEAD
    + """<h2>[admit_card] - {{ exam }} ({{ year }})</h2>
<p>[name]: <strong>{{ name }}</strong> | [number]: {{ number }} | [roll]: {{ roll }} |
[unit]: {{ unit }}</p>
<table><thead><tr><th>[subject]</th><th>[date]</th><th>[time]</th><th>[duration]</th><th>[room]</th>
</tr></thead><tbody>{% for p in papers %}<tr><td>{{ p.subject }}</td><td>{{ p.date }}</td>
<td>{{ p.start_time }}</td><td>{{ p.duration }}</td><td>{{ p.room }}</td></tr>{% endfor %}
</tbody></table>
<p>[issued]: {{ issued_on }}</p><p style="margin-top: 18mm">________________<br>[signature]</p>"""
)

_TABULATION = (
    _HEAD
    + """<h2>[tabulation] - {{ exam }} ({{ year }})</h2>
{% if draft %}<p><strong>[draft]</strong></p>{% endif %}
<table><thead><tr><th>[roll]</th><th>[name]</th>{% for s in subject_names %}<th>{{ s }}</th>
{% endfor %}<th>[total]</th><th>[gpa]</th><th>[grade]</th><th>[result]</th></tr></thead><tbody>
{% for r in rows %}<tr><td>{{ r.roll }}</td><td>{{ r.name }}</td>{% for c in r.cells %}
<td>{{ c }}</td>{% endfor %}<td>{{ r.total }}</td><td>{{ r.gpa }}</td><td>{{ r.grade }}</td>
<td>{% if r.passed %}[passed]{% else %}[failed]{% endif %}</td></tr>{% endfor %}
</tbody></table><p>[issued]: {{ issued_on }}</p>"""
)

_SEAT_PLAN = (
    _HEAD
    + """<h2>[seat_plan] - {{ exam }} | {{ date }} {{ start_time }}</h2>
<p>[room]: <strong>{{ room }}</strong></p>
<table><thead><tr><th>[seat]</th><th>[roll]</th><th>[name]</th><th>[unit]</th></tr></thead><tbody>
{% for s in seats %}<tr><td>{{ s.seat }}</td><td>{{ s.roll }}</td><td>{{ s.name }}</td>
<td>{{ s.unit }}</td></tr>{% endfor %}</tbody></table>"""
)

_SOURCES = {
    "examinations.report_card": _REPORT_CARD,
    "examinations.transcript": _TRANSCRIPT,
    "examinations.admit_card": _ADMIT_CARD,
    "examinations.tabulation_sheet": _TABULATION,
    "examinations.seat_plan": _SEAT_PLAN,
}
LOCALES = tuple(_WORDS)


def default_template(kind: str, locale: str) -> str:
    """The shipped template with its labels in ``locale`` (English for other locales)."""
    source = _SOURCES[kind]
    for key, word in _WORDS.get(locale, _WORDS["en"]).items():
        source = source.replace(f"[{key}]", word)
    if locale in _RIGHT_TO_LEFT:
        source = _LTR_VALUE.sub(lambda m: f"{_LRM}{m.group(0)}{_LRM}", source)
        return f'<div dir="rtl" lang="{locale}">{source}</div>'
    return source
