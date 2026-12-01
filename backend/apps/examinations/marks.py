"""Marks entry and moderation (Phase 9 M4; ADR-084).

* **Who:** ``examinations.marks.enter`` and teaching the paper's offering (ADR-073), while the
  exam is ``marks_open`` and the sheet is ``open``. ``examinations.marks.moderate`` for the
  institution or the offering unit's campus: any sheet there, adjustments after submission
  with a reason, locking and unlocking. ``examinations.marks.view`` (or either of the above)
  reads the sheet.
* **The sheet:** the roster of the offering's unit on the exam's start date (Phase 7
  enrollments) x the components that apply to the paper's subject (a subject's component
  replaces the exam-wide one of the same code).
* **Save:** the whole change in one request with the sheet's ``version``; a stale version is
  refused (:class:`StaleSheet`, 409) and nothing changes; otherwise the version increases.
  Students outside the roster and components that do not apply are refused; the database keeps
  every mark between 0 and the component's full marks.
* **Submit** once every student has a mark or a status in every component: ``open ->
  submitted``. If the institution names a published workflow (``examinations.marks_workflow``)
  it starts here, and locking waits until it has finished.
* **Moderate:** a moderator's save after submission needs a reason and makes the sheet
  ``moderated``. **Lock:** ``submitted | moderated -> locked``. **Unlock** (moderate, reason,
  MFA and step-up at the API): ``locked -> moderated``; a later run sees the change (M5).

Audit events carry ids, codes and old -> new values, never names or remarks.
"""

from __future__ import annotations

import csv
import io
from decimal import Decimal, InvalidOperation
from typing import Any

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import HttpRequest
from django.utils import timezone
from rest_framework import status as http

from apps.audit.services import record as audit
from apps.core.exceptions import ProblemError
from apps.core.spreadsheets import csv_text
from apps.core.tenancy import require_tenant
from apps.examinations.config import config_for
from apps.examinations.models import (
    Exam,
    ExamComponent,
    ExamStatus,
    Mark,
    MarkStatus,
    Paper,
    PaperState,
)
from apps.rbac.engine import ScopeTarget, has_perm

ENTER = "examinations.marks.enter"
VIEW = "examinations.marks.view"
MODERATE = "examinations.marks.moderate"
MAX_REASON = 300
MAX_IMPORT_ROWS = 2000


class StaleSheet(ProblemError):  # noqa: N818 - a Problem Details response, like identity.errors
    status_code = http.HTTP_409_CONFLICT
    problem_code = "stale_sheet"
    title = "The marks sheet changed"
    default_detail = "Someone saved this marks sheet after you opened it. Reload and try again."


# ------------------------------------------------------------------ who may do what
def _unit_campus(paper: Paper) -> Any:
    from apps.academics.models import Offering

    return Offering.objects.filter(pk=paper.offering_id).values_list("unit__campus_id", flat=True)[
        0
    ]


def _holds(actor: Any, code: str, paper: Paper) -> bool:
    tenant = require_tenant().id
    targets = [ScopeTarget(tenant, paper.institution_id)]
    campus = _unit_campus(paper)
    if campus is not None:
        targets.append(ScopeTarget(tenant, paper.institution_id, campus))
    return any(has_perm(actor, code, target=t, use_cache=False) for t in targets)


def teaches(actor: Any, paper: Paper) -> bool:
    from apps.academics.models import OfferingTeacher
    from apps.students.selectors import memberships

    return OfferingTeacher.objects.filter(
        offering_id=paper.offering_id, membership_id__in=memberships(actor)
    ).exists()


def can_moderate(actor: Any, paper: Paper) -> bool:
    return _holds(actor, MODERATE, paper)


def can_enter(actor: Any, paper: Paper, exam: Exam) -> bool:
    return (
        exam.status == ExamStatus.MARKS_OPEN
        and paper.state == PaperState.OPEN
        and _holds(actor, ENTER, paper)
        and teaches(actor, paper)
    )


def can_view(actor: Any, paper: Paper) -> bool:
    return (
        _holds(actor, VIEW, paper)
        or can_moderate(actor, paper)
        or (_holds(actor, ENTER, paper) and teaches(actor, paper))
    )


