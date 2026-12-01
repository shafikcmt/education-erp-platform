"""Examinations data model (Phase 9 M1; ADR-083).

* ``GradingScheme`` and ``GradingSchemeVersion``: a named scheme per institution with numbered,
  validated versions (bands, pass rules, rounding, divisions as JSON data). A version becomes
  ``frozen`` when an exam pins it; a database trigger then refuses any change to it
  (``examinations.0002``), so a processed result can always be reproduced.
* ``Exam``: an assessment event of an institution's year (optionally a term) covering some
  units (``ExamUnit``); it pins a scheme version when it leaves ``draft``.
* ``ExamComponent``: the parts of a paper (written, MCQ, practical, ...). A component with a
  ``subject`` overrides the exam-wide component of the same code for that subject.
* ``Paper``: one exam x offering, with its schedule and the marks sheet's state and
  optimistic ``version`` (ADR-084).
* ``Mark``: one student's mark in one component of one paper. ``full_marks`` is copied from
  the component and tied to it by a composite key, so the database keeps every mark between 0
  and the component's full marks without a join, and a component's full marks cannot change
  once marks reference them.
* ``CompositePart``: a ``composite`` exam's source exams and weights.
* ``ResultRun`` and ``Result``: numbered processing runs with the input hash, and one derived
  row per student; the trigger refuses updates to results (ADR-085).
* ``Cumulative``: derived CGPA per student per year (``year`` null = overall).

Every table is tenant-owned with standard RLS and composite tenant/institution keys
(``examinations.0002``).
"""

from __future__ import annotations

from django.db import models
from django.db.models import Q

from apps.core.tenancy.models import TenantScopedModel


def _fk(to: str, *, null: bool = False, related_name: str = "+") -> models.ForeignKey:  # type: ignore[type-arg]
    return models.ForeignKey(
        to,
        on_delete=models.PROTECT,
        related_name=related_name,
        null=null,
        blank=null,
        db_constraint=False,  # enforced by composite tenant keys (examinations.0002)
    )


def _marks(*, null: bool = False) -> models.DecimalField:  # type: ignore[type-arg]
    return models.DecimalField(max_digits=6, decimal_places=2, null=null, blank=null)


class SchemeKind(models.TextChoices):
    GPA = "gpa", "Grade points"
    PERCENTAGE = "percentage", "Percentage"
    DIVISION = "division", "Division"
    PASS_FAIL = "pass_fail", "Pass or fail"


class GradingScheme(TenantScopedModel):
    institution = _fk("tenancy.Institution")
    code = models.CharField(max_length=32)
    name = models.CharField(max_length=160)
    name_i18n = models.JSONField(default=dict, blank=True)
    kind = models.CharField(max_length=16, choices=SchemeKind.choices)
    current_version = models.PositiveIntegerField(default=1)
    archived_at = models.DateTimeField(null=True, blank=True)

    class Meta(TenantScopedModel.Meta):
        db_table = "examinations_gradingscheme"
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "institution", "code"], name="examinations_scheme_code_unique"
            ),
            models.UniqueConstraint(
                fields=["tenant", "institution", "id"], name="examinations_scheme_tenant_key"
            ),
            models.CheckConstraint(
                condition=Q(kind__in=[k.value for k in SchemeKind]),
                name="examinations_scheme_kind",
            ),
        ]

    def __str__(self) -> str:
        return self.code


class GradingSchemeVersion(TenantScopedModel):
    institution = _fk("tenancy.Institution")
    scheme = _fk("examinations.GradingScheme", related_name="versions")
    number = models.PositiveIntegerField()
    definition = models.JSONField()
    frozen_at = models.DateTimeField(null=True, blank=True)

    class Meta(TenantScopedModel.Meta):
        db_table = "examinations_gradingschemeversion"
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "scheme", "number"], name="examinations_version_unique"
            ),
            models.UniqueConstraint(
                fields=["tenant", "institution", "id"], name="examinations_version_tenant_key"
            ),
            models.CheckConstraint(condition=Q(number__gte=1), name="examinations_version_number"),
        ]

    def __str__(self) -> str:
        return f"{self.scheme_id} v{self.number}"


class ExamKind(models.TextChoices):
    TERM = "term", "Term exam"
    FINAL = "final", "Final exam"
    CLASS_TEST = "class_test", "Class test"
    MODEL_TEST = "model_test", "Model test"
    COMPOSITE = "composite", "Composite result"


