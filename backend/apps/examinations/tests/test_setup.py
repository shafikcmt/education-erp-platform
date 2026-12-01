"""Grading schemes and exam setup (Phase 9 M3; ADR-083): adopting the preset's starting schemes,
versions frozen when an exam leaves draft, exam validation, components, papers, transitions,
composite parts; who may manage and who may see; the API and tenant isolation."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Any

import pytest
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, InternalError, transaction

from apps.academics import services as academics
from apps.core.tenancy import tenant_atomic
from apps.examinations import selectors, services
from apps.examinations.models import (
    ExamStatus,
    GradingScheme,
    GradingSchemeVersion,
    Mark,
    MarkStatus,
    Paper,
)
from apps.module_registry import services as registry_services
from apps.students import services as students
from apps.tenancy.models import Institution, Membership
from tests.helpers import Api, Person, make_user
from tests.isolation.factories import grant_role, seed_tenant_roles, tenant_host

pytestmark = pytest.mark.django_db(databases=["default", "audit_durable"])
V1 = "/api/v1/examinations"
TODAY = dt.date.today()
PASSWORD = "Correct-Horse-9-Battery"
WRITTEN = [{"code": "written", "name": "Written", "full_marks": Decimal(100),
            "pass_marks": Decimal(33)}]  # fmt: skip


@pytest.fixture
def owner(org):
    person = make_user("exam-owner@example.com", mfa=True)
    grant_role(org.tenant, person.user, "tenant_owner")
    return person


@pytest.fixture
def world(org, owner):
    """North (school v4): the current year; class Six (main) with sections A and B; Maths and
    Science in A, Maths in B; the fixture teacher teaches Maths in A; Ana in A."""
    actor = owner.user
    with tenant_atomic(org.tenant):
        Institution.objects.filter(pk=org.north.pk).update(
            preset_code="school.general.v4", preset_version="4"
        )
        cache.clear()
        year = academics.create_year(
            actor=actor, institution=org.north, code="Y", name="Y",
            start_date=TODAY - dt.timedelta(days=100), end_date=TODAY + dt.timedelta(days=200),
        )  # fmt: skip
        six = academics.create_unit(
            actor=actor, institution=org.north, level_key="class", code="6", name="Six",
            campus=org.main,
        )  # fmt: skip
        a = academics.create_unit(
            actor=actor, institution=org.north, level_key="section", code="6A", name="A",
            parent=six, campus=org.main,
        )  # fmt: skip
        b = academics.create_unit(
            actor=actor, institution=org.north, level_key="section", code="6B", name="B",
            parent=six, campus=org.main,
        )  # fmt: skip
        maths = academics.create_subject(actor=actor, institution=org.north, code="M", name="Maths")
        sci = academics.create_subject(actor=actor, institution=org.north, code="S", name="Sci")
        a_maths = academics.create_offering(actor=actor, year=year, unit=a, subject=maths)
        a_sci = academics.create_offering(actor=actor, year=year, unit=a, subject=sci)
        b_maths = academics.create_offering(actor=actor, year=year, unit=b, subject=maths)
        academics.assign_teacher(
            actor=actor, offering=a_maths, membership=Membership.objects.get(user=org.teacher)
        )
        ana = students.create_student(
            actor=actor, institution=org.north, values={"name": "Ana"}, number="N-1"
        )
        students.enroll(actor=actor, student=ana, year=year, unit=a)
        [gpa5] = services.adopt_starting_schemes(actor=actor, institution=org.north)
    return {
        "year": year, "six": six, "a": a, "b": b, "maths": maths, "sci": sci,
        "a_maths": a_maths, "a_sci": a_sci, "b_maths": b_maths, "ana": ana, "gpa5": gpa5,
    }  # fmt: skip


def _exam(org, owner, w, **kw):
    fields: dict[str, Any] = {
        "actor": owner.user, "institution": org.north, "year": w["year"], "code": "T1",
        "name": "Term 1", "kind": "term", "start_date": TODAY + dt.timedelta(days=10),
        "units": [w["six"]], "scheme": w["gpa5"],
    }  # fmt: skip
    fields.update(kw)
    return services.create_exam(**fields)


def test_starting_schemes_are_adopted_once_as_editable_copies(org, owner, world):
    w = world
    with tenant_atomic(org.tenant):
        assert (w["gpa5"].code, w["gpa5"].kind, w["gpa5"].current_version) == ("gpa5", "gpa", 1)
        assert w["gpa5"].name_i18n["bn"] == "জিপিএ ৫ (খসড়া)"
        assert services.adopt_starting_schemes(actor=owner.user, institution=org.north) == []
        version = services.add_version(
            actor=owner.user, scheme=w["gpa5"],
            definition={**w["gpa5"].versions.get(number=1).definition, "pass": {}},
        )  # fmt: skip
        assert version.number == 2
        assert GradingScheme.objects.get(pk=w["gpa5"].pk).current_version == 2
        with pytest.raises(ValidationError) as bad:
            services.add_version(actor=owner.user, scheme=w["gpa5"], definition={"bands": []})
        assert "needs bands" in str(bad.value)
        with pytest.raises(ValidationError):  # duplicate code
            services.create_scheme(
                actor=owner.user, institution=org.north, code="gpa5", name="x",
                kind="pass_fail", definition={"pass_percent": "50"},
            )  # fmt: skip
        # The teacher holds no scheme permission.
        with pytest.raises(PermissionDenied):
            services.create_scheme(
                actor=org.teacher, institution=org.north, code="pf", name="x", kind="pass_fail",
                definition={"pass_percent": "50"},
            )  # fmt: skip


def test_exams_are_validated_on_creation(org, owner, world):
    w = world
    with tenant_atomic(org.tenant):
        exam = _exam(org, owner, w)
        assert exam.status == ExamStatus.DRAFT and exam.scheme_version.number == 1
        bad: list[dict[str, Any]] = [
            {"code": "T1"},  # duplicate in the year
            {"code": "X1", "start_date": TODAY + dt.timedelta(days=300)},  # after the year
            {"code": "X2", "end_date": TODAY},  # ends before it starts
            {"code": "X3", "units": []},
            {"code": "X4", "units": [w["six"], _south_unit(org, owner)]},
        ]
        for change in bad:
            with pytest.raises(ValidationError), transaction.atomic():
                _exam(org, owner, w, **change)
        # Campus admins hold exam.manage only for their campus: they can't manage exams.
        with pytest.raises(PermissionDenied):
            _exam(org, owner, w, code="C1", actor=org.campus_admin)


def _south_unit(org, owner):
    Institution.objects.filter(pk=org.south.pk).update(
        preset_code="school.general.v4", preset_version="4"
    )
    cache.clear()
    return academics.create_unit(
        actor=owner.user, institution=org.south, level_key="class", code="M1", name="M1"
    )


def test_components_papers_and_transitions(org, owner, world):
    w = world
    with tenant_atomic(org.tenant):
        exam = _exam(org, owner, w)
        with pytest.raises(ValidationError, match="components"):
            services.transition(actor=owner.user, exam=exam, to=ExamStatus.SCHEDULED)
        services.set_components(
            actor=owner.user, exam=exam,
            components=[*WRITTEN, {"code": "written", "name": "Written", "subject": w["maths"],
                                   "full_marks": Decimal(70), "pass_marks": Decimal(23)},
                        {"code": "mcq", "name": "MCQ", "subject": w["maths"],
                         "full_marks": Decimal(30)}],
        )  # fmt: skip
        with pytest.raises(ValidationError, match="twice"):
            services.set_components(actor=owner.user, exam=exam, components=WRITTEN * 2)
        with pytest.raises(ValidationError, match="papers"):
            services.transition(actor=owner.user, exam=exam, to=ExamStatus.SCHEDULED)
        created = services.add_papers(actor=owner.user, exam=exam)
        assert {p.offering_id for p in created} == {
            w["a_maths"].pk, w["a_sci"].pk, w["b_maths"].pk,
        }  # fmt: skip
        assert services.add_papers(actor=owner.user, exam=exam) == []  # idempotent
        services.transition(actor=owner.user, exam=exam, to=ExamStatus.SCHEDULED)
        version = GradingSchemeVersion.objects.get(pk=exam.scheme_version_id)
        assert version.frozen_at is not None
        with pytest.raises((IntegrityError, InternalError)), transaction.atomic():
            GradingSchemeVersion.objects.filter(pk=version.pk).update(definition={})
        with pytest.raises(ValidationError, match="only in draft"):
            services.update_exam(actor=owner.user, exam=exam, scheme=w["gpa5"])
        services.transition(actor=owner.user, exam=exam, to=ExamStatus.MARKS_OPEN)
        with pytest.raises(ValidationError, match="no longer be changed"):
            services.set_components(actor=owner.user, exam=exam, components=WRITTEN)
        with pytest.raises(ValidationError, match="can't go"):
            services.transition(actor=owner.user, exam=exam, to=ExamStatus.DRAFT)
        services.transition(actor=owner.user, exam=exam, to=ExamStatus.MARKS_CLOSED)
        services.transition(actor=owner.user, exam=exam, to=ExamStatus.MARKS_OPEN)


def test_an_exam_with_marks_never_returns_to_draft(org, owner, world):
    w = world
    with tenant_atomic(org.tenant):
        exam = _exam(org, owner, w)
        [component] = services.set_components(actor=owner.user, exam=exam, components=WRITTEN)
        services.add_papers(actor=owner.user, exam=exam, offerings=[w["a_maths"]])
        services.transition(actor=owner.user, exam=exam, to=ExamStatus.SCHEDULED)
        paper = Paper.objects.get(exam=exam)
        Mark.objects.create(
            institution_id=org.north.pk, exam=exam, paper=paper, student=w["ana"],
            component=component, full_marks=component.full_marks, marks=Decimal(50),
            status=MarkStatus.PRESENT,
        )  # fmt: skip
        with pytest.raises(ValidationError, match="Marks exist"):
            services.transition(actor=owner.user, exam=exam, to=ExamStatus.DRAFT)
        with pytest.raises(ValidationError):  # an offering outside the exam's units
            other = _exam(org, owner, w, code="T2", units=[w["a"]])
            services.add_papers(actor=owner.user, exam=other, offerings=[w["b_maths"]])


def test_composite_exams_need_weights_summing_to_100(org, owner, world):
    w = world
    with tenant_atomic(org.tenant):
        mid = _exam(org, owner, w, code="MID")
        final = _exam(org, owner, w, code="FIN")
        result = _exam(org, owner, w, code="RES", kind="composite")
        with pytest.raises(ValidationError, match="sum to 100"):
            services.set_parts(actor=owner.user, exam=result,
                               parts=[(mid, Decimal(30)), (final, Decimal(60))])  # fmt: skip
        with pytest.raises(ValidationError, match="non-composite"):
            services.set_parts(actor=owner.user, exam=result, parts=[(result, Decimal(100))])
        with pytest.raises(ValidationError, match="parts, not components"):
            services.set_components(actor=owner.user, exam=result, components=WRITTEN)
        services.set_parts(actor=owner.user, exam=result,
                           parts=[(mid, Decimal(30)), (final, Decimal(70))])  # fmt: skip
        services.transition(actor=owner.user, exam=result, to=ExamStatus.SCHEDULED)
        with pytest.raises(ValidationError, match="can't go"):
            services.transition(actor=owner.user, exam=result, to=ExamStatus.MARKS_OPEN)


def test_who_sees_exams(org, owner, world):
    """Teachers hold ``exam.view`` (plan §10): they see the institution's exams and schemes;
    the papers they may enter marks for are their offerings' (M4). Someone with only
    ``marks.enter`` sees only the exams with their papers; nobody sees another institution's."""
    w = world
    with tenant_atomic(org.tenant):
        mine = _exam(org, owner, w)
        services.add_papers(actor=owner.user, exam=mine, offerings=[w["a_maths"]])
        other = _exam(org, owner, w, code="T2")
        services.add_papers(actor=owner.user, exam=other, offerings=[w["b_maths"]])
        assert set(selectors.exams_in(org.teacher, org.north.pk)) == {mine, other}
        assert selectors.taught_offering_ids(org.teacher, org.north.pk) == {w["a_maths"].pk}
        assert set(selectors.exams_in(org.head, org.north.pk)) == {mine, other}
        assert list(selectors.exams_in(org.teacher, org.south.pk)) == []
        outsider = make_user("outsider@example.com").user
        assert selectors.visible_exam(outsider, mine.pk) is None
        assert selectors.visible_scheme(outsider, w["gpa5"].pk) is None