# ------------------------------------------------------------------ the sheet
def components_for(paper: Paper) -> list[ExamComponent]:
    """The components that apply to the paper's subject, in order."""
    from apps.academics.models import Offering

    subject = Offering.objects.filter(pk=paper.offering_id).values_list("subject_id", flat=True)[0]
    rows = list(ExamComponent.objects.filter(exam_id=paper.exam_id).order_by("order", "code"))
    overridden = {c.code for c in rows if c.subject_id == subject}
    return [
        c
        for c in rows
        if c.subject_id == subject or (c.subject_id is None and c.code not in overridden)
    ]


def roster(paper: Paper, exam: Exam) -> list[dict[str, Any]]:
    from apps.academics.models import Offering
    from apps.students.selectors import unit_roster

    offering = Offering.objects.get(pk=paper.offering_id)
    return unit_roster({offering.unit_id}, offering.year_id, exam.start_date)


def sheet(paper: Paper, exam: Exam) -> dict[str, Any]:
    components = components_for(paper)
    marks = {(m.student_id, m.component_id): m for m in Mark.objects.filter(paper_id=paper.pk)}
    rows = []
    for student in roster(paper, exam):
        cells = []
        for c in components:
            mark = marks.get((student["student_id"], c.pk))
            cells.append(
                {
                    "component": c.pk,
                    "marks": mark.marks if mark else None,
                    "status": mark.status if mark else None,
                    "remark": mark.remark if mark else "",
                }
            )
        rows.append({**student, "cells": cells})
    return {"components": components, "rows": rows}


# ------------------------------------------------------------------ writes
def _audit(action: str, actor: Any, request: HttpRequest | None, paper: Paper, **meta: Any) -> None:
    audit(action, actor=actor, request=request, target_type="examinations.paper",
          target_id=paper.pk, metadata=meta)  # fmt: skip


def _reason(reason: Any, *, required: bool) -> str:
    text = str(reason or "").strip()
    if required and not text:
        raise ValidationError({"reason": "Give a reason for this change."})
    if len(text) > MAX_REASON:
        raise ValidationError({"reason": f"At most {MAX_REASON} characters."})
    return text


def _membership_id(actor: Any) -> Any:
    from apps.students.selectors import memberships

    found = memberships(actor)
    return found[0] if found else None


def _locked(paper: Paper, version: int | None) -> tuple[Paper, Exam]:
    row = Paper.objects.select_for_update().get(pk=paper.pk)
    if version is not None and row.version != version:
        raise StaleSheet()
    return row, Exam.objects.get(pk=row.exam_id)


Entry = tuple[Any, ExamComponent, Decimal | None, str, str]


def _clean_entry(
    raw: dict[str, Any], students: set[Any], components: dict[Any, ExamComponent]
) -> Entry:
    student, component = raw["student"], components.get(raw["component"])
    if student not in students:
        raise ValidationError({"entries": "A student is not on this paper's roster."})
    if component is None:
        raise ValidationError({"entries": "A component does not apply to this paper."})
    status = raw.get("status") or MarkStatus.PRESENT
    if status not in MarkStatus.values:
        raise ValidationError({"entries": f"Unknown status {status!r}."})
    marks = raw.get("marks")
    if status == MarkStatus.PRESENT:
        if marks is None:
            raise ValidationError({"entries": "A present student needs marks."})
        marks = Decimal(marks)
        if not Decimal(0) <= marks <= component.full_marks:
            raise ValidationError(
                {"entries": f"Marks must be between 0 and {component.full_marks}."}
            )
    else:
        marks = None
    return student, component, marks, status, str(raw.get("remark") or "")[:160]


