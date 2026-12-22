"""Exam documents as PDF (Phase 9 M7b-M8; plan §8-§9, ADR-086): report cards, transcripts, admit
cards, tabulation sheets and seat plans.

Each function authorises, collects **plain** data, renders it through the template sandbox
(a published tenant template of the kind, or the shipped default) and queues the PDF
(``apps.files.documents``).

* **Staff** need ``examinations.document.generate``; documents carrying results also need
  ``examinations.result.view``. Holders of exam management, moderation or whole-scope student
  view cover their institution or campus; others (class teachers) only their own units'
  students. Admit cards, tabulation sheets and seat plans are filtered the same way.
* **Families** get their own or their children's **published** report cards and transcripts
  only. Unpublishing withdraws the PDFs at once.
"""

from __future__ import annotations

import uuid
from typing import Any

from django.conf import settings as django_settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpRequest
from django.utils import timezone
from django.utils.module_loading import import_string

from apps.core.spreadsheets import csv_text
from apps.core.tenancy import require_tenant
from apps.customization import templates_engine, versioning
from apps.customization.models import TemplateDefinition
from apps.customization.template_services import render_published
from apps.examinations import processing, seating
from apps.examinations.config import config_for
from apps.examinations.document_templates import LOCALES, default_template
from apps.examinations.marks import roster
from apps.examinations.models import Cumulative, Exam, ExamStatus, Paper, Result, ResultRun
from apps.files import documents
from apps.files.models import GeneratedDocument
from apps.rbac.engine import ScopeTarget, has_perm

GENERATE = "examinations.document.generate"
RESULT_VIEW = "examinations.result.view"
OWN = "examinations.result.view_own"
WIDE_CODES = (
    "examinations.exam.manage",
    "examinations.marks.moderate",
    "students.student.view",
)
MAX_STUDENTS = 150  # one card per page, well inside the PDF page limit
MAX_ROWS = 1000
RUN_SOURCE, STUDENT_SOURCE = "examinations.run", "examinations.student"
PORTAL_RETENTION_DAYS = 1  # a family link to a child can be removed: keep their copies briefly


# ------------------------------------------------------------------ who
def _targets(institution_id: Any) -> tuple[ScopeTarget, list[tuple[Any, ScopeTarget]]]:
    from apps.tenancy.models import Campus

    tenant = require_tenant().id
    campuses = Campus.objects.filter(institution_id=institution_id).values_list("pk", flat=True)
    return ScopeTarget(tenant, institution_id), [
        (c, ScopeTarget(tenant, institution_id, c)) for c in campuses
    ]


def allowed_students(actor: Any, institution_id: Any) -> set[Any] | None:
    """``None``: every student of the institution. Otherwise the ids the member may print."""
    from apps.students.models import Enrollment
    from apps.students.selectors import assigned_units

    whole, campuses = _targets(institution_id)
    if any(has_perm(actor, c, target=whole, use_cache=False) for c in WIDE_CODES):
        return None
    own_campuses = [
        campus
        for campus, target in campuses
        if any(has_perm(actor, c, target=target, use_cache=False) for c in WIDE_CODES)
    ]
    active = Enrollment.objects.filter(
        institution_id=institution_id, status=Enrollment.Status.ACTIVE
    )
    ids = set(active.filter(unit__campus_id__in=own_campuses).values_list("student_id", flat=True))
    ids |= set(
        active.filter(unit_id__in=assigned_units(actor)).values_list("student_id", flat=True)
    )
    return ids


def _require(actor: Any, institution_id: Any, *codes: str) -> None:
    from apps.students.selectors import holds_in_institution

    for code in codes:
        if not holds_in_institution(actor, code, institution_id):
            raise PermissionDenied(code)


# ------------------------------------------------------------------ plain data
def _names(model: Any, ids: Any, locale: str) -> dict[str, str]:
    return {
        str(pk): (i18n or {}).get(locale) or name
        for pk, name, i18n in model.objects.filter(pk__in=list(ids)).values_list(
            "pk", "name", "name_i18n"
        )
    }


def _subject_names(results: list[Result], locale: str) -> dict[str, str]:
    from apps.academics.models import Subject

    return _names(Subject, {s["subject"] for r in results for s in r.subjects}, locale)


def _institution(institution_id: Any, locale: str) -> str:
    from apps.tenancy.models import Institution

    return str(Institution.objects.values_list("name", flat=True).get(pk=institution_id))


