"""Result processing (Phase 9 M5; ADR-085, ADR-087): draft runs while sheets are unlocked;
final runs move the exam to processed; results match hand-computed GPA, grades and positions;
the same inputs give the same hash; unlocking makes a run stale; runs compare; composite exams;
the eligibility rule; CGPA from published results; the promotion variables; the API."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone

from apps.academics.models import Offering
from apps.core.tenancy import tenant_atomic
from apps.customization import rule_services
from apps.examinations import marks, processing, services
from apps.examinations.models import Cumulative, ExamStatus, Paper, Result, ResultRun
from apps.module_registry import services as registry_services
from apps.students import services as students
from tests.helpers import Api, Person, make_user
from tests.isolation.factories import grant_role, tenant_host

pytestmark = pytest.mark.django_db(databases=["default", "audit_durable"])
V1 = "/api/v1/examinations"
TODAY = dt.date.today()
WRITTEN = [
    {"code": "written", "name": "Written", "full_marks": Decimal(100), "pass_marks": Decimal(33)}
]


def _exam(org, owner, w, code: str, kind: str = "term"):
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


def _enter(org, owner, w, exam, scores: dict[str, dict[str, str]], *, lock: bool = True):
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


@pytest.fixture
def two(org, owner, world):
    """Bo joins section A next to Ana."""
    with tenant_atomic(org.tenant):
        bo = students.create_student(
            actor=owner.user, institution=org.north, values={"name": "Bo"}, number="N-2"
        )
        students.enroll(actor=owner.user, student=bo, year=world["year"], unit=world["a"])
    return {**world, "bo": bo}


def _result(run: ResultRun, student) -> Result:
    return Result.objects.get(run=run, student=student)


def test_draft_then_final_runs_with_hand_computed_results(org, owner, two):
    w = two
    with tenant_atomic(org.tenant):
        exam = _exam(org, owner, w, "T1")
        with pytest.raises(ValidationError, match="Close marks entry"):
            processing.process(actor=owner.user, exam=exam)
        _enter(
            org,
            owner,
            w,
            exam,
            {"ana": {"maths": "85", "sci": "75"}, "bo": {"maths": "40", "sci": "30"}},
            lock=False,
        )
        services.transition(actor=owner.user, exam=exam, to=ExamStatus.MARKS_CLOSED)
        draft = processing.process(actor=owner.user, exam=exam)
        assert draft.draft is True and processing.is_stale(draft)
        exam.refresh_from_db()
        assert exam.status == ExamStatus.MARKS_CLOSED
        for paper in Paper.objects.filter(exam=exam):
            marks.lock(actor=owner.user, paper=paper, version=paper.version)
        run = processing.process(actor=owner.user, exam=exam)
        exam.refresh_from_db()
        assert (run.number, run.draft, exam.status) == (2, False, ExamStatus.PROCESSED)
        assert len(run.input_hash) == 64 and not processing.is_stale(run)
        ana, bo = _result(run, w["ana"]), _result(run, w["bo"])
        # Ana: 85 -> A+ 5.00, 75 -> A 4.00; GPA 4.50 -> A (the highest point <= 4.50).
        assert (ana.gpa, ana.grade, ana.passed, ana.total) == (
            Decimal("4.50"),
            "A",
            True,
            Decimal("160.00"),
        )
        # Bo: 30 in Science is below 33 -> F; the result fails with GPA 0.
        assert (bo.gpa, bo.grade, bo.passed) == (Decimal("0.00"), "F", False)
        assert ana.positions["section"] == 1 and bo.positions["section"] is None
        assert ana.positions["class"] == 1  # the section's parent
        assert run.settings["merit_ranking"] == "standard"


def test_the_same_inputs_give_the_same_hash_and_runs_compare(org, owner, two):
    w = two
    with tenant_atomic(org.tenant):
        exam = _exam(org, owner, w, "T1")
        _enter(
            org,
            owner,
            w,
            exam,
            {"ana": {"maths": "85", "sci": "75"}, "bo": {"maths": "40", "sci": "30"}},
        )
        services.transition(actor=owner.user, exam=exam, to=ExamStatus.MARKS_CLOSED)
        first = processing.process(actor=owner.user, exam=exam)
        second = processing.process(actor=owner.user, exam=exam)
        assert first.input_hash == second.input_hash
        assert processing.compare(first, second) == []
        # An appeal: unlock, correct Bo's Science, lock again.
        paper = Paper.objects.get(exam=exam, offering=w["a_sci"])
        paper = marks.unlock(actor=owner.user, paper=paper, reason="Appeal")
        assert processing.is_stale(second)
        [component] = marks.components_for(paper)
        paper = marks.save(
            actor=owner.user,
            paper=paper,
            version=paper.version,
            reason="Appeal",
            entries=[{"student": w["bo"].pk, "component": component.pk, "marks": Decimal("35")}],
        )
        marks.lock(actor=owner.user, paper=paper, version=paper.version)
        third = processing.process(actor=owner.user, exam=exam)
        assert third.input_hash != second.input_hash
        [change] = processing.compare(second, third)
        assert change["student"] == w["bo"].pk
        assert (change["before"]["passed"], change["after"]["passed"]) == (False, True)
        assert change["after"]["gpa"] == Decimal("1.50")  # (40 -> C 2.00 + 35 -> D 1.00) / 2
        other = _exam(org, owner, w, "T2")
        _enter(
            org,
            owner,
            w,
            other,
            {"ana": {"maths": "1", "sci": "1"}, "bo": {"maths": "1", "sci": "1"}},
        )
        services.transition(actor=owner.user, exam=other, to=ExamStatus.MARKS_CLOSED)
        with pytest.raises(ValidationError, match="same exam"):
            processing.compare(third, processing.process(actor=owner.user, exam=other))
        with pytest.raises(PermissionDenied):
            processing.process(actor=org.teacher, exam=exam)


def test_a_composite_exam_combines_its_sources_by_weight(org, owner, two):
    w = two
    with tenant_atomic(org.tenant):
        mid = _exam(org, owner, w, "MID")
        final = _exam(org, owner, w, "FIN")
        result = _exam(org, owner, w, "RES", kind="composite")
        services.set_parts(
            actor=owner.user, exam=result, parts=[(mid, Decimal(40)), (final, Decimal(60))]
        )
        services.transition(actor=owner.user, exam=result, to=ExamStatus.SCHEDULED)
        early = processing.process(actor=owner.user, exam=result)
        assert early.draft is True and Result.objects.filter(run=early).count() == 0
        for exam, (m, sc) in ((mid, ("70", "50")), (final, ("90", "80"))):
            _enter(
                org,
                owner,
                w,
                exam,
                {"ana": {"maths": m, "sci": sc}, "bo": {"maths": "50", "sci": "50"}},
            )
            services.transition(actor=owner.user, exam=exam, to=ExamStatus.MARKS_CLOSED)
            processing.process(actor=owner.user, exam=exam)
        run = processing.process(actor=owner.user, exam=result)
        result.refresh_from_db()
        assert run.draft is False and result.status == ExamStatus.PROCESSED
        ana = _result(run, w["ana"])
        # Maths 0.4*70 + 0.6*90 = 82 (A+ 5.00); Science 0.4*50 + 0.6*80 = 68 (A- 3.50).
        pct = {s["subject"]: s["percentage"] for s in ana.subjects}
        assert pct == {str(w["maths"].pk): "82.00", str(w["sci"].pk): "68.00"}
        assert ana.gpa == Decimal("4.25")
        assert processing.is_stale(run) is False


def test_an_eligibility_rule_marks_students_ineligible(org, owner, two):
    w = two
    with tenant_atomic(org.tenant):
        rule_services.save_rule_draft(
            actor=owner.user,
            namespace_code="examinations.eligibility",
            key="half",
            name="At least half",
            rule={">=": [{"var": "result.percentage"}, 50]},
            test_cases=[{"context": {"result.percentage": 50}, "expected": True}],
        )
        rule_services.publish_rule(actor=owner.user, key="half")
        exam = _exam(org, owner, w, "T1")
        _enter(
            org,
            owner,
            w,
            exam,
            {"ana": {"maths": "85", "sci": "75"}, "bo": {"maths": "40", "sci": "40"}},
        )
        services.transition(actor=owner.user, exam=exam, to=ExamStatus.MARKS_CLOSED)
        run = processing.process(actor=owner.user, exam=exam)
        assert _result(run, w["ana"]).eligible is True
        bo = _result(run, w["bo"])
        assert (bo.passed, bo.eligible) == (True, False)  # passed (40 >= 33) but below 50%


def test_cgpa_and_promotion_variables_from_published_results(org, owner, two):
    w = two
    with tenant_atomic(org.tenant):
        Offering.objects.filter(pk=w["a_maths"].pk).update(credits=Decimal(3))
        Offering.objects.filter(pk=w["a_sci"].pk).update(credits=Decimal(1))
        exam = _exam(org, owner, w, "FIN", kind="final")
        _enter(
            org,
            owner,
            w,
            exam,
            {"ana": {"maths": "85", "sci": "45"}, "bo": {"maths": "40", "sci": "30"}},
        )
        services.transition(actor=owner.user, exam=exam, to=ExamStatus.MARKS_CLOSED)
        run = processing.process(actor=owner.user, exam=exam)
        assert processing.promotion_context(w["ana"])["exam.gpa"] is None  # not published
        ResultRun.objects.filter(pk=run.pk).update(published_at=timezone.now())
        written = processing.recompute_cumulative(org.north.pk, [w["ana"].pk])
        assert written == 2  # the year and overall
        overall = Cumulative.objects.get(student=w["ana"], year__isnull=True)
        # (5.00 x 3 + 2.00 x 1) / 4 = 4.25
        assert (overall.credits, overall.cgpa, overall.terms) == (
            Decimal(4),
            Decimal("4.25"),
            1,
        )
        context = processing.promotion_context(w["ana"])
        assert context["exam.gpa"] == 4.25 and context["exam.passed"] is True
        assert processing.promotion_context(w["bo"])["exam.failed_subjects"] == 1


def _grant(org, admin):
    for module in ("academics", "students", "examinations"):
        registry_services.set_override(
            actor=admin.user,
            tenant_id=org.tenant.id,
            module_code=module,
            kind="grant",
            reason="Pilot agreement for examinations",
        )


def test_the_runs_api(org, owner, admin, two):
    w = two
    _grant(org, admin)
    with tenant_atomic(org.tenant):
        exam = _exam(org, owner, w, "T1")
        _enter(
            org,
            owner,
            w,
            exam,
            {"ana": {"maths": "85", "sci": "75"}, "bo": {"maths": "40", "sci": "30"}},
        )
        services.transition(actor=owner.user, exam=exam, to=ExamStatus.MARKS_CLOSED)
    controller = make_user("runs-controller@example.com", mfa=True)
    grant_role(org.tenant, controller.user, "exam_controller", institution=org.north)
    api = Api(host=tenant_host(org.tenant))
    api.login(controller, expect="authenticated")
    first = api.post(f"{V1}/exams/{exam.pk}/runs/")
    assert first.status_code == 201 and first.json()["draft"] is False, first.content
    second = api.post(f"{V1}/exams/{exam.pk}/runs/").json()
    listed = api.get(f"{V1}/exams/{exam.pk}/runs/").json()
    assert [r["number"] for r in listed] == [2, 1] and listed[0]["students"] == 2
    detail = api.get(f"{V1}/runs/{second['id']}/").json()
    names = [r["name"] for r in detail["results"]]
    assert names == ["Ana", "Bo"] and "_unit" not in detail["results"][0]["positions"]
    assert detail["results"][0]["subjects"][0]["letter"] in {"A+", "A"}
    compared = api.get(f"{V1}/runs/{first.json()['id']}/compare/", **{"with": second["id"]})
    assert compared.status_code == 200 and compared.json() == []
    assert api.get(f"{V1}/runs/not-a-uuid/").status_code == 404
    assert api.get(f"{V1}/exams/{w['ana'].pk}/runs/").status_code == 404
    # The teacher reads exams but neither results nor runs.
    teacher = Api(host=tenant_host(org.tenant))
    org.teacher.set_password("Correct-Horse-9-Battery")
    org.teacher.save()
    teacher.login(Person(user=org.teacher, password="Correct-Horse-9-Battery"))
    assert teacher.get(f"{V1}/runs/{second['id']}/").status_code == 403
    assert teacher.post(f"{V1}/exams/{exam.pk}/runs/").status_code == 403
