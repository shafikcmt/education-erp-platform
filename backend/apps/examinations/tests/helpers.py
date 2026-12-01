"""Shared helpers for the examinations tests (Phase 9 M5-M6): an exam over section A with an
exam-wide written component (100, pass 33) and the Maths and Science papers; marks entered,
submitted and locked by a moderator."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

from apps.examinations import marks, services
from apps.examinations.models import ExamStatus, Paper

TODAY = dt.date.today()
WRITTEN = [
    {"code": "written", "name": "Written", "full_marks": Decimal(100), "pass_marks": Decimal(33)}
]


def make_exam(org, owner, w, code: str, kind: str = "term"):
    exam = services.create_exam(
        actor=owner.user,
        institution=org.north,
        year=w["year"],
        code=code,
        name=code,
        kind=kind,
        start_date=TODAY + dt.timedelta(days=10),
        units=[w["a"]],
        scheme=w["gpa5"],
    )
    if kind == "composite":
        return exam
    services.set_components(actor=owner.user, exam=exam, components=WRITTEN)
    services.add_papers(actor=owner.user, exam=exam, offerings=[w["a_maths"], w["a_sci"]])
    services.transition(actor=owner.user, exam=exam, to=ExamStatus.SCHEDULED)
    services.transition(actor=owner.user, exam=exam, to=ExamStatus.MARKS_OPEN)
    return exam


def enter(org, owner, w, exam, scores: dict[str, dict[str, str]], *, lock: bool = True):
    """``scores``: student name -> {"maths": marks, "sci": marks}. The owner (a moderator)
    enters, submits and locks each paper."""
    for subject, offering in (("maths", w["a_maths"]), ("sci", w["a_sci"])):
        paper = Paper.objects.get(exam=exam, offering=offering)
        [component] = marks.components_for(paper)
        entries = [
            {"student": w[name].pk, "component": component.pk, "marks": Decimal(values[subject])}
            for name, values in scores.items()
        ]
        paper = marks.save(actor=owner.user, paper=paper, version=paper.version, entries=entries)
        paper = marks.submit(actor=owner.user, paper=paper, version=paper.version)
        if lock:
            marks.lock(actor=owner.user, paper=paper, version=paper.version)