def _students(student_ids: Any, year_id: Any, locale: str) -> dict[str, dict[str, str]]:
    """Name, number, roll and unit per student, as enrolled in the year."""
    from apps.academics.models import Unit
    from apps.students.models import Enrollment, Student

    ids = list(student_ids)
    enrolled = {
        sid: (roll, unit)
        for sid, roll, unit in Enrollment.objects.filter(
            student_id__in=ids, year_id=year_id
        ).values_list("student_id", "roll_number", "unit_id")
    }
    units = _names(Unit, {u for _, u in enrolled.values()}, locale)
    out = {}
    for row in Student.objects.filter(pk__in=ids):
        roll, unit = enrolled.get(row.pk, ("", None))
        out[str(row.pk)] = {
            "name": (row.name_i18n or {}).get(locale) or row.name,
            "number": row.number,
            "roll": roll,
            "unit": units.get(str(unit), ""),
            "unit_id": str(unit or ""),
        }
    return out


def _roll_key(student: dict[str, str]) -> tuple[str, int, str, str]:
    roll = student["roll"]
    return (student["unit"], int(roll) if roll.isdigit() else 10**9, roll, student["name"])


def _year_name(year_id: Any) -> str:
    from apps.academics.models import AcademicYear

    return str(AcademicYear.objects.values_list("name", flat=True).get(pk=year_id))


def _today() -> str:
    return timezone.localdate().isoformat()


def _text(value: Any) -> str:
    return "" if value is None else str(value)


# ------------------------------------------------------------------ rendering and queueing
def _render(kind: str, template_key: str, locale: str, data: dict[str, Any]) -> str:
    if template_key:
        template = versioning.published(TemplateDefinition, template_key)
        if template is None or template.kind != kind:
            raise ValidationError({"template": f"Choose a published template of the kind {kind}."})
        return render_published(template_key, locale, data)["body"]
    try:
        return templates_engine.render(
            default_template(kind, locale), data, html=True, max_output=200_000
        )
    except templates_engine.TemplateRenderError as exc:
        raise ValidationError({"document": str(exc)}) from None


def _queue(
    actor: Any,
    kind: str,
    name: str,
    bodies: list[str],
    *,
    institution_id: Any,
    source: tuple[str, uuid.UUID] | None,
    request: HttpRequest | None,
    family: bool = False,
) -> GeneratedDocument:
    if not bodies:
        raise ValidationError({"students": "There is nothing to print for this selection."})
    return documents.request_pdf(
        actor=actor,
        kind=kind,
        name=f"{name}.pdf",
        html=documents.pages(bodies),
        permission=OWN if family else GENERATE,
        institution_id=None if family else institution_id,
        source=source,
        retention_days=PORTAL_RETENTION_DAYS
        if family
        else config_for(institution_id).document_retention_days,
        request=request,
    )


def _check_locale(locale: str) -> None:
    if locale not in LOCALES:
        raise ValidationError({"locale": f"Choose one of {', '.join(LOCALES)}."})


def _number(value: Any) -> str:
    """Marks as people write them: ``81.0000`` is 81 and ``64.5000`` is 64.5."""
    text = str(value)
    return text.rstrip("0").rstrip(".") if "." in text else text


def _chosen(
    actor: Any, institution_id: Any, year_id: Any, results: list[Result], locale: str,
    unit_id: Any, student_id: Any, limit: int,
) -> list[tuple[Result, dict[str, str]]]:  # fmt: skip
    """The results the member may print, narrowed to a unit or a student, in roll order."""
    allowed = allowed_students(actor, institution_id)
    if allowed is not None:
        results = [r for r in results if r.student_id in allowed]
    if student_id is not None:
        results = [r for r in results if r.student_id == student_id]
    people = _students([r.student_id for r in results], year_id, locale)
    rows = [(r, people[str(r.student_id)]) for r in results]
    if unit_id is not None:
        rows = [(r, p) for r, p in rows if p["unit_id"] == str(unit_id)]
    if len(rows) > limit:
        raise ValidationError({"unit": f"At most {limit} students at once; choose a section."})
    return sorted(rows, key=lambda pair: _roll_key(pair[1]))