@transaction.atomic
def save(
    *, actor: Any, paper: Paper, version: int, entries: list[dict[str, Any]], reason: str = "",
    request: HttpRequest | None = None,
) -> Paper:  # fmt: skip
    row, exam = _locked(paper, version)
    if row.state == PaperState.LOCKED:
        raise ValidationError({"state": "This sheet is locked; unlock it first."})
    entering = can_enter(actor, row, exam)
    moderating = not entering and can_moderate(actor, row)
    if not entering and not moderating:
        raise PermissionDenied("You can't enter marks on this sheet.")
    # Moderators also correct marks after processing (an appeal: unlock, correct, lock,
    # process run n+1, publish it); subject teachers only while marks entry is open.
    open_states: tuple[str, ...] = (ExamStatus.MARKS_OPEN, ExamStatus.MARKS_CLOSED)
    if moderating:
        open_states = (*open_states, ExamStatus.PROCESSED, ExamStatus.PUBLISHED)
    if exam.status not in open_states:
        raise ValidationError({"state": "Marks entry is not open for this exam."})
    after_submit = row.state != PaperState.OPEN
    text = _reason(reason, required=after_submit)
    components = {c.pk: c for c in components_for(row)}
    students = {s["student_id"] for s in roster(row, exam)}
    existing = {(m.student_id, m.component_id): m for m in Mark.objects.filter(paper_id=row.pk)}
    changes: list[str] = []
    for raw in entries:
        student, component, marks, status, remark = _clean_entry(raw, students, components)
        current = existing.get((student, component.pk))
        if current is None:
            Mark.objects.create(
                institution_id=row.institution_id, exam_id=row.exam_id, paper=row,
                student_id=student, component=component, full_marks=component.full_marks,
                marks=marks, status=status, remark=remark, created_by=actor.pk,
            )  # fmt: skip
            changes.append(f"{student}:{component.code}:>{marks if marks is not None else status}")
        elif (current.marks, current.status, current.remark) != (marks, status, remark):
            old = current.marks if current.marks is not None else current.status
            new = marks if marks is not None else status
            current.marks, current.status, current.remark = marks, status, remark
            current.updated_by = actor.pk
            current.save(update_fields=["marks", "status", "remark", "updated_by", "updated_at"])
            changes.append(f"{student}:{component.code}:{old}>{new}")
    row.version += 1
    fields = ["version", "updated_at"]
    if row.entered_by_id is None and entering:
        row.entered_by_id = _membership_id(actor)
        fields.append("entered_by")
    if moderating and after_submit and changes:
        row.state = PaperState.MODERATED
        fields.append("state")
    row.save(update_fields=fields)
    _audit("examinations.marks.saved", actor, request, row, changes=changes[:50],
           changed=len(changes), moderated=moderating, reason_given=bool(text))  # fmt: skip
    return row


def _complete(row: Paper, exam: Exam) -> bool:
    components = components_for(row)
    students = roster(row, exam)
    have = Mark.objects.filter(paper_id=row.pk, component__in=components).count()
    return have == len(components) * len(students) and bool(students)


@transaction.atomic
def submit(*, actor: Any, paper: Paper, version: int, request: HttpRequest | None = None) -> Paper:
    row, exam = _locked(paper, version)
    if not (can_enter(actor, row, exam) or can_moderate(actor, row)):
        raise PermissionDenied("You can't submit this sheet.")
    if row.state != PaperState.OPEN:
        raise ValidationError({"state": "This sheet is already submitted."})
    if not _complete(row, exam):
        raise ValidationError({"entries": "Every student needs a mark or a status everywhere."})
    row.state, row.submitted_at, row.version = PaperState.SUBMITTED, timezone.now(), row.version + 1
    fields = ["state", "submitted_at", "version", "updated_at"]
    key = config_for(row.institution_id).marks_workflow
    if key:
        from apps.customization import workflows

        instance = workflows.start(
            actor=actor, key=key, subject_id=row.pk, context={},
            target=ScopeTarget(require_tenant().id, row.institution_id, _unit_campus(row)),
            request=request,
        )  # fmt: skip
        row.workflow_instance_id = instance.pk
        fields.append("workflow_instance_id")
    row.save(update_fields=fields)
    _audit("examinations.marks.submitted", actor, request, row, workflow=bool(key))
    return row


def _workflow_finished(row: Paper) -> bool:
    from apps.customization.models import WorkflowInstance

    if row.workflow_instance_id is None:
        return True
    return WorkflowInstance.objects.filter(
        pk=row.workflow_instance_id, finished_at__isnull=False
    ).exists()


