"""Grading schemes and exam setup (Phase 9 M3; ADR-083).

* **Schemes:** an institution adopts its preset's starting schemes as editable copies
  (``examinations.starting_schemes``), or creates its own. Each change is a **new version**,
  validated by :func:`apps.examinations.calculator.parse_scheme`. A version is frozen when an
  exam leaves draft with it, after which the database refuses any change.
* **Exams:** created in draft with the scheme's current version, the units they cover and their
  dates inside the academic year (and term). While in draft or scheduled their components and
  papers can change; leaving draft needs components and papers (a composite exam needs parts
  whose weights sum to 100) and freezes the scheme version.
* **Transitions** (M3): ``draft -> scheduled -> marks_open <-> marks_closed``, and back to draft
  only while no marks exist. ``processed`` and ``published`` belong to the result runs (M5-M6).

Management needs ``examinations.scheme.manage`` / ``examinations.exam.manage`` granted for the
institution itself (an exam spans the institution; a campus-scoped grant only views). Every
change is audited with ids, codes and counts.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Sequence
from decimal import Decimal
from typing import Any

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import HttpRequest
from django.utils import timezone

from apps.audit.services import record as audit
from apps.core.tenancy import require_tenant
from apps.examinations.calculator import SchemeError, parse_scheme
from apps.examinations.models import (
    CompositePart,
    Exam,
    ExamComponent,
    ExamKind,
    ExamStatus,
    ExamUnit,
    GradingScheme,
    GradingSchemeVersion,
    Mark,
    Paper,
)
from apps.rbac.engine import ScopeTarget, has_perm

SCHEME_MANAGE = "examinations.scheme.manage"
EXAM_MANAGE = "examinations.exam.manage"
MAX_COMPONENTS = 12
EDITABLE = (ExamStatus.DRAFT, ExamStatus.SCHEDULED)
TRANSITIONS: dict[str, set[str]] = {
    ExamStatus.DRAFT: {ExamStatus.SCHEDULED},
    ExamStatus.SCHEDULED: {ExamStatus.MARKS_OPEN, ExamStatus.DRAFT},
    ExamStatus.MARKS_OPEN: {ExamStatus.MARKS_CLOSED},
    ExamStatus.MARKS_CLOSED: {ExamStatus.MARKS_OPEN},
}
COMPOSITE_TRANSITIONS: dict[str, set[str]] = {
    ExamStatus.DRAFT: {ExamStatus.SCHEDULED},
    ExamStatus.SCHEDULED: {ExamStatus.DRAFT},
}


# ------------------------------------------------------------------ helpers
def _require(actor: Any, code: str, institution_id: Any) -> None:
    target = ScopeTarget(require_tenant().id, institution_id)
    if not has_perm(actor, code, target=target, use_cache=False):
        raise PermissionDenied(code)


def _audit(
    action: str, actor: Any, request: HttpRequest | None, target: str, pk: Any, **meta: Any
) -> None:
    audit(
        action,
        actor=actor,
        request=request,
        target_type=f"examinations.{target}",
        target_id=pk,
        metadata=meta,
    )


def _validate(kind: str, definition: Any) -> None:
    try:
        parse_scheme(kind, definition)
    except SchemeError as exc:
        raise ValidationError({"definition": exc.errors}) from exc


def _name_i18n(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    return {str(k)[:8]: str(v)[:160] for k, v in raw.items() if v}


# ------------------------------------------------------------------ schemes
@transaction.atomic
def create_scheme(
    *,
    actor: Any,
    institution: Any,
    code: str,
    name: str,
    kind: str,
    definition: Any,
    name_i18n: Any = None,
    request: HttpRequest | None = None,
) -> GradingScheme:
    _require(actor, SCHEME_MANAGE, institution.pk)
    _validate(kind, definition)
    if GradingScheme.objects.filter(institution_id=institution.pk, code=code).exists():
        raise ValidationError({"code": "A scheme with this code exists."})
    scheme = GradingScheme.objects.create(
        institution_id=institution.pk,
        code=code,
        name=name[:160],
        name_i18n=_name_i18n(name_i18n),
        kind=kind,
        current_version=1,
    )
    GradingSchemeVersion.objects.create(
        institution_id=institution.pk, scheme=scheme, number=1, definition=definition
    )
    _audit("examinations.scheme.created", actor, request, "scheme", scheme.pk, ref=code, kind=kind)
    return scheme


@transaction.atomic
def add_version(
    *, actor: Any, scheme: GradingScheme, definition: Any, request: HttpRequest | None = None
) -> GradingSchemeVersion:
    """A new current version; earlier versions (and the exams pinned to them) are untouched."""
    _require(actor, SCHEME_MANAGE, scheme.institution_id)
    _validate(scheme.kind, definition)
    locked = GradingScheme.objects.select_for_update().get(pk=scheme.pk)
    if locked.archived_at is not None:
        raise ValidationError({"scheme": "This scheme is archived."})
    number = locked.current_version + 1
    version = GradingSchemeVersion.objects.create(
        institution_id=locked.institution_id, scheme=locked, number=number, definition=definition
    )
    GradingScheme.objects.filter(pk=locked.pk).update(
        current_version=number, updated_at=timezone.now()
    )
    _audit("examinations.scheme.versioned", actor, request, "scheme", locked.pk, version=number)
    return version


def adopt_starting_schemes(
    *, actor: Any, institution: Any, request: HttpRequest | None = None
) -> list[GradingScheme]:
    """Copy the institution's starting schemes (preset v4 or a tenant/institution setting) that
    it does not have yet. Returns the schemes created; running it again creates nothing."""
    from apps.customization.resolver import effective_config
    from apps.customization.scopes import ConfigScope

    _require(actor, SCHEME_MANAGE, institution.pk)
    starting = (
        effective_config(ConfigScope(institution.pk, None)).get("examinations.starting_schemes")
        or []
    )
    created: list[GradingScheme] = []
    with transaction.atomic():
        have = set(
            GradingScheme.objects.filter(institution_id=institution.pk).values_list(
                "code", flat=True
            )
        )
        for raw in starting:
            if raw["code"] in have:
                continue
            names = _name_i18n(raw.get("name"))
            created.append(
                create_scheme(
                    actor=actor,
                    institution=institution,
                    code=raw["code"],
                    name=names.get("en") or raw["code"],
                    name_i18n=names,
                    kind=raw["kind"],
                    definition=raw["definition"],
                    request=request,
                )
            )
        _audit(
            "examinations.scheme.adopted",
            actor,
            request,
            "institution",
            institution.pk,
            count=len(created),
        )
    return created


# ------------------------------------------------------------------ exams
def _check_dates(year: Any, term: Any, start: dt.date, end: dt.date | None) -> None:
    if end is not None and end < start:
        raise ValidationError({"end_date": "The exam can't end before it starts."})
    span = term or year
    last = end or start
    if start < span.start_date or last > span.end_date:
        raise ValidationError({"start_date": "The exam must fall inside its year or term."})


def _check_units(institution_id: Any, units: Sequence[Any]) -> None:
    if not units:
        raise ValidationError({"units": "Choose at least one class, section or batch."})
    if any(u.institution_id != institution_id for u in units):
        raise ValidationError({"units": "Every unit must belong to the institution."})


def _current_version(scheme: GradingScheme) -> GradingSchemeVersion:
    if scheme.archived_at is not None:
        raise ValidationError({"scheme": "This scheme is archived."})
    return GradingSchemeVersion.objects.get(scheme=scheme, number=scheme.current_version)


@transaction.atomic
def create_exam(
    *,
    actor: Any,
    institution: Any,
    year: Any,
    code: str,
    name: str,
    kind: str,
    start_date: dt.date,
    units: Sequence[Any],
    scheme: GradingScheme | None = None,
    term: Any = None,
    end_date: dt.date | None = None,
    name_i18n: Any = None,
    request: HttpRequest | None = None,
) -> Exam:
    from apps.academics.models import AcademicYear

    _require(actor, EXAM_MANAGE, institution.pk)
    if year.institution_id != institution.pk or year.status == AcademicYear.Status.CLOSED:
        raise ValidationError({"year": "Choose an open academic year of the institution."})
    if term is not None and term.year_id != year.pk:
        raise ValidationError({"term": "The term must belong to the year."})
    if scheme is not None and scheme.institution_id != institution.pk:
        raise ValidationError({"scheme": "Choose a scheme of the institution."})
    _check_dates(year, term, start_date, end_date)
    _check_units(institution.pk, units)
    if Exam.objects.filter(institution_id=institution.pk, year=year, code=code).exists():
        raise ValidationError({"code": "An exam with this code exists in the year."})
    exam = Exam.objects.create(
        institution_id=institution.pk,
        year=year,
        term=term,
        code=code,
        name=name[:160],
        name_i18n=_name_i18n(name_i18n),
        kind=kind,
        scheme_version=_current_version(scheme) if scheme else None,
        start_date=start_date,
        end_date=end_date,
    )
    ExamUnit.objects.bulk_create(
        ExamUnit(institution_id=institution.pk, exam=exam, unit=u) for u in units
    )
    _audit(
        "examinations.exam.created",
        actor,
        request,
        "exam",
        exam.pk,
        ref=code,
        kind=kind,
        units=len(units),
    )
    return exam


def _locked_exam(exam: Exam) -> Exam:
    return (
        Exam.objects.select_for_update(of=("self",)).select_related("year", "term").get(pk=exam.pk)
    )


def _editable(exam: Exam) -> None:
    if exam.status not in EDITABLE:
        raise ValidationError({"status": "The exam can no longer be changed."})


@transaction.atomic
def update_exam(
    *, actor: Any, exam: Exam, request: HttpRequest | None = None, **changes: Any
) -> Exam:
    """Name, dates, units and (in draft only) the scheme."""
    _require(actor, EXAM_MANAGE, exam.institution_id)
    row = _locked_exam(exam)
    _editable(row)
    fields: list[str] = []
    for key in ("name", "name_i18n", "start_date", "end_date"):
        if key in changes:
            value = changes[key]
            setattr(row, key, _name_i18n(value) if key == "name_i18n" else value)
            fields.append(key)
    if "scheme" in changes:
        if row.status != ExamStatus.DRAFT:
            raise ValidationError({"scheme": "The scheme can change only in draft."})
        scheme = changes["scheme"]
        if scheme.institution_id != row.institution_id:
            raise ValidationError({"scheme": "Choose a scheme of the institution."})
        row.scheme_version = _current_version(scheme)
        fields.append("scheme_version")
    _check_dates(row.year, row.term, row.start_date, row.end_date)
    if "units" in changes:
        _check_units(row.institution_id, changes["units"])
        ExamUnit.objects.filter(exam=row).delete()
        ExamUnit.objects.bulk_create(
            ExamUnit(institution_id=row.institution_id, exam=row, unit=u) for u in changes["units"]
        )
        fields.append("units")
    if fields:
        row.save(update_fields=[f for f in fields if f != "units"] + ["updated_at"])
        _audit("examinations.exam.updated", actor, request, "exam", row.pk, fields=fields)
    return row


@transaction.atomic
def set_components(
    *,
    actor: Any,
    exam: Exam,
    components: Iterable[dict[str, Any]],
    request: HttpRequest | None = None,
) -> list[ExamComponent]:
    """Replace the exam's components (exam-wide, or a subject's override of the same code)."""
    _require(actor, EXAM_MANAGE, exam.institution_id)
    row = _locked_exam(exam)
    _editable(row)
    if row.kind == ExamKind.COMPOSITE:
        raise ValidationError({"components": "A composite exam has parts, not components."})
    if Mark.objects.filter(exam=row).exists():
        raise ValidationError({"components": "Marks exist; components can't be replaced."})
    rows = list(components)
    if not rows or len(rows) > MAX_COMPONENTS:
        raise ValidationError({"components": f"Between 1 and {MAX_COMPONENTS} components."})
    for c in rows:
        subject = c.get("subject")
        if subject is not None and subject.institution_id != row.institution_id:
            raise ValidationError({"components": "Subjects must belong to the institution."})
    keys = [(c.get("subject") and c["subject"].pk, c["code"]) for c in rows]
    if len(set(keys)) != len(keys):
        raise ValidationError({"components": "A code appears twice for the same subject."})
    if not any(c.get("subject") is None for c in rows):
        raise ValidationError({"components": "At least one exam-wide component is needed."})
    ExamComponent.objects.filter(exam=row).delete()
    created = ExamComponent.objects.bulk_create(
        ExamComponent(
            institution_id=row.institution_id,
            exam=row,
            subject=c.get("subject"),
            code=c["code"],
            name=c["name"][:80],
            name_i18n=_name_i18n(c.get("name_i18n")),
            full_marks=c["full_marks"],
            pass_marks=c.get("pass_marks"),
            weight=c.get("weight") or Decimal(1),
            order=c.get("order", i),
        )
        for i, c in enumerate(rows)
    )
    _audit("examinations.exam.components_set", actor, request, "exam", row.pk, count=len(created))
    return created


def offerings_for(exam: Exam) -> Any:
    """Offerings of the exam's year (and term) in the units it covers (and the units below)."""
    from apps.academics.models import Offering
    from apps.students.selectors import units_below

    units = units_below(set(ExamUnit.objects.filter(exam=exam).values_list("unit_id", flat=True)))
    rows = Offering.objects.filter(
        institution_id=exam.institution_id, year_id=exam.year_id, unit_id__in=units
    )
    if exam.term_id:
        rows = rows.filter(term_id__in=[exam.term_id, None])
    return rows


