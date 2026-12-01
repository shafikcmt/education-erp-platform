"""Result processing runs (Phase 9 M5; ADR-085, ADR-087).

* **Inputs:** for each paper, the components that apply and the roster's marks become the
  calculator's inputs (a missing mark in a draft run counts as absent). Credits come from the
  offering (or its subject). A composite exam combines its source exams' latest finished,
  non-draft runs by weight (``calculator.combine``) and bands the weighted percentages.
* **A run** is numbered per exam, pins the exam's scheme version and a snapshot of the settings
  it used, stores the SHA-256 of its canonical inputs, and writes one result per student in the
  same transaction. A run is a **draft** while any paper is not locked (or a composite source
  has no final run); drafts are never publishable. A finished final run moves the exam to
  ``processed``. Re-running creates run n+1; earlier runs are kept for comparison.
* **Stale:** a run is stale when a paper was (re-)locked after it started or is not locked now
  (for a composite: a source has a newer final run). Publication (M6) refuses stale runs.
* **Merit positions** per section (the paper's unit), class (its parent) and institution, as
  the ``examinations.merit_scopes`` setting says.
* **Eligibility** (``examinations.eligibility``, ADR-087): a published rule that is not true
  makes a student ineligible; a rule that fails to evaluate blocks nobody and is reported on
  the row. Other modules add variables by path (``EXAMINATIONS_ELIGIBILITY_CONTEXT``).
* **CGPA** (credit-based): recomputed from published term and final results (on publication,
  M6).
* **Promotion variables:** ``exam.gpa``, ``exam.percentage``, ``exam.failed_subjects`` and
  ``exam.passed`` from the year's latest published final result (``STUDENTS_PROMOTION_CONTEXT``).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from decimal import Decimal
from typing import Any

from django.conf import settings as django_settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Max
from django.http import HttpRequest
from django.utils import timezone
from django.utils.module_loading import import_string

from apps.audit.services import record as audit
from apps.core.tenancy import require_tenant
from apps.examinations import calculator
from apps.examinations.config import config_for
from apps.examinations.marks import components_for, roster
from apps.examinations.models import (
    CompositePart,
    Cumulative,
    Exam,
    ExamKind,
    ExamStatus,
    GradingScheme,
    GradingSchemeVersion,
    Mark,
    MarkStatus,
    Paper,
    PaperState,
    Result,
    ResultRun,
)
from apps.rbac.engine import ScopeTarget, has_perm

PROCESS = "examinations.result.process"
ELIGIBILITY = "examinations.eligibility"
PROCESSABLE = (ExamStatus.MARKS_CLOSED, ExamStatus.PROCESSED, ExamStatus.PUBLISHED)
CENT = Decimal("0.01")

Inputs = tuple[dict[str, list[calculator.SubjectInput]], dict[str, Any], bool]
Eligibility = dict[str, tuple[bool, list[str]]]


# ------------------------------------------------------------------ inputs
def _subject_credits(subject_ids: Iterable[Any]) -> dict[Any, Decimal | None]:
    from apps.academics.models import Subject

    return dict(Subject.objects.filter(pk__in=set(subject_ids)).values_list("pk", "credits"))


def _paper_inputs(exam: Exam) -> Inputs:
    """Per student: their subjects; the student's section unit; whether every paper is locked."""
    from apps.academics.models import Offering

    papers = list(Paper.objects.filter(exam=exam).order_by("pk"))
    offerings = {o.pk: o for o in Offering.objects.filter(pk__in=[p.offering_id for p in papers])}
    credits_of = _subject_credits(o.subject_id for o in offerings.values())
    marks: dict[tuple[Any, Any, Any], Mark] = {
        (m.paper_id, m.student_id, m.component_id): m for m in Mark.objects.filter(exam=exam)
    }
    subjects: dict[str, list[calculator.SubjectInput]] = {}
    sections: dict[str, Any] = {}
    all_locked = bool(papers)
    for paper in papers:
        all_locked = all_locked and paper.state == PaperState.LOCKED
        offering = offerings[paper.offering_id]
        credits = offering.credits or credits_of.get(offering.subject_id)
        comps = components_for(paper)
        for student in roster(paper, exam):
            sid = str(student["student_id"])
            sections.setdefault(sid, offering.unit_id)
            cells = []
            for c in comps:
                mark = marks.get((paper.pk, student["student_id"], c.pk))
                cells.append(
                    calculator.ComponentInput(
                        code=c.code,
                        full_marks=c.full_marks,
                        marks=mark.marks if mark else None,
                        status=mark.status if mark else MarkStatus.ABSENT,
                        pass_marks=c.pass_marks,
                        weight=c.weight,
                    )
                )
            subjects.setdefault(sid, []).append(
                calculator.SubjectInput(
                    subject=str(offering.subject_id), components=tuple(cells), credits=credits
                )
            )
    return subjects, sections, all_locked


