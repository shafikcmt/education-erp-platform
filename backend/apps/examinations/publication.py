"""Publishing results and the family view (Phase 9 M6; ADR-085, plan §7).

* **Publish** (``examinations.result.publish``; MFA and a fresh step-up at the API) one finished
  run that is neither a draft nor stale. An earlier live publication of the same exam is
  superseded (it keeps its rows; ``unpublish_reason`` says why). The exam becomes ``published``.
  On the exam's **first** publication, students with a login and guardians who receive notices
  get one in-app notice each (and, after the commit, an email when
  ``examinations.notify_email`` is on); later re-publications after an appeal do not notify again.
* **Unpublish** with a reason: the rows stay, the portal hides the result, the exam returns to
  ``processed``.
* CGPA (``processing.recompute_cumulative``) is recomputed for the run's students both times.
* **Portal:** one's own or one's children's published results only (the Phase 7 relation);
  anything else is ``None`` (the view answers 404). Positions are shown only when
  ``examinations.show_position_on_card`` is on.
"""

from __future__ import annotations

from typing import Any

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import HttpRequest
from django.utils import timezone

from apps.audit.services import record as audit
from apps.core.tenancy import require_tenant
from apps.examinations import documents, processing
from apps.examinations.config import config_for
from apps.examinations.models import Cumulative, Exam, ExamStatus, Result, ResultRun
from apps.rbac.engine import ScopeTarget, has_perm

PUBLISH = "examinations.result.publish"
MAX_REASON = 300


def _require(actor: Any, institution_id: Any) -> None:
    target = ScopeTarget(require_tenant().id, institution_id)
    if not has_perm(actor, PUBLISH, target=target, use_cache=False):
        raise PermissionDenied(PUBLISH)


def _membership_id(actor: Any) -> Any:
    from apps.students.selectors import memberships

    found = memberships(actor)
    return found[0] if found else None


def _recipients(student_ids: list[Any]) -> list[Any]:
    from apps.students.models import Student
    from apps.students.selectors import notice_memberships

    own = Student.objects.filter(pk__in=student_ids, membership_id__isnull=False).values_list(
        "membership_id", flat=True
    )
    guardians = [m for ms in notice_memberships(student_ids).values() for m in ms]
    return sorted(set(own) | set(guardians), key=str)


def _notify(recipients: list[Any], exam_name: str, email: bool) -> None:
    from apps.notifications_core.services import notify

    if recipients:
        notify(
            recipients,
            kind="examinations.result",
            title=f"Results published: {exam_name}",
            link="/portal",
            email=email,
        )


def publish(*, actor: Any, run: ResultRun, request: HttpRequest | None = None) -> ResultRun:
    _require(actor, run.institution_id)
    with transaction.atomic():
        exam = Exam.objects.select_for_update().get(pk=run.exam_id)
        row = ResultRun.objects.select_for_update().get(pk=run.pk)
        if row.status != ResultRun.Status.DONE or row.draft:
            raise ValidationError({"run": "Only a finished, final run can be published."})
        if row.published_at is not None and row.unpublished_at is None:
            raise ValidationError({"run": "This run is already published."})
        if processing.is_stale(row):
            raise ValidationError({"run": "Marks changed after this run; process again first."})
        first = not ResultRun.objects.filter(exam=exam, published_at__isnull=False).exists()
        now = timezone.now()
        for earlier in ResultRun.objects.filter(
            exam=exam, published_at__isnull=False, unpublished_at__isnull=True
        ):
            documents.withdraw_published(earlier)
        ResultRun.objects.filter(
            exam=exam, published_at__isnull=False, unpublished_at__isnull=True
        ).update(unpublished_at=now, unpublish_reason=f"Superseded by run {row.number}")
        row.published_at, row.published_by_id = now, _membership_id(actor)
        row.unpublished_at, row.unpublish_reason = None, ""
        row.save(
            update_fields=[
                "published_at",
                "published_by",
                "unpublished_at",
                "unpublish_reason",
                "updated_at",
            ]
        )
        exam.status = ExamStatus.PUBLISHED
        exam.save(update_fields=["status", "updated_at"])
        students = list(Result.objects.filter(run=row).values_list("student_id", flat=True))
        processing.recompute_cumulative(exam.institution_id, students)
        recipients = _recipients(students) if first else []
        # Inside the transaction: an ``on_commit`` callback has no tenant transaction, so its
        # queries are refused. ``notify`` itself defers the emails to after the commit.
        _notify(recipients, exam.name, config_for(exam.institution_id).notify_email)
        audit(
            "examinations.run.published",
            actor=actor,
            request=request,
            target_type="examinations.exam",
            target_id=exam.pk,
            metadata={"run": row.number, "notified": len(recipients)},
        )
    return row