class ExamStatus(models.TextChoices):
    DRAFT = "draft", "Draft"
    SCHEDULED = "scheduled", "Scheduled"
    MARKS_OPEN = "marks_open", "Marks entry open"
    MARKS_CLOSED = "marks_closed", "Marks entry closed"
    PROCESSED = "processed", "Processed"
    PUBLISHED = "published", "Published"


class Exam(TenantScopedModel):
    Kind = ExamKind

    Status = ExamStatus

    institution = _fk("tenancy.Institution")
    year = _fk("academics.AcademicYear")
    term = _fk("academics.Term", null=True)
    code = models.CharField(max_length=32)
    name = models.CharField(max_length=160)
    name_i18n = models.JSONField(default=dict, blank=True)
    kind = models.CharField(max_length=16, choices=Kind.choices)
    scheme_version = _fk("examinations.GradingSchemeVersion", null=True)
    start_date = models.DateField()
    end_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.DRAFT)

    class Meta(TenantScopedModel.Meta):
        db_table = "examinations_exam"
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "institution", "year", "code"],
                name="examinations_exam_code_unique",
            ),
            models.UniqueConstraint(
                fields=["tenant", "institution", "id"], name="examinations_exam_tenant_key"
            ),
            models.CheckConstraint(
                condition=Q(kind__in=[k.value for k in ExamKind]), name="examinations_exam_kind"
            ),
            models.CheckConstraint(
                condition=Q(status__in=[s.value for s in ExamStatus]),
                name="examinations_exam_status",
            ),
            models.CheckConstraint(
                condition=Q(end_date__isnull=True) | Q(end_date__gte=models.F("start_date")),
                name="examinations_exam_dates",
            ),
            models.CheckConstraint(  # an exam pins its scheme when it leaves draft
                condition=Q(status="draft") | Q(scheme_version__isnull=False),
                name="examinations_exam_scheme_pinned",
            ),
        ]
        indexes = [models.Index(fields=["tenant", "institution", "year"])]

    def __str__(self) -> str:
        return self.code


class ExamUnit(TenantScopedModel):
    """A unit (leaf or parent) the exam covers."""

    institution = _fk("tenancy.Institution")
    exam = _fk("examinations.Exam", related_name="units")
    unit = _fk("academics.Unit")

    class Meta(TenantScopedModel.Meta):
        db_table = "examinations_examunit"
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "exam", "unit"], name="examinations_examunit_unique"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.exam_id} {self.unit_id}"


class ExamComponent(TenantScopedModel):
    institution = _fk("tenancy.Institution")
    exam = _fk("examinations.Exam", related_name="components")
    subject = _fk("academics.Subject", null=True)
    code = models.CharField(max_length=32)
    name = models.CharField(max_length=80)
    name_i18n = models.JSONField(default=dict, blank=True)
    full_marks = _marks()
    pass_marks = _marks(null=True)
    weight = models.DecimalField(max_digits=5, decimal_places=2, default=1)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta(TenantScopedModel.Meta):
        db_table = "examinations_examcomponent"
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "exam", "subject", "code"],
                nulls_distinct=False,
                name="examinations_component_unique",
            ),
            models.UniqueConstraint(
                fields=["tenant", "institution", "id"], name="examinations_component_tenant_key"
            ),
            models.UniqueConstraint(  # marks reference (exam, component, full marks)
                fields=["tenant", "exam", "id", "full_marks"],
                name="examinations_component_marks_key",
            ),
            models.CheckConstraint(
                condition=Q(full_marks__gt=0), name="examinations_component_full_marks"
            ),
            models.CheckConstraint(
                condition=Q(pass_marks__isnull=True)
                | (Q(pass_marks__gte=0) & Q(pass_marks__lte=models.F("full_marks"))),
                name="examinations_component_pass_marks",
            ),
            models.CheckConstraint(condition=Q(weight__gt=0), name="examinations_component_weight"),
        ]

    def __str__(self) -> str:
        return self.code


class PaperState(models.TextChoices):
    OPEN = "open", "Open"
    SUBMITTED = "submitted", "Submitted"
    MODERATED = "moderated", "Moderated"
    LOCKED = "locked", "Locked"