def _card_data(
    exam: Exam, run: ResultRun, result: Result, person: dict[str, str], names: dict[str, str],
    locale: str, institution: str, year: str, show_position: bool,
) -> dict[str, Any]:  # fmt: skip
    return {
        "institution": institution,
        "exam": (exam.name_i18n or {}).get(locale) or exam.name,
        "year": year,
        "draft": run.draft,
        "name": person["name"],
        "number": person["number"],
        "roll": person["roll"],
        "unit": person["unit"],
        "subjects": [
            {
                "name": names.get(s["subject"], ""),
                "marks": _number(s["marks"]),
                "full_marks": _number(s["full_marks"]),
                "percentage": s["percentage"],
                "letter": _text(s.get("letter")),
                "point": _text(s.get("point")),
                "passed": s["passed"],
            }
            for s in result.subjects
        ],
        "total": str(result.total),
        "percentage": str(result.percentage),
        "gpa": _text(result.gpa),
        "grade": result.grade,
        "passed": result.passed,
        "positions": [
            {"scope": scope, "position": str(position)}
            for scope, position in sorted(result.positions.items())
            if show_position and position and not scope.startswith("_")
        ],
        "issued_on": _today(),
    }


def report_cards(
    *, actor: Any, run: ResultRun, unit_id: Any = None, student_id: Any = None,
    template: str = "", locale: str = "en", request: HttpRequest | None = None,
) -> GeneratedDocument:  # fmt: skip
    _check_locale(locale)
    _require(actor, run.institution_id, GENERATE, RESULT_VIEW)
    exam = Exam.objects.get(pk=run.exam_id)
    results = list(Result.objects.filter(run=run))
    chosen = _chosen(
        actor, run.institution_id, exam.year_id, results, locale, unit_id, student_id,
        MAX_STUDENTS,
    )  # fmt: skip
    names = _subject_names([r for r, _ in chosen], locale)
    institution, year = _institution(run.institution_id, locale), _year_name(exam.year_id)
    show = config_for(run.institution_id).show_position_on_card
    kind = "examinations.report_card"
    bodies = [
        _render(
            kind, template, locale,
            _card_data(exam, run, r, p, names, locale, institution, year, show),
        )
        for r, p in chosen
    ]  # fmt: skip
    return _queue(
        actor, kind, f"report-card-{exam.code}", bodies, institution_id=run.institution_id,
        source=(RUN_SOURCE, run.pk), request=request,
    )  # fmt: skip


def _tabulation(
    actor: Any, run: ResultRun, unit_id: Any, locale: str
) -> tuple[Exam, list[str], list[dict[str, Any]]]:
    _require(actor, run.institution_id, GENERATE, RESULT_VIEW)
    exam = Exam.objects.get(pk=run.exam_id)
    results = list(Result.objects.filter(run=run))
    chosen = _chosen(
        actor, run.institution_id, exam.year_id, results, locale, unit_id, None, MAX_ROWS
    )
    names = _subject_names([r for r, _ in chosen], locale)
    subjects = sorted(names, key=lambda pk: (names[pk], pk))
    rows = []
    for result, person in chosen:
        by_subject = {s["subject"]: s for s in result.subjects}
        cells = []
        for subject in subjects:
            row = by_subject.get(subject)
            cell = f"{_number(row['marks'])} {row.get('letter') or ''}" if row else ""
            cells.append(cell.strip())
        rows.append(
            {
                "roll": person["roll"],
                "name": person["name"],
                "number": person["number"],
                "cells": cells,
                "total": str(result.total),
                "gpa": _text(result.gpa),
                "grade": result.grade,
                "passed": result.passed,
                "positions": {k: v for k, v in result.positions.items() if not k.startswith("_")},
            }
        )
    return exam, [names[s] for s in subjects], rows


def tabulation_sheet(
    *, actor: Any, run: ResultRun, unit_id: Any = None, template: str = "", locale: str = "en",
    request: HttpRequest | None = None,
) -> GeneratedDocument:  # fmt: skip
    _check_locale(locale)
    exam, subject_names, rows = _tabulation(actor, run, unit_id, locale)
    kind = "examinations.tabulation_sheet"
    bodies = []
    if rows:
        data = {
            "institution": _institution(run.institution_id, locale),
            "exam": (exam.name_i18n or {}).get(locale) or exam.name,
            "year": _year_name(exam.year_id),
            "draft": run.draft,
            "subject_names": subject_names,
            "rows": [{k: v for k, v in r.items() if k != "positions"} for r in rows],
            "issued_on": _today(),
        }
        bodies = [_render(kind, template, locale, data)]
    return _queue(
        actor, kind, f"tabulation-{exam.code}", bodies, institution_id=run.institution_id,
        source=(RUN_SOURCE, run.pk), request=request,
    )  # fmt: skip