def unpublish(
    *, actor: Any, run: ResultRun, reason: str, request: HttpRequest | None = None
) -> ResultRun:
    _require(actor, run.institution_id)
    text = str(reason or "").strip()
    if not text:
        raise ValidationError({"reason": "Give a reason for unpublishing."})
    if len(text) > MAX_REASON:
        raise ValidationError({"reason": f"At most {MAX_REASON} characters."})
    with transaction.atomic():
        exam = Exam.objects.select_for_update().get(pk=run.exam_id)
        row = ResultRun.objects.select_for_update().get(pk=run.pk)
        if row.published_at is None or row.unpublished_at is not None:
            raise ValidationError({"run": "This run is not published."})
        row.unpublished_at, row.unpublish_reason = timezone.now(), text
        documents.withdraw_published(row)
        row.save(update_fields=["unpublished_at", "unpublish_reason", "updated_at"])
        exam.status = ExamStatus.PROCESSED
        exam.save(update_fields=["status", "updated_at"])
        students = list(Result.objects.filter(run=row).values_list("student_id", flat=True))
        processing.recompute_cumulative(exam.institution_id, students)
        audit(
            "examinations.run.unpublished",
            actor=actor,
            request=request,
            target_type="examinations.exam",
            target_id=exam.pk,
            metadata={"run": row.number, "reason_given": True},
        )
    return row


# ------------------------------------------------------------------ the family view
def published_results(actor: Any, student_id: Any) -> dict[str, Any] | None:
    """The student's published results (newest first) and CGPA, for the student themself or
    their guardians; ``None`` for anyone else."""
    from apps.academics.models import Subject
    from apps.students.selectors import relation_to

    if not relation_to(actor, student_id):
        return None
    rows = list(
        Result.objects.filter(
            student_id=student_id,
            run__published_at__isnull=False,
            run__unpublished_at__isnull=True,
        ).order_by("-run__published_at")
    )
    subject_ids = {s["subject"] for r in rows for s in r.subjects}
    names = dict(Subject.objects.filter(pk__in=subject_ids).values_list("pk", "name"))
    exams = {e.pk: e for e in Exam.objects.filter(pk__in={r.exam_id for r in rows})}
    runs = {r.pk: r for r in ResultRun.objects.filter(pk__in={r.run_id for r in rows})}
    out = []
    for row in rows:
        exam, run = exams[row.exam_id], runs[row.run_id]
        show = config_for(exam.institution_id).show_position_on_card
        out.append(
            {
                "exam": exam.pk,
                "exam_name": exam.name,
                "exam_kind": exam.kind,
                "published_at": run.published_at,
                "total": row.total,
                "percentage": row.percentage,
                "gpa": row.gpa,
                "grade": row.grade,
                "passed": row.passed,
                "positions": {
                    k: v for k, v in row.positions.items() if show and not k.startswith("_")
                },
                "subjects": [
                    {**s, "name": names.get(_uuid(s["subject"]), "")} for s in row.subjects
                ],
            }
        )
    overall = Cumulative.objects.filter(student_id=student_id, year__isnull=True).first()
    return {
        "student": student_id,
        "results": out,
        "cgpa": overall.cgpa if overall else None,
        "credits": overall.credits if overall else None,
    }


def _uuid(value: str) -> Any:
    import uuid

    try:
        return uuid.UUID(value)
    except ValueError:
        return None