@transaction.atomic
def lock(*, actor: Any, paper: Paper, version: int, request: HttpRequest | None = None) -> Paper:
    row, _ = _locked(paper, version)
    if not can_moderate(actor, row):
        raise PermissionDenied("You can't lock this sheet.")
    if row.state not in (PaperState.SUBMITTED, PaperState.MODERATED):
        raise ValidationError({"state": "Only a submitted sheet can be locked."})
    if not _workflow_finished(row):
        raise ValidationError({"state": "Finish the moderation workflow first."})
    row.state, row.locked_at = PaperState.LOCKED, timezone.now()
    row.locked_by_id, row.version = _membership_id(actor), row.version + 1
    row.save(update_fields=["state", "locked_at", "locked_by", "version", "updated_at"])
    _audit("examinations.marks.locked", actor, request, row)
    return row


@transaction.atomic
def unlock(*, actor: Any, paper: Paper, reason: str, request: HttpRequest | None = None) -> Paper:
    row, _ = _locked(paper, None)
    if not can_moderate(actor, row):
        raise PermissionDenied("You can't unlock this sheet.")
    if row.state != PaperState.LOCKED:
        raise ValidationError({"state": "This sheet is not locked."})
    _reason(reason, required=True)
    # locked_at stays: it records when the sheet was last locked; runs compare it (M5).
    row.state, row.version = PaperState.MODERATED, row.version + 1
    row.save(update_fields=["state", "version", "updated_at"])
    _audit("examinations.marks.unlocked", actor, request, row, reason_given=True)
    return row


# ------------------------------------------------------------------ CSV
def export_csv(paper: Paper, exam: Exam) -> str:
    """``number, roll, name`` and one column per component code (marks, or the status word for
    a student who did not sit). Formula-safe (``apps.core.spreadsheets``)."""
    data = sheet(paper, exam)
    codes = [c.code for c in data["components"]]
    rows = []
    for r in data["rows"]:
        cells = [
            (c["marks"] if c["marks"] is not None else (c["status"] or "")) for c in r["cells"]
        ]
        rows.append([r["number"], r["roll_number"], r["name"], *cells])
    return csv_text(["number", "roll", "name", *codes], rows)


def parse_csv(paper: Paper, exam: Exam, text: str) -> list[dict[str, Any]]:
    """Entries for :func:`save` from a CSV with the export's columns (``number`` identifies the
    student; other component columns hold marks or a status word; empty cells are skipped).
    Every problem is reported with its line number."""
    components = {c.code: c for c in components_for(paper)}
    by_number = {s["number"]: s["student_id"] for s in roster(paper, exam)}
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames or "number" not in reader.fieldnames:
        raise ValidationError({"file": "The first row must name the columns, with 'number'."})
    unknown = [f for f in reader.fieldnames if f not in components and f not in
               ("number", "roll", "name")]  # fmt: skip
    if unknown:
        raise ValidationError({"file": f"Unknown columns: {', '.join(unknown[:10])}."})
    entries: list[dict[str, Any]] = []
    errors: list[str] = []
    for line, row in enumerate(reader, start=2):
        if line > MAX_IMPORT_ROWS + 1:
            raise ValidationError({"file": f"At most {MAX_IMPORT_ROWS} rows."})
        student = by_number.get((row.get("number") or "").strip().lstrip("'"))
        if student is None:
            errors.append(f"line {line}: unknown student number")
            continue
        for code, component in components.items():
            value = (row.get(code) or "").strip()
            if not value:
                continue
            if value.lower() in (MarkStatus.ABSENT, MarkStatus.EXEMPT, MarkStatus.MALPRACTICE):
                entries.append({"student": student, "component": component.pk,
                                "status": value.lower(), "marks": None})  # fmt: skip
                continue
            try:
                marks = Decimal(value)
            except InvalidOperation:
                errors.append(f"line {line}: {code} is not a number")
                continue
            entries.append({"student": student, "component": component.pk, "marks": marks,
                            "status": MarkStatus.PRESENT})  # fmt: skip
    if errors:
        raise ValidationError({"file": errors[:50]})
    return entries