@transaction.atomic
def add_papers(
    *,
    actor: Any,
    exam: Exam,
    offerings: Sequence[Any] | None = None,
    request: HttpRequest | None = None,
) -> list[Paper]:
    """A paper per offering (all the exam's offerings when none are given); existing papers are
    kept. Returns the papers created."""
    _require(actor, EXAM_MANAGE, exam.institution_id)
    row = _locked_exam(exam)
    _editable(row)
    if row.kind == ExamKind.COMPOSITE:
        raise ValidationError({"offerings": "A composite exam has no papers."})
    allowed = {o.pk: o for o in offerings_for(row)}
    chosen = list(allowed.values()) if offerings is None else list(offerings)
    if any(o.pk not in allowed for o in chosen):
        raise ValidationError({"offerings": "Every offering must be in the exam's units and year."})
    have = set(Paper.objects.filter(exam=row).values_list("offering_id", flat=True))
    created = Paper.objects.bulk_create(
        Paper(institution_id=row.institution_id, exam=row, offering_id=o.pk)
        for o in chosen
        if o.pk not in have
    )
    _audit("examinations.exam.papers_added", actor, request, "exam", row.pk, count=len(created))
    return created


@transaction.atomic
def schedule_paper(
    *,
    actor: Any,
    paper: Paper,
    date: dt.date | None,
    start_time: dt.time | None = None,
    duration_minutes: int | None = None,
    room_ref: Any = None,
    request: HttpRequest | None = None,
) -> Paper:
    _require(actor, EXAM_MANAGE, paper.institution_id)
    row = Paper.objects.select_for_update().get(pk=paper.pk)
    exam = Exam.objects.select_related("year", "term").get(pk=row.exam_id)
    if exam.status not in (*EDITABLE, ExamStatus.MARKS_OPEN):
        raise ValidationError({"date": "The exam's schedule can no longer change."})
    if date is not None:
        _check_dates(exam.year, exam.term, date, None)
    row.date, row.start_time = date, start_time
    row.duration_minutes, row.room_ref = duration_minutes, room_ref
    row.save(update_fields=["date", "start_time", "duration_minutes", "room_ref", "updated_at"])
    _audit(
        "examinations.paper.scheduled",
        actor,
        request,
        "paper",
        row.pk,
        date=date.isoformat() if date else "",
    )
    return row