def _login(org, user) -> Api:
    api = Api(host=tenant_host(org.tenant))
    user.set_password(PASSWORD)
    user.save()
    api.login(Person(user=user, password=PASSWORD))
    return api


def _grant_modules(org, admin):
    for module in ("academics", "students", "examinations"):
        registry_services.set_override(
            actor=admin.user, tenant_id=org.tenant.id, module_code=module, kind="grant",
            reason="Pilot agreement for examinations",
        )  # fmt: skip


def test_the_setup_api(org, owner, admin, world, tenant_site):
    w = world
    _grant_modules(org, admin)
    controller = make_user("controller@example.com", mfa=True)
    grant_role(org.tenant, controller.user, "exam_controller", institution=org.north)
    api = Api(host=tenant_host(org.tenant))
    api.login(controller, expect="authenticated")
    listed = api.get(f"{V1}/schemes/", institution=str(org.north.pk))
    assert [r["code"] for r in listed.json()] == ["gpa5"], listed.content
    created = api.post(f"{V1}/exams/", {
        "institution": str(org.north.pk), "year": str(w["year"].pk), "code": "T1",
        "name": "Term 1", "kind": "term", "scheme": str(w["gpa5"].pk),
        "start_date": str(TODAY + dt.timedelta(days=10)), "units": [str(w["six"].pk)],
    })  # fmt: skip
    assert created.status_code == 201, created.content
    exam_id = created.json()["exam"]["id"]
    put = api.put(f"{V1}/exams/{exam_id}/components/", {"components": [
        {"code": "written", "name": "Written", "full_marks": "100", "pass_marks": "33"},
    ]})  # fmt: skip
    assert put.status_code == 200 and len(put.json()["components"]) == 1, put.content
    papers = api.post(f"{V1}/exams/{exam_id}/papers/", {})
    assert papers.status_code == 201 and len(papers.json()) == 3, papers.content
    paper_id = papers.json()[0]["id"]
    scheduled = api.patch(f"{V1}/papers/{paper_id}/",
                          {"date": str(TODAY + dt.timedelta(days=11)), "start_time": "10:00",
                           "duration_minutes": 120})  # fmt: skip
    assert scheduled.status_code == 200 and scheduled.json()["duration_minutes"] == 120
    moved = api.post(f"{V1}/exams/{exam_id}/transition/", {"to": "scheduled"})
    assert moved.json()["exam"]["status"] == "scheduled", moved.content
    bad = api.post(f"{V1}/exams/{exam_id}/transition/", {"to": "published"})
    assert bad.status_code == 400
    with tenant_atomic(org.tenant):
        definition = w["gpa5"].versions.get(number=1).definition
    preview = api.post(f"{V1}/schemes/preview/", {
        "kind": "gpa", "definition": definition,
        "subjects": [{"subject": "m", "marks": "80", "full_marks": "100"}],
    })  # fmt: skip
    assert (preview.json()["gpa"], preview.json()["grade"]) == ("5.00", "A+"), preview.content
    # The teacher reads exams and papers (exam.view) but can't change anything.
    teacher = _login(org, org.teacher)
    listed_exams = teacher.get(f"{V1}/exams/", institution=str(org.north.pk)).json()
    assert [e["id"] for e in listed_exams] == [exam_id]
    assert len(teacher.get(f"{V1}/exams/{exam_id}/papers/").json()) == 3
    pass_fail = {"institution": str(org.north.pk), "code": "pf", "name": "PF",
                 "kind": "pass_fail", "definition": {"pass_percent": "50"}}  # fmt: skip
    assert teacher.post(f"{V1}/schemes/", pass_fail).status_code == 404  # no scheme.manage
    assert teacher.post(f"{V1}/exams/{exam_id}/transition/", {"to": "draft"}).status_code == 403
    assert teacher.post(f"{V1}/exams/{exam_id}/papers/", {}).status_code == 404
    # Another tenant sees nothing.
    other = make_user("bravo-owner@example.com", mfa=True)
    bravo = tenant_site(slug="bravo")
    seed_tenant_roles(bravo)
    grant_role(bravo, other.user, "tenant_owner")
    stranger = Api(host=tenant_host(bravo))
    stranger.login(other, expect="authenticated")
    assert stranger.get(f"{V1}/exams/{exam_id}/").status_code in (403, 404)
    assert stranger.get(f"{V1}/schemes/{w['gpa5'].pk}/").status_code in (403, 404)