class Paper(TenantScopedModel):
    State = PaperState

    institution = _fk("tenancy.Institution")
    exam = _fk("examinations.Exam", related_name="papers")
    offering = _fk("academics.Offering")
    date = models.DateField(null=True, blank=True)
    start_time = models.TimeField(null=True, blank=True)
    duration_minutes = models.PositiveSmallIntegerField(null=True, blank=True)
    # By id only: ``timetable`` is not a dependency of ``examinations`` (like attendance slots).
    room_ref = models.UUIDField(null=True, blank=True)
    state = models.CharField(max_length=16, choices=State.choices, default=State.OPEN)
    version = models.PositiveIntegerField(default=1)
    entered_by = _fk("tenancy.Membership", null=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    locked_at = models.DateTimeField(null=True, blank=True)
    locked_by = _fk("tenancy.Membership", null=True)
    # Phase 9 M4: the moderation workflow instance, when the institution names one (by id only).
    workflow_instance_id = models.UUIDField(null=True, blank=True)

    class Meta(TenantScopedModel.Meta):
        db_table = "examinations_paper"
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "exam", "offering"], name="examinations_paper_unique"
            ),
            models.UniqueConstraint(
                fields=["tenant", "institution", "id"], name="examinations_paper_tenant_key"
            ),
            models.UniqueConstraint(  # marks reference (institution, exam, paper)
                fields=["tenant", "institution", "exam", "id"],
                name="examinations_paper_exam_key",
            ),
            models.CheckConstraint(
                condition=Q(state__in=[s.value for s in PaperState]),
                name="examinations_paper_state",
            ),
            models.CheckConstraint(
                condition=Q(duration_minutes__isnull=True)
                | Q(duration_minutes__gte=1, duration_minutes__lte=720),
                name="examinations_paper_duration",
            ),
            models.CheckConstraint(
                condition=~Q(state="locked") | Q(locked_at__isnull=False),
                name="examinations_paper_locked_at",
            ),
        ]
        indexes = [models.Index(fields=["tenant", "institution", "date"])]

    def __str__(self) -> str:
        return f"paper {self.pk}"


class MarkStatus(models.TextChoices):
    PRESENT = "present", "Present"
    ABSENT = "absent", "Absent"
    EXEMPT = "exempt", "Exempt"
    MALPRACTICE = "malpractice", "Malpractice"


class Mark(TenantScopedModel):
    institution = _fk("tenancy.Institution")
    exam = _fk("examinations.Exam")
    paper = _fk("examinations.Paper", related_name="marks")
    student = _fk("students.Student")
    component = _fk("examinations.ExamComponent")
    marks = _marks(null=True)
    full_marks = _marks()
    status = models.CharField(max_length=16, choices=MarkStatus.choices)
    remark = models.CharField(max_length=160, blank=True)

    class Meta(TenantScopedModel.Meta):
        db_table = "examinations_mark"
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "paper", "student", "component"],
                name="examinations_mark_unique",
            ),
            models.CheckConstraint(
                condition=Q(status__in=[s.value for s in MarkStatus]),
                name="examinations_mark_status",
            ),
            # Present: a mark between 0 and the full marks. Otherwise: no mark.
            models.CheckConstraint(
                condition=(
                    Q(status="present")
                    & Q(marks__isnull=False)
                    & Q(marks__gte=0)
                    & Q(marks__lte=models.F("full_marks"))
                )
                | (~Q(status="present") & Q(marks__isnull=True)),
                name="examinations_mark_range",
            ),
        ]
        indexes = [models.Index(fields=["tenant", "student", "exam"])]

    def __str__(self) -> str:
        return f"mark {self.pk}"


class CompositePart(TenantScopedModel):
    institution = _fk("tenancy.Institution")
    exam = _fk("examinations.Exam", related_name="parts")
    source = _fk("examinations.Exam")
    weight = models.DecimalField(max_digits=5, decimal_places=2)

    class Meta(TenantScopedModel.Meta):
        db_table = "examinations_compositepart"
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "exam", "source"], name="examinations_part_unique"
            ),
            models.CheckConstraint(
                condition=~Q(exam=models.F("source")), name="examinations_part_not_self"
            ),
            models.CheckConstraint(
                condition=Q(weight__gt=0, weight__lte=100), name="examinations_part_weight"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.exam_id} <- {self.source_id}"