def _composite_inputs(exam: Exam) -> Inputs:
    parts = list(CompositePart.objects.filter(exam=exam).order_by("source_id"))
    per_student: dict[str, list[tuple[Decimal, dict[str, Decimal]]]] = {}
    sections: dict[str, Any] = {}
    final = bool(parts)
    for part in parts:
        run = (
            ResultRun.objects.filter(exam_id=part.source_id, status="done", draft=False)
            .order_by("-number")
            .first()
        )
        if run is None:
            final = False
            continue
        for row in Result.objects.filter(run=run):
            sid = str(row.student_id)
            pct = {s["subject"]: Decimal(s["percentage"]) for s in row.subjects}
            per_student.setdefault(sid, []).append((part.weight, pct))
            if row.positions.get("_unit"):
                sections.setdefault(sid, row.positions["_unit"])
    subjects: dict[str, list[calculator.SubjectInput]] = {}
    for sid, weighted in per_student.items():
        missing = Decimal(100) - sum((w for w, _ in weighted), Decimal(0))
        if missing:
            weighted.append((missing, {}))  # a source without this student's result counts as 0
        combined = calculator.combine(weighted)
        subjects[sid] = [
            calculator.SubjectInput(
                subject=subject,
                components=(calculator.ComponentInput("total", Decimal(100), pct.quantize(CENT)),),
            )
            for subject, pct in combined.items()
        ]
    return subjects, sections, final


# ------------------------------------------------------------------ eligibility and positions
def _hook_context(student_ids: list[str], exam: Exam) -> dict[str, dict[str, Any]]:
    """Variables other modules add by path (``EXAMINATIONS_ELIGIBILITY_CONTEXT``; Phase 8:
    ``attendance.*`` from the year's start to the exam), so examinations never imports them."""
    from apps.academics.models import AcademicYear

    ids = [uuid.UUID(s) for s in student_ids]
    start = AcademicYear.objects.values_list("start_date", flat=True).get(pk=exam.year_id)
    out: dict[str, dict[str, Any]] = {}
    for path in getattr(django_settings, "EXAMINATIONS_ELIGIBILITY_CONTEXT", []):
        for sid, values in import_string(path)(ids, start, exam.start_date).items():
            out.setdefault(str(sid), {}).update(values)
    return out


def _eligibility(results: dict[str, calculator.StudentResult], exam: Exam) -> Eligibility:
    from apps.customization.models import Lifecycle, RuleDefinition
    from apps.customization.registry import declared_namespaces
    from apps.customization.rules import RuleError, evaluate

    rules = list(
        RuleDefinition.objects.filter(
            namespace=ELIGIBILITY, status=Lifecycle.PUBLISHED
        ).values_list("rule", flat=True)
    )
    out: Eligibility = {s: (True, []) for s in results}
    if not rules:
        return out
    namespace = declared_namespaces()[ELIGIBILITY]
    extra = _hook_context(list(results), exam)
    for sid, result in results.items():
        context = {
            **extra.get(sid, {}),
            "result.gpa": float(result.gpa) if result.gpa is not None else None,
            "result.percentage": float(result.percentage),
            "result.failed_subjects": sum(1 for s in result.subjects if not s.passed),
            "result.passed": result.passed,
        }
        eligible, messages = True, []
        for rule in rules:
            try:
                if evaluate(rule, namespace, context) is not True:
                    eligible = False
            except RuleError:
                messages.append("eligibility_rule_error")
        out[sid] = (eligible, messages)
    return out


def _groups(sections: dict[str, Any], scopes: Iterable[str]) -> dict[str, dict[str, str]]:
    from apps.academics.models import Unit

    parents = dict(
        Unit.objects.filter(pk__in={u for u in sections.values() if u}).values_list(
            "pk", "parent_id"
        )
    )
    groups: dict[str, dict[str, str]] = {}
    for scope in scopes:
        if scope == "section":
            groups[scope] = {s: str(u) for s, u in sections.items() if u}
        elif scope == "class":
            groups[scope] = {s: str(parents.get(u) or u) for s, u in sections.items() if u}
        elif scope == "institution":
            groups[scope] = dict.fromkeys(sections, "all")
    return groups