def tabulation_csv(*, actor: Any, run: ResultRun, unit_id: Any = None) -> str:
    """The tabulation sheet and merit list as one formula-safe CSV."""
    _, subject_names, rows = _tabulation(actor, run, unit_id, "en")
    scopes = sorted({k for r in rows for k in r["positions"]})
    header = ["roll", "number", "name", *subject_names, "total", "gpa", "grade", "passed"]
    return csv_text(
        [*header, *[f"position_{s}" for s in scopes]],
        [
            [r["roll"], r["number"], r["name"], *r["cells"], r["total"], r["gpa"], r["grade"],
             "yes" if r["passed"] else "no", *[r["positions"].get(s, "") for s in scopes]]
            for r in rows
        ],
    )  # fmt: skip


def _published_of(student_id: Any) -> list[Result]:
    return list(
        Result.objects.filter(
            student_id=student_id,
            run__published_at__isnull=False,
            run__unpublished_at__isnull=True,
        ).order_by("run__published_at")
    )


def _transcript_bodies(student: Any, template: str, locale: str) -> list[str]:
    results = _published_of(student.pk)
    if not results:
        return []
    names = _subject_names(results, locale)
    exams = {e.pk: e for e in Exam.objects.filter(pk__in={r.exam_id for r in results})}
    overall = Cumulative.objects.filter(student_id=student.pk, year__isnull=True).first()
    data = {
        "institution": _institution(student.institution_id, locale),
        "name": (student.name_i18n or {}).get(locale) or student.name,
        "number": student.number,
        "exams": [
            {
                "exam": (exams[r.exam_id].name_i18n or {}).get(locale) or exams[r.exam_id].name,
                "year": _year_name(exams[r.exam_id].year_id),
                "subjects": [
                    {
                        "name": names.get(s["subject"], ""),
                        "percentage": s["percentage"],
                        "letter": _text(s.get("letter")),
                        "point": _text(s.get("point")),
                    }
                    for s in r.subjects
                ],
                "gpa": _text(r.gpa),
                "passed": r.passed,
            }
            for r in results
        ],
        "cgpa": _text(overall.cgpa if overall else None),
        "issued_on": _today(),
    }
    return [_render("examinations.transcript", template, locale, data)]


def transcript(
    *, actor: Any, student: Any, template: str = "", locale: str = "en",
    request: HttpRequest | None = None,
) -> GeneratedDocument:  # fmt: skip
    _check_locale(locale)
    _require(actor, student.institution_id, GENERATE, RESULT_VIEW)
    allowed = allowed_students(actor, student.institution_id)
    if allowed is not None and student.pk not in allowed:
        raise PermissionDenied(GENERATE)
    return _queue(
        actor, "examinations.transcript", f"transcript-{student.number}",
        _transcript_bodies(student, template, locale), institution_id=student.institution_id,
        source=(STUDENT_SOURCE, student.pk), request=request,
    )  # fmt: skip


def family_document(
    *, actor: Any, student_id: uuid.UUID, kind: str, exam_id: Any = None, locale: str = "en",
    request: HttpRequest | None = None,
) -> GeneratedDocument | None:  # fmt: skip
    """A report card (of one published exam) or the transcript for the student themself or a
    guardian; ``None`` when the actor may not see it (the view answers 404)."""
    from apps.students.models import Student
    from apps.students.selectors import relation_to

    _check_locale(locale)
    if not relation_to(actor, student_id):
        return None
    student = Student.objects.get(pk=student_id)
    if kind == "transcript":
        bodies = _transcript_bodies(student, "", locale)
        if not bodies:
            return None
        return _queue(
            actor, "examinations.transcript", f"transcript-{student.number}", bodies,
            institution_id=student.institution_id, source=(STUDENT_SOURCE, student.pk),
            request=request, family=True,
        )  # fmt: skip
    result = next((r for r in _published_of(student.pk) if r.exam_id == exam_id), None)
    if result is None:
        return None
    exam = Exam.objects.get(pk=result.exam_id)
    run = ResultRun.objects.get(pk=result.run_id)
    person = _students([student.pk], exam.year_id, locale)[str(student.pk)]
    data = _card_data(
        exam, run, result, person, _subject_names([result], locale), locale,
        _institution(student.institution_id, locale), _year_name(exam.year_id),
        config_for(student.institution_id).show_position_on_card,
    )  # fmt: skip
    return _queue(
        actor, "examinations.report_card", f"report-card-{exam.code}",
        [_render("examinations.report_card", "", locale, data)],
        institution_id=student.institution_id, source=(RUN_SOURCE, run.pk), request=request,
        family=True,
    )  # fmt: skip