class RunStatus(models.TextChoices):
    RUNNING = "running", "Running"
    DONE = "done", "Done"
    FAILED = "failed", "Failed"


class ResultRun(TenantScopedModel):
    Status = RunStatus

    institution = _fk("tenancy.Institution")
    exam = _fk("examinations.Exam", related_name="runs")
    number = models.PositiveIntegerField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.RUNNING)
    draft = models.BooleanField(default=False)
    scheme_version = _fk("examinations.GradingSchemeVersion")
    settings = models.JSONField(default=dict, blank=True)
    input_hash = models.CharField(max_length=64, blank=True)
    started_by = _fk("tenancy.Membership", null=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)
    published_by = _fk("tenancy.Membership", null=True)
    unpublished_at = models.DateTimeField(null=True, blank=True)
    unpublish_reason = models.CharField(max_length=300, blank=True)

    class Meta(TenantScopedModel.Meta):
        db_table = "examinations_resultrun"
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "exam", "number"], name="examinations_run_unique"
            ),
            models.UniqueConstraint(  # results reference (institution, exam, run)
                fields=["tenant", "institution", "exam", "id"], name="examinations_run_exam_key"
            ),
            models.UniqueConstraint(  # at most one live publication per exam
                fields=["tenant", "exam"],
                condition=Q(published_at__isnull=False, unpublished_at__isnull=True),
                name="examinations_run_one_published",
            ),
            models.CheckConstraint(
                condition=Q(status__in=[s.value for s in RunStatus]), name="examinations_run_status"
            ),
            models.CheckConstraint(
                condition=Q(published_at__isnull=True) | (Q(status="done") & Q(draft=False)),
                name="examinations_run_publishable",
            ),
            models.CheckConstraint(
                condition=Q(unpublished_at__isnull=True) | Q(published_at__isnull=False),
                name="examinations_run_unpublished",
            ),
            models.CheckConstraint(
                condition=Q(input_hash="") | Q(input_hash__regex=r"^[0-9a-f]{64}$"),
                name="examinations_run_hash",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.exam_id} run {self.number}"


class Result(TenantScopedModel):
    institution = _fk("tenancy.Institution")
    exam = _fk("examinations.Exam")
    run = _fk("examinations.ResultRun", related_name="results")
    student = _fk("students.Student")
    total = models.DecimalField(max_digits=8, decimal_places=2)
    percentage = models.DecimalField(max_digits=6, decimal_places=2)
    gpa = models.DecimalField(max_digits=4, decimal_places=2, null=True, blank=True)
    grade = models.CharField(max_length=32, blank=True)
    passed = models.BooleanField()
    eligible = models.BooleanField(default=True)
    positions = models.JSONField(default=dict, blank=True)
    subjects = models.JSONField(default=list)
    messages = models.JSONField(default=list, blank=True)

    class Meta(TenantScopedModel.Meta):
        db_table = "examinations_result"
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "run", "student"], name="examinations_result_unique"
            ),
            models.CheckConstraint(
                condition=Q(percentage__gte=0, percentage__lte=100),
                name="examinations_result_percentage",
            ),
            models.CheckConstraint(
                condition=Q(gpa__isnull=True) | Q(gpa__gte=0), name="examinations_result_gpa"
            ),
        ]
        indexes = [models.Index(fields=["tenant", "student", "exam"])]

    def __str__(self) -> str:
        return f"result {self.pk}"


class Cumulative(TenantScopedModel):
    institution = _fk("tenancy.Institution")
    student = _fk("students.Student")
    year = _fk("academics.AcademicYear", null=True)
    credits = models.DecimalField(max_digits=7, decimal_places=2)
    points = models.DecimalField(max_digits=9, decimal_places=2)
    cgpa = models.DecimalField(max_digits=4, decimal_places=2)
    terms = models.PositiveSmallIntegerField(default=0)
    computed_at = models.DateTimeField()

    class Meta(TenantScopedModel.Meta):
        db_table = "examinations_cumulative"
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "student", "year"],
                nulls_distinct=False,
                name="examinations_cumulative_unique",
            ),
            models.CheckConstraint(
                condition=Q(credits__gte=0) & Q(points__gte=0) & Q(cgpa__gte=0),
                name="examinations_cumulative_values",
            ),
        ]

    def __str__(self) -> str:
        return f"cgpa {self.student_id} {self.year_id}"