@transaction.atomic
def set_parts(
    *,
    actor: Any,
    exam: Exam,
    parts: Sequence[tuple[Exam, Decimal]],
    request: HttpRequest | None = None,
) -> list[CompositePart]:
    """Replace a composite exam's source exams; weights must sum to 100."""
    _require(actor, EXAM_MANAGE, exam.institution_id)
    row = _locked_exam(exam)
    if row.kind != ExamKind.COMPOSITE or row.status != ExamStatus.DRAFT:
        raise ValidationError({"parts": "Only a draft composite exam has parts."})
    sources = [s for s, _ in parts]
    if len({s.pk for s in sources}) != len(sources) or not sources:
        raise ValidationError({"parts": "Choose each source exam once."})
    for source in sources:
        if source.pk == row.pk or source.kind == ExamKind.COMPOSITE:
            raise ValidationError({"parts": "Sources must be other, non-composite exams."})
        if source.institution_id != row.institution_id or source.year_id != row.year_id:
            raise ValidationError({"parts": "Sources must be exams of the same year."})
    if sum((w for _, w in parts), Decimal(0)) != Decimal(100):
        raise ValidationError({"parts": "The weights must sum to 100."})
    CompositePart.objects.filter(exam=row).delete()
    created = CompositePart.objects.bulk_create(
        CompositePart(institution_id=row.institution_id, exam=row, source=s, weight=w)
        for s, w in parts
    )
    _audit("examinations.exam.parts_set", actor, request, "exam", row.pk, count=len(created))
    return created