# ------------------------------------------------------------------ the run
def _text(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def _subject_rows(
    result: calculator.StudentResult, credits: dict[str, Decimal | None]
) -> list[dict[str, Any]]:
    """The result's subjects, with the credits they were processed with (CGPA reads them)."""
    return [
        {
            "subject": s.subject,
            "credits": _text(credits.get(s.subject)),
            "marks": str(s.marks),
            "full_marks": str(s.full_marks),
            "percentage": str(s.percentage),
            "letter": s.letter,
            "point": _text(s.point),
            "passed": s.passed,
            "optional": s.optional,
            "reasons": list(s.reasons),
        }
        for s in result.subjects
    ]


def _membership_id(actor: Any) -> Any:
    from apps.students.selectors import memberships

    found = memberships(actor)
    return found[0] if found else None


def process(*, actor: Any, exam: Exam, request: HttpRequest | None = None) -> ResultRun:
    target = ScopeTarget(require_tenant().id, exam.institution_id)
    if not has_perm(actor, PROCESS, target=target, use_cache=False):
        raise PermissionDenied(PROCESS)
    with transaction.atomic():
        row = Exam.objects.select_for_update().get(pk=exam.pk)
        composite = row.kind == ExamKind.COMPOSITE
        allowed = (ExamStatus.SCHEDULED, *PROCESSABLE) if composite else PROCESSABLE
        if row.status not in allowed:
            raise ValidationError({"status": "Close marks entry before processing."})
        assert row.scheme_version_id is not None  # noqa: S101 - pinned outside draft
        version = GradingSchemeVersion.objects.get(pk=row.scheme_version_id)
        kind = GradingScheme.objects.values_list("kind", flat=True).get(pk=version.scheme_id)
        scheme = calculator.parse_scheme(kind, version.definition)
        cfg = config_for(row.institution_id)
        snapshot = {
            "absent_counts_as": cfg.absent_counts_as,
            "merit_ranking": cfg.merit_ranking,
            "merit_scopes": list(cfg.merit_scopes),
            "position_for_failed": cfg.position_for_failed,
        }
        subjects, sections, final = (_composite_inputs if composite else _paper_inputs)(row)
        students = [calculator.StudentInput(s, tuple(subs)) for s, subs in sorted(subjects.items())]
        results = {
            s.student: calculator.student_result(scheme, s, absent_counts_as=cfg.absent_counts_as)
            for s in students
        }
        positions = calculator.positions(
            results.values(),
            _groups(sections, cfg.merit_scopes),
            ranking=cfg.merit_ranking,
            position_for_failed=cfg.position_for_failed,
        )
        eligibility = _eligibility(results, row)
        number = (ResultRun.objects.filter(exam=row).aggregate(n=Max("number"))["n"] or 0) + 1
        run = ResultRun.objects.create(
            institution_id=row.institution_id,
            exam=row,
            number=number,
            status=ResultRun.Status.DONE,
            draft=not final,
            scheme_version=version,
            settings=snapshot,
            input_hash=calculator.input_hash(version.definition, students, snapshot),
            started_by_id=_membership_id(actor),
            finished_at=timezone.now(),
            created_by=actor.pk,
        )
        Result.objects.bulk_create(
            Result(
                institution_id=row.institution_id,
                exam=row,
                run=run,
                student_id=sid,
                total=r.total,
                percentage=r.percentage,
                gpa=r.gpa,
                grade=r.grade[:32],
                passed=r.passed,
                eligible=eligibility[sid][0],
                positions={**positions.get(sid, {}), "_unit": str(sections.get(sid) or "")},
                subjects=_subject_rows(
                    r, {sub.subject: sub.credits for sub in subjects.get(sid, [])}
                ),
                messages=[*r.reasons, *eligibility[sid][1]],
            )
            for sid, r in results.items()
        )
        moves = [ExamStatus.MARKS_CLOSED, *([ExamStatus.SCHEDULED] if composite else [])]
        if final and row.status in moves:
            row.status = ExamStatus.PROCESSED
            row.save(update_fields=["status", "updated_at"])
        audit(
            "examinations.run.processed",
            actor=actor,
            request=request,
            target_type="examinations.exam",
            target_id=row.pk,
            metadata={"run": number, "draft": not final, "students": len(results)},
        )
    return run


def is_stale(run: ResultRun) -> bool:
    exam_kind = Exam.objects.values_list("kind", flat=True).get(pk=run.exam_id)
    if exam_kind == ExamKind.COMPOSITE:
        sources = CompositePart.objects.filter(exam_id=run.exam_id).values("source_id")
        return ResultRun.objects.filter(
            exam_id__in=sources, status="done", draft=False, created_at__gt=run.created_at
        ).exists()
    papers = Paper.objects.filter(exam_id=run.exam_id)
    return (
        papers.exclude(state=PaperState.LOCKED).exists()
        or papers.filter(locked_at__gt=run.created_at).exists()
    )


COMPARED = ("total", "gpa", "grade", "passed", "eligible")


def compare(run: ResultRun, other: ResultRun) -> list[dict[str, Any]]:
    """Students whose total, GPA, grade, pass or eligibility differ between two runs of the same
    exam."""
    if run.exam_id != other.exam_id:
        raise ValidationError({"with": "Compare runs of the same exam."})
    before = {r.student_id: r for r in Result.objects.filter(run=run)}
    after = {r.student_id: r for r in Result.objects.filter(run=other)}
    out = []
    for sid in sorted(set(before) | set(after), key=str):
        a, b = before.get(sid), after.get(sid)
        if a and b and all(getattr(a, k) == getattr(b, k) for k in COMPARED):
            continue
        out.append(
            {
                "student": sid,
                "before": {k: getattr(a, k) for k in COMPARED} if a else None,
                "after": {k: getattr(b, k) for k in COMPARED} if b else None,
            }
        )
    return out


# ------------------------------------------------------------------ CGPA and promotion
def recompute_cumulative(institution_id: Any, student_ids: Iterable[Any]) -> int:
    """CGPA per student per year and overall from the published term and final results whose
    subjects carry credits and grade points. Returns the number of rows written."""
    live = ResultRun.objects.filter(
        institution_id=institution_id,
        published_at__isnull=False,
        unpublished_at__isnull=True,
        exam__kind__in=[ExamKind.TERM, ExamKind.FINAL],
    )
    written = 0
    now = timezone.now()
    for sid in student_ids:
        rows = list(Result.objects.filter(run__in=live, student_id=sid))
        years = dict(
            Exam.objects.filter(pk__in={r.exam_id for r in rows}).values_list("pk", "year_id")
        )
        per_year: dict[Any, tuple[Decimal, Decimal, int]] = {}
        for row in rows:
            year_id = years[row.exam_id]
            credits = points = Decimal(0)
            for s in row.subjects:
                credit = Decimal(s["credits"]) if s.get("credits") else None
                if credit and s.get("point") is not None and not s.get("optional"):
                    credits += credit
                    points += credit * Decimal(s["point"])
            if credits:
                c, p, n = per_year.get(year_id, (Decimal(0), Decimal(0), 0))
                per_year[year_id] = (c + credits, p + points, n + 1)
        Cumulative.objects.filter(institution_id=institution_id, student_id=sid).delete()
        total_c = total_p = Decimal(0)
        terms = 0
        for year_id, (c, p, n) in per_year.items():
            Cumulative.objects.create(
                institution_id=institution_id,
                student_id=sid,
                year_id=year_id,
                credits=c,
                points=p,
                cgpa=(p / c).quantize(CENT),
                terms=n,
                computed_at=now,
            )
            total_c, total_p, terms = total_c + c, total_p + p, terms + n
            written += 1
        if total_c:
            Cumulative.objects.create(
                institution_id=institution_id,
                student_id=sid,
                year_id=None,
                credits=total_c,
                points=total_p,
                cgpa=(total_p / total_c).quantize(CENT),
                terms=terms,
                computed_at=now,
            )
            written += 1
    return written


def promotion_context(student: Any) -> dict[str, Any]:
    """``STUDENTS_PROMOTION_CONTEXT`` hook: the student's latest published final result of their
    current year (``exam.*``; empty when there is none)."""
    from apps.students.selectors import current_year_id

    empty: dict[str, Any] = {
        "exam.gpa": None,
        "exam.percentage": None,
        "exam.failed_subjects": None,
        "exam.passed": None,
    }
    year_id = current_year_id(student.pk)
    if year_id is None:
        return empty
    row = (
        Result.objects.filter(
            student_id=student.pk,
            exam__year_id=year_id,
            exam__kind=ExamKind.FINAL,
            run__published_at__isnull=False,
            run__unpublished_at__isnull=True,
        )
        .order_by("-run__published_at")
        .first()
    )
    if row is None:
        return empty
    return {
        "exam.gpa": float(row.gpa) if row.gpa is not None else None,
        "exam.percentage": float(row.percentage),
        "exam.failed_subjects": sum(1 for s in row.subjects if not s["passed"]),
        "exam.passed": row.passed,
    }