# ------------------------------------------------------------------ admit cards and seat plans
def _rooms(institution_id: Any) -> dict[str, dict[str, Any]]:
    """Rooms of the institution, from whichever module provides them (``EXAMINATIONS_ROOMS``)."""
    path = getattr(django_settings, "EXAMINATIONS_ROOMS", "")
    return {str(r["id"]): r for r in import_string(path)(institution_id)} if path else {}


def _paper_students(exam: Exam, papers: list[Paper]) -> dict[Any, list[Paper]]:
    out: dict[Any, list[Paper]] = {}
    for paper in papers:
        for student in roster(paper, exam):
            out.setdefault(student["student_id"], []).append(paper)
    return out


def _paper_subjects(papers: list[Paper], locale: str) -> dict[Any, str]:
    from apps.academics.models import Offering, Subject

    subject_of = dict(
        Offering.objects.filter(pk__in=[p.offering_id for p in papers]).values_list(
            "pk", "subject_id"
        )
    )
    names = _names(Subject, subject_of.values(), locale)
    return {p.pk: names.get(str(subject_of[p.offering_id]), "") for p in papers}


def _ineligible(exam: Exam, student_ids: list[Any]) -> set[Any]:
    """Students a published ``examinations.eligibility`` rule refuses before results exist
    (``attendance.*`` only). A rule that fails to evaluate blocks nobody (ADR-087)."""
    from apps.customization.models import Lifecycle, RuleDefinition
    from apps.customization.registry import declared_namespaces
    from apps.customization.rules import RuleError, evaluate

    rules = list(
        RuleDefinition.objects.filter(
            namespace=processing.ELIGIBILITY, status=Lifecycle.PUBLISHED
        ).values_list("rule", flat=True)
    )
    if not rules:
        return set()
    namespace = declared_namespaces()[processing.ELIGIBILITY]
    context = processing._hook_context([str(s) for s in student_ids], exam)
    refused = set()
    for sid in student_ids:
        for rule in rules:
            try:
                if evaluate(rule, namespace, context.get(str(sid), {})) is not True:
                    refused.add(sid)
            except RuleError:
                continue
    return refused


def admit_cards(
    *, actor: Any, exam: Exam, unit_id: Any = None, student_id: Any = None, template: str = "",
    locale: str = "en", request: HttpRequest | None = None,
) -> GeneratedDocument:  # fmt: skip
    _check_locale(locale)
    _require(actor, exam.institution_id, GENERATE)
    if exam.status == ExamStatus.DRAFT:
        raise ValidationError({"exam": "Schedule the exam before printing admit cards."})
    papers = list(Paper.objects.filter(exam=exam).order_by("date", "start_time", "pk"))
    sitting = _paper_students(exam, papers)
    allowed = allowed_students(actor, exam.institution_id)
    ids = [
        s
        for s in sitting
        if (allowed is None or s in allowed) and (student_id is None or s == student_id)
    ]
    people = _students(ids, exam.year_id, locale)
    if unit_id is not None:
        ids = [s for s in ids if people[str(s)]["unit_id"] == str(unit_id)]
    refused = _ineligible(exam, ids)
    ids = sorted((s for s in ids if s not in refused), key=lambda s: _roll_key(people[str(s)]))
    if len(ids) > MAX_STUDENTS:
        raise ValidationError({"unit": f"At most {MAX_STUDENTS} students at once."})
    subjects = _paper_subjects(papers, locale)
    rooms = _rooms(exam.institution_id)
    institution, year = _institution(exam.institution_id, locale), _year_name(exam.year_id)
    kind = "examinations.admit_card"
    bodies = []
    for sid in ids:
        person = people[str(sid)]
        data = {
            "institution": institution,
            "exam": (exam.name_i18n or {}).get(locale) or exam.name,
            "year": year,
            **{k: person[k] for k in ("name", "number", "roll", "unit")},
            "papers": [
                {
                    "subject": subjects[p.pk],
                    "date": _text(p.date),
                    "start_time": p.start_time.strftime("%H:%M") if p.start_time else "",
                    "duration": _text(p.duration_minutes),
                    "room": rooms.get(str(p.room_ref), {}).get("name", ""),
                }
                for p in sitting[sid]
            ],
            "issued_on": _today(),
        }
        bodies.append(_render(kind, template, locale, data))
    return _queue(
        actor, kind, f"admit-cards-{exam.code}", bodies, institution_id=exam.institution_id,
        source=None, request=request,
    )  # fmt: skip


