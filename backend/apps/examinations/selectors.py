"""Who sees which schemes and exams (Phase 9 M3; ADR-083, ADR-084).

* Staff with any examinations staff code (exam view or manage, marks view or moderate, result
  view or process, scheme manage) for the institution or one of its campuses see the
  institution's schemes and exams.
  Teachers hold ``examinations.exam.view`` (plan §10), so they read the institution's exams,
  papers and schemes; which marks sheets they may fill is decided per offering (M4).
* A member with only ``examinations.marks.enter`` sees the exams that have a paper of an
  offering they teach.

Everything else is invisible: views answer 404. Checks are uncached.
"""

from __future__ import annotations

from typing import Any

from django.core.exceptions import ValidationError
from django.db.models import QuerySet

from apps.examinations.models import Exam, GradingScheme, Paper

STAFF_CODES = (
    "examinations.exam.view",
    "examinations.exam.manage",
    "examinations.marks.view",
    "examinations.marks.moderate",
    "examinations.result.view",
    "examinations.result.process",
    "examinations.scheme.manage",
)
ENTER = "examinations.marks.enter"


def sees_institution(actor: Any, institution_id: Any) -> bool:
    from apps.students.selectors import holds_in_institution

    return any(holds_in_institution(actor, code, institution_id) for code in STAFF_CODES)


def taught_offering_ids(actor: Any, institution_id: Any) -> set[Any]:
    from apps.academics.models import OfferingTeacher
    from apps.students.selectors import holds_in_institution, memberships

    if not holds_in_institution(actor, ENTER, institution_id):
        return set()
    return set(
        OfferingTeacher.objects.filter(
            membership_id__in=memberships(actor), offering__institution_id=institution_id
        ).values_list("offering_id", flat=True)
    )


def exams_in(actor: Any, institution_id: Any) -> QuerySet[Exam]:
    rows = Exam.objects.filter(institution_id=institution_id)
    if sees_institution(actor, institution_id):
        return rows
    taught = taught_offering_ids(actor, institution_id)
    exam_ids = Paper.objects.filter(offering_id__in=taught).values("exam_id")
    return rows.filter(pk__in=exam_ids)


def visible_exam(actor: Any, exam_id: Any) -> Exam | None:
    try:
        exam = Exam.objects.select_related("year", "term").filter(pk=exam_id).first()
    except (ValueError, ValidationError):
        return None
    if exam is None:
        return None
    return exam if exams_in(actor, exam.institution_id).filter(pk=exam.pk).exists() else None


def visible_scheme(actor: Any, scheme_id: Any) -> GradingScheme | None:
    try:
        scheme = GradingScheme.objects.filter(pk=scheme_id).first()
    except (ValueError, ValidationError):
        return None
    if scheme is None or not sees_institution(actor, scheme.institution_id):
        return None
    return scheme


def visible_paper(actor: Any, paper_id: Any) -> Paper | None:
    try:
        paper = Paper.objects.select_related("exam").filter(pk=paper_id).first()
    except (ValueError, ValidationError):
        return None
    if paper is None:
        return None
    if sees_institution(actor, paper.institution_id):
        return paper
    return paper if paper.offering_id in taught_offering_ids(actor, paper.institution_id) else None