def test_the_scheme_and_exam_change_api(org, owner, admin, world):
    w = world
    _grant_modules(org, admin)
    api = Api(host=tenant_host(org.tenant))
    api.login(owner, expect="authenticated")
    inst = str(org.north.pk)
    created = api.post(f"{V1}/schemes/", {
        "institution": inst, "code": "pf", "name": "Pass/fail", "kind": "pass_fail",
        "name_i18n": {"bn": "পাস/ফেল"}, "definition": {"pass_percent": "50"},
    })  # fmt: skip
    assert created.status_code == 201 and created.json()["current_version"] == 1, created.content
    scheme_id = created.json()["id"]
    bad = api.post(f"{V1}/schemes/", {
        "institution": inst, "code": "pf2", "name": "x", "kind": "pass_fail", "definition": {},
    })  # fmt: skip
    assert bad.status_code == 400 and "pass_percent" in str(bad.json())
    version = api.post(
        f"{V1}/schemes/{scheme_id}/versions/", {"definition": {"pass_percent": "40"}}
    )
    assert version.status_code == 201 and version.json()["number"] == 2
    detail = api.get(f"{V1}/schemes/{scheme_id}/").json()
    assert [v["number"] for v in detail["versions"]] == [1, 2]
    assert api.post(f"{V1}/schemes/adopt/", {"institution": inst}).json() == []  # already has gpa5
    assert api.get(f"{V1}/schemes/{w['ana'].pk}/").status_code == 404
    assert api.get(f"{V1}/schemes/not-a-uuid/").status_code == 404
    with tenant_atomic(org.tenant):
        mid = _exam(org, owner, w, code="MID")
        final = _exam(org, owner, w, code="FIN")
        result = _exam(org, owner, w, code="RES", kind="composite")
    changed = api.patch(f"{V1}/exams/{mid.pk}/", {
        "name": "Midterm", "units": [str(w["a"].pk)], "scheme": scheme_id,
    })  # fmt: skip
    body = changed.json()
    assert changed.status_code == 200, changed.content
    assert (body["exam"]["name"], body["exam"]["units"]) == ("Midterm", [str(w["a"].pk)])
    assert body["exam"]["scheme"] == scheme_id and body["exam"]["scheme_version_number"] == 2
    assert api.patch(f"{V1}/exams/{mid.pk}/", {"units": [str(org.north.pk)]}).status_code == 400
    weights = [
        {"source_exam": str(mid.pk), "weight": "40"},
        {"source_exam": str(final.pk), "weight": "60"},
    ]
    parts = api.put(f"{V1}/exams/{result.pk}/parts/", {"parts": weights})
    assert parts.status_code == 200 and len(parts.json()["parts"]) == 2, parts.content
    listed = api.get(f"{V1}/exams/", institution=inst, year=str(w["year"].pk)).json()
    assert {e["code"] for e in listed} == {"MID", "FIN", "RES"}
    assert api.get(f"{V1}/exams/", institution=inst, year="nope").status_code == 404
    assert api.get(f"{V1}/exams/", institution=str(w["ana"].pk)).status_code == 404
    assert api.get(f"{V1}/exams/{w['ana'].pk}/").status_code == 404
    assert api.patch(f"{V1}/papers/{w['ana'].pk}/", {"date": None}).status_code == 404
    assert api.get(f"{V1}/exams/{result.pk}/").json()["can_manage"] is True