def seat_plan(
    *, actor: Any, exam: Exam, date: Any, room_ids: list[Any], start_time: Any = None,
    mix: bool = False, locale: str = "en",
) -> list[dict[str, Any]]:  # fmt: skip
    """The allocation for one sitting (a date, optionally a start time). Computed, not stored:
    it follows the roster, and the printed PDF is the copy that was used."""
    _check_locale(locale)
    _require(actor, exam.institution_id, GENERATE)
    if allowed_students(actor, exam.institution_id) is not None:
        _, campuses = _targets(exam.institution_id)
        if not any(
            has_perm(actor, c, target=t, use_cache=False) for _, t in campuses for c in WIDE_CODES
        ):
            raise PermissionDenied(GENERATE)  # a seat plan mixes classes: not a class teacher's
    papers = Paper.objects.filter(exam=exam, date=date)
    if start_time is not None:
        papers = papers.filter(start_time=start_time)
    sitting = _paper_students(exam, list(papers.order_by("pk")))
    if not sitting:
        raise ValidationError({"date": "No paper with students sits then."})
    allowed = allowed_students(actor, exam.institution_id)
    ids = [s for s in sitting if allowed is None or s in allowed]
    people = _students(ids, exam.year_id, locale)
    known = _rooms(exam.institution_id)
    if any(str(r) not in known for r in room_ids):
        raise ValidationError({"rooms": "Not found in this institution."})
    rooms = [
        seating.Room(str(r), known[str(r)]["name"], known[str(r)]["capacity"]) for r in room_ids
    ]
    candidates = [
        seating.Candidate(str(s), people[str(s)]["unit"], people[str(s)]["roll"],
                          people[str(s)]["name"])
        for s in ids
    ]  # fmt: skip
    try:
        plan = seating.allocate(candidates, rooms, mix=mix)
    except seating.SeatingError as exc:
        raise ValidationError({"rooms": str(exc)}) from None
    return [
        {
            "room": part["room"].id,
            "name": part["room"].name,
            "seats": [
                {"seat": n, "student": c.student, "name": c.name, "roll": c.roll, "unit": c.group}
                for n, c in part["seats"]
            ],
        }
        for part in plan
    ]


def seat_plan_document(
    *, actor: Any, exam: Exam, date: Any, room_ids: list[Any], start_time: Any = None,
    mix: bool = False, template: str = "", locale: str = "en",
    request: HttpRequest | None = None,
) -> GeneratedDocument:  # fmt: skip
    plan = seat_plan(
        actor=actor, exam=exam, date=date, room_ids=room_ids, start_time=start_time, mix=mix,
        locale=locale,
    )  # fmt: skip
    kind = "examinations.seat_plan"
    institution = _institution(exam.institution_id, locale)
    bodies = [
        _render(
            kind, template, locale,
            {
                "institution": institution,
                "exam": (exam.name_i18n or {}).get(locale) or exam.name,
                "date": str(date),
                "start_time": start_time.strftime("%H:%M") if start_time else "",
                "room": part["name"],
                "seats": [{k: str(s[k]) for k in ("seat", "roll", "name", "unit")}
                          for s in part["seats"]],
            },
        )
        for part in plan
    ]  # fmt: skip
    return _queue(
        actor, kind, f"seat-plan-{exam.code}", bodies, institution_id=exam.institution_id,
        source=None, request=request,
    )  # fmt: skip


def withdraw_published(run: ResultRun) -> None:
    """A run stops being published: its PDFs and its students' transcripts are withdrawn."""
    documents.withdraw(RUN_SOURCE, [run.pk])
    documents.withdraw(
        STUDENT_SOURCE, Result.objects.filter(run=run).values_list("student_id", flat=True)
    )