def _ready_to_schedule(row: Exam) -> None:
    if row.scheme_version_id is None:
        raise ValidationError({"status": "Choose a grading scheme first."})
    if row.kind == ExamKind.COMPOSITE:
        weights = CompositePart.objects.filter(exam=row).values_list("weight", flat=True)
        if sum(weights, Decimal(0)) != Decimal(100):
            raise ValidationError({"status": "Add source exams whose weights sum to 100."})
        return
    if not ExamComponent.objects.filter(exam=row).exists():
        raise ValidationError({"status": "Add the exam's components first."})
    if not Paper.objects.filter(exam=row).exists():
        raise ValidationError({"status": "Add the exam's papers first."})


@transaction.atomic
def transition(*, actor: Any, exam: Exam, to: str, request: HttpRequest | None = None) -> Exam:
    _require(actor, EXAM_MANAGE, exam.institution_id)
    row = _locked_exam(exam)
    allowed = (COMPOSITE_TRANSITIONS if row.kind == ExamKind.COMPOSITE else TRANSITIONS).get(
        row.status, set()
    )
    if to not in allowed:
        raise ValidationError({"status": f"An exam can't go from {row.status} to {to}."})
    if row.status == ExamStatus.DRAFT:
        _ready_to_schedule(row)
        assert row.scheme_version_id is not None  # noqa: S101 - checked just above
        # Freezing is idempotent: a version shared by several exams stays frozen.
        GradingSchemeVersion.objects.filter(
            pk=row.scheme_version_id, frozen_at__isnull=True
        ).update(frozen_at=timezone.now())
    if to == ExamStatus.DRAFT and Mark.objects.filter(exam=row).exists():
        raise ValidationError({"status": "Marks exist; the exam can't return to draft."})
    previous = row.status
    row.status = to
    row.save(update_fields=["status", "updated_at"])
    _audit(
        "examinations.exam.transitioned",
        actor,
        request,
        "exam",
        row.pk,
        previous=previous,
        status=to,
    )
    return row
