"""Examinations data model (Phase 9 M1; ADR-083, ADR-085): the database keeps marks inside their
component's full marks and their paper's exam, freezes pinned scheme versions, never updates
results, allows one live publication per exam; settings defaults; the permission catalogue;
tenant isolation."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Any

import pytest
from django.db import IntegrityError, InternalError, connection, transaction
from django.utils import timezone

from apps.academics import services as academics
from apps.core.tenancy import tenant_atomic
from apps.examinations.config import config_for
from apps.examinations.models import (
    CompositePart,
    Exam,
    ExamComponent,
    ExamUnit,
    GradingScheme,
    GradingSchemeVersion,
    Mark,
    MarkStatus,
    Paper,
    Result,
    ResultRun,
)
from apps.rbac.registry import declared_permissions
from apps.students import services as students
from apps.tenancy.models import Institution
from tests.helpers import make_user
from tests.isolation.factories import grant_role, seed_tenant_roles

pytestmark = pytest.mark.django_db(databases=["default", "audit_durable"])
DAY = dt.date(2027, 6, 1)
DEFINITION = {"bands": [{"min": 0, "letter": "F", "point": 0, "fail": True}]}
# Constraint errors from triggers arrive as IntegrityError; some drivers map them to
# InternalError, so the trigger tests accept both.
GUARDED = (IntegrityError, InternalError)


@pytest.fixture
def owner(org):
    user = make_user("exam-owner@example.com", mfa=True).user
    grant_role(org.tenant, user, "tenant_owner")
    return user


@pytest.fixture
def school(org, owner):
    """North: 2027, class Six with section A, Maths and Science offerings in A, student Ana in
    A; a GPA scheme with version 1; a term exam with a written component of 100. South: Sam."""
    with tenant_atomic(org.tenant):
        Institution.objects.filter(pk=org.north.pk).update(
            preset_code="school.general.v3", preset_version="3"
        )
        year = academics.create_year(
            actor=owner, institution=org.north, code="2027", name="2027",
            start_date=dt.date(2027, 1, 1), end_date=dt.date(2027, 12, 31),
        )  # fmt: skip
        six = academics.create_unit(
            actor=owner, institution=org.north, level_key="class", code="6", name="Six",
            campus=org.main,
        )  # fmt: skip
        a = academics.create_unit(
            actor=owner, institution=org.north, level_key="section", code="6A", name="A",
            parent=six, campus=org.main,
        )  # fmt: skip
        maths = academics.create_subject(actor=owner, institution=org.north, code="M", name="M")
        science = academics.create_subject(actor=owner, institution=org.north, code="S", name="S")
        offering = academics.create_offering(actor=owner, year=year, unit=a, subject=maths)
        offering2 = academics.create_offering(actor=owner, year=year, unit=a, subject=science)
        ana = students.create_student(
            actor=owner, institution=org.north, values={"name": "Ana"}, number="N-1"
        )
        students.enroll(actor=owner, student=ana, year=year, unit=a)
        sam = students.create_student(
            actor=owner, institution=org.south, values={"name": "Sam"}, number="S-1"
        )
        scheme = GradingScheme.objects.create(
            institution_id=org.north.pk, code="gpa5", name="GPA 5", kind="gpa"
        )
        version = GradingSchemeVersion.objects.create(
            institution_id=org.north.pk, scheme=scheme, number=1, definition=DEFINITION
        )
        exam = Exam.objects.create(
            institution_id=org.north.pk, year=year, code="T1", name="Term 1", kind="term",
            start_date=DAY,
        )  # fmt: skip
        ExamUnit.objects.create(institution_id=org.north.pk, exam=exam, unit=six)
        written = ExamComponent.objects.create(
            institution_id=org.north.pk, exam=exam, code="written", name="Written",
            full_marks=Decimal("100"), pass_marks=Decimal("33"),
        )  # fmt: skip
        paper = Paper.objects.create(institution_id=org.north.pk, exam=exam, offering=offering)
    return {
        "year": year, "six": six, "a": a, "maths": maths, "offering": offering,
        "offering2": offering2, "ana": ana, "sam": sam, "scheme": scheme, "version": version,
        "exam": exam, "written": written, "paper": paper,
    }  # fmt: skip


def _mark(org, w, **kw):
    fields = {
        "institution_id": org.north.pk, "exam": w["exam"], "paper": w["paper"],
        "student": w["ana"], "component": w["written"], "full_marks": Decimal("100"),
        "marks": Decimal("72.50"), "status": MarkStatus.PRESENT,
    }  # fmt: skip
    fields.update(kw)
    return Mark.objects.create(**fields)


def test_marks_stay_between_zero_and_the_components_full_marks(org, school):
    w = school
    with tenant_atomic(org.tenant):
        _mark(org, w)
        with pytest.raises(IntegrityError), transaction.atomic():  # the same mark twice
            _mark(org, w)
        Mark.objects.all().delete()
        bad: list[dict[str, Any]] = [
            {"marks": Decimal("100.50")},  # above the full marks
            {"marks": Decimal("-1")},  # negative
            {"marks": None},  # present without a mark
            {"status": MarkStatus.ABSENT},  # absent with a mark
            {"status": "sleeping", "marks": None},  # unknown status
            {"full_marks": Decimal("200"), "marks": Decimal("150")},  # not the component's
        ]
        for change in bad:
            with pytest.raises(IntegrityError), transaction.atomic():
                _mark(org, w, **change)
        _mark(org, w, status=MarkStatus.ABSENT, marks=None)
        # The component's full marks cannot change under existing marks.
        with pytest.raises(IntegrityError), transaction.atomic():
            ExamComponent.objects.filter(pk=w["written"].pk).update(full_marks=Decimal("50"))


def test_marks_belong_to_their_papers_exam_and_institution(org, school, owner):
    w = school
    with tenant_atomic(org.tenant):
        other_exam = Exam.objects.create(
            institution_id=org.north.pk, year=w["year"], code="T2", name="Term 2", kind="term",
            start_date=DAY,
        )  # fmt: skip
        other_component = ExamComponent.objects.create(
            institution_id=org.north.pk, exam=other_exam, code="written", name="Written",
            full_marks=Decimal("100"),
        )  # fmt: skip
        with pytest.raises(IntegrityError), transaction.atomic():  # paper of another exam
            _mark(org, w, exam=other_exam, component=other_component)
        with pytest.raises(IntegrityError), transaction.atomic():  # component of another exam
            _mark(org, w, component=other_component)
        with pytest.raises(IntegrityError), transaction.atomic():  # a South student
            _mark(org, w, student=w["sam"])
        with pytest.raises(IntegrityError), transaction.atomic():  # one paper per offering
            Paper.objects.create(
                institution_id=org.north.pk, exam=w["exam"], offering=w["offering"]
            )
        with pytest.raises(IntegrityError), transaction.atomic():  # locked needs a time
            Paper.objects.filter(pk=w["paper"].pk).update(state="locked")


def test_components_exams_and_composite_parts_are_checked(org, school):
    w = school
    with tenant_atomic(org.tenant):
        base = {"institution_id": org.north.pk, "exam": w["exam"], "name": "x"}
        # A subject override of the same code is allowed; a duplicate is not.
        ExamComponent.objects.create(
            subject=w["maths"], code="written", full_marks=Decimal("75"), **base
        )
        bad_components: list[dict[str, Any]] = [
            {"code": "written", "full_marks": Decimal("100")},  # duplicate exam-wide code
            {"code": "mcq", "full_marks": Decimal("0")},
            {"code": "mcq", "full_marks": Decimal("30"), "pass_marks": Decimal("31")},
            {"code": "mcq", "full_marks": Decimal("30"), "weight": Decimal("0")},
        ]
        for change in bad_components:
            with pytest.raises(IntegrityError), transaction.atomic():
                ExamComponent.objects.create(**{**base, **change})
        with pytest.raises(IntegrityError), transaction.atomic():  # leaves draft unpinned
            Exam.objects.filter(pk=w["exam"].pk).update(status="scheduled")
        Exam.objects.filter(pk=w["exam"].pk).update(status="scheduled", scheme_version=w["version"])
        with pytest.raises(IntegrityError), transaction.atomic():  # ends before it starts
            Exam.objects.filter(pk=w["exam"].pk).update(end_date=DAY - dt.timedelta(1))
        final = Exam.objects.create(
            institution_id=org.north.pk, year=w["year"], code="F", name="Final",
            kind="composite", start_date=DAY,
        )  # fmt: skip
        CompositePart.objects.create(
            institution_id=org.north.pk, exam=final, source=w["exam"], weight=Decimal("30")
        )
        part = {"institution_id": org.north.pk, "exam": final, "source": w["exam"]}
        bad_parts: list[dict[str, Any]] = [
            {"source": final},  # itself
            {"weight": Decimal("0")},
            {"weight": Decimal("101")},
        ]
        for change in bad_parts:
            with pytest.raises(IntegrityError), transaction.atomic():
                CompositePart.objects.create(**{**part, "weight": Decimal("10"), **change})


def test_a_frozen_scheme_version_can_never_change(org, school):
    w = school
    with tenant_atomic(org.tenant):
        version = w["version"]
        GradingSchemeVersion.objects.filter(pk=version.pk).update(definition={"bands": []})
        GradingSchemeVersion.objects.filter(pk=version.pk).update(
            definition=DEFINITION, frozen_at=timezone.now()
        )
        changes: list[dict[str, Any]] = [
            {"definition": {"bands": []}},
            {"frozen_at": None},
            {"number": 9},
        ]
        for change in changes:
            with pytest.raises(GUARDED), transaction.atomic():
                GradingSchemeVersion.objects.filter(pk=version.pk).update(**change)
        with pytest.raises(GUARDED), transaction.atomic():
            GradingSchemeVersion.objects.filter(pk=version.pk).delete()
        assert GradingSchemeVersion.objects.get(pk=version.pk).definition == DEFINITION


def _run(org, w, number=1, **kw):
    return ResultRun.objects.create(
        institution_id=org.north.pk, exam=w["exam"], number=number,
        scheme_version=w["version"], **kw,
    )  # fmt: skip


def test_runs_publish_once_and_results_are_never_updated(org, school):
    w = school
    with tenant_atomic(org.tenant):
        run = _run(org, w, status="done", input_hash="a" * 64)
        result = Result.objects.create(
            institution_id=org.north.pk, exam=w["exam"], run=run, student=w["ana"],
            total=Decimal("72.50"), percentage=Decimal("72.50"), gpa=Decimal("4.00"),
            grade="A", passed=True, subjects=[],
        )  # fmt: skip
        with pytest.raises(GUARDED), transaction.atomic():
            Result.objects.filter(pk=result.pk).update(grade="A+")
        with pytest.raises(IntegrityError), transaction.atomic():  # duplicate student
            Result.objects.create(
                institution_id=org.north.pk, exam=w["exam"], run=run, student=w["ana"],
                total=0, percentage=0, passed=False,
            )  # fmt: skip
        with pytest.raises(IntegrityError), transaction.atomic():  # a bad hash
            _run(org, w, number=9, input_hash="not-a-hash")
        with pytest.raises(IntegrityError), transaction.atomic():  # drafts never publish
            _run(org, w, number=9, status="done", draft=True, published_at=timezone.now())
        with pytest.raises(IntegrityError), transaction.atomic():  # unfinished never publishes
            _run(org, w, number=9, published_at=timezone.now())
        ResultRun.objects.filter(pk=run.pk).update(published_at=timezone.now())
        second = _run(org, w, number=2, status="done")
        with pytest.raises(IntegrityError), transaction.atomic():  # one live publication
            ResultRun.objects.filter(pk=second.pk).update(published_at=timezone.now())
        ResultRun.objects.filter(pk=run.pk).update(unpublished_at=timezone.now())
        ResultRun.objects.filter(pk=second.pk).update(published_at=timezone.now())
        with pytest.raises(IntegrityError), transaction.atomic():  # unpublished, never published
            _run(org, w, number=3, status="done", unpublished_at=timezone.now())


def test_settings_have_the_core_defaults(org, school):
    with tenant_atomic(org.tenant):
        config = config_for(org.north.pk, org.main.pk)
    assert config.merit_ranking == "standard"
    assert config.merit_scopes == ("section", "class")
    assert (config.position_for_failed, config.show_position_on_card) == (False, True)
    assert (config.absent_counts_as, config.notify_email) == ("zero", False)
    assert config.document_retention_days == 30


def test_the_catalogue_declares_eleven_codes_with_mfa_on_the_powerful_ones():
    codes = {c: p for c, p in declared_permissions().items() if c.startswith("examinations.")}
    assert len(codes) == 11
    mfa = {c for c, p in codes.items() if p.requires_mfa}
    assert mfa == {
        "examinations.scheme.manage",
        "examinations.marks.moderate",
        "examinations.result.publish",
    }


def test_examinations_are_invisible_to_another_tenant(org, school, tenant_site):
    w = school
    with tenant_atomic(org.tenant):
        _mark(org, w)
        run = _run(org, w, status="done")
        Result.objects.create(
            institution_id=org.north.pk, exam=w["exam"], run=run, student=w["ana"], total=1,
            percentage=1, passed=False,
        )  # fmt: skip
    other = tenant_site(slug="bravo")
    seed_tenant_roles(other)
    tables = [
        "examinations_gradingscheme", "examinations_gradingschemeversion", "examinations_exam",
        "examinations_examunit", "examinations_examcomponent", "examinations_paper",
        "examinations_mark", "examinations_resultrun", "examinations_result",
    ]  # fmt: skip
    with tenant_atomic(other):
        assert not Exam.objects.exists() and not Mark.objects.exists()
        with connection.cursor() as cursor:
            for table in tables:
                cursor.execute(f"SELECT count(*) FROM {table}")
                assert cursor.fetchone() == (0,), table
