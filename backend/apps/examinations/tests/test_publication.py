"""Publishing results and the family view (Phase 9 M6; ADR-085, plan §7): only final, fresh runs
publish; one live publication; the first publication notifies students and guardians once;
unpublishing hides the result; CGPA follows publication; the portal shows only one's own or
one's children's published results; publish and unpublish need step-up at the API."""

from __future__ import annotations

from decimal import Decimal

import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from apps.academics.models import Offering
from apps.core.tenancy import tenant_atomic
from apps.examinations import marks, processing, publication
from apps.examinations.models import Cumulative, ExamStatus, Paper, ResultRun
from apps.examinations.tests.helpers import enter, make_exam
from apps.module_registry import services as registry_services
from apps.notifications_core.models import Notification
from apps.students import services as students
from apps.students.models import Guardian, Student
from apps.tenancy.models import Membership
from tests.helpers import Api, Person, make_user
from tests.isolation.factories import grant_role, tenant_host

pytestmark = pytest.mark.django_db(databases=["default", "audit_durable"])
V1 = "/api/v1/examinations"
PASSWORD = "Correct-Horse-9-Battery"
SCORES = {"ana": {"maths": "85", "sci": "75"}, "bo": {"maths": "40", "sci": "30"}}


@pytest.fixture
def family(org, owner, two):
    """Rina (Ana's mother) with a login who receives notices; Ana herself has a login."""
    rina = make_user("rina-results@example.com").user
    grant_role(org.tenant, rina, "guardian")
    ana_login = make_user("ana-results@example.com").user
    grant_role(org.tenant, ana_login, "student")
    with tenant_atomic(org.tenant):
        link = students.link_guardian(actor=owner.user, student=two["ana"], relation="mother",
                                      values={"name": "Rina", "phone": "01711000020"})  # fmt: skip
        Guardian.objects.filter(pk=link.guardian_id).update(
            membership=Membership.objects.get(user=rina)
        )
        Student.objects.filter(pk=two["ana"].pk).update(
            membership=Membership.objects.get(user=ana_login)
        )
    return {"rina": rina, "ana": ana_login}


def _processed(org, owner, w, kind: str = "term"):
    exam = make_exam(org, owner, w, "T1", kind=kind)
    enter(org, owner, w, exam, SCORES)
    from apps.examinations import services

    services.transition(actor=owner.user, exam=exam, to=ExamStatus.MARKS_CLOSED)
    return exam, processing.process(actor=owner.user, exam=exam)


def _notes(user) -> int:
    return Notification.objects.filter(membership__user=user, kind="examinations.result").count()


def test_only_final_fresh_runs_publish_and_families_are_told_once(
    org, owner, two, family, django_capture_on_commit_callbacks
):
    w = two
    with tenant_atomic(org.tenant):
        exam, run = _processed(org, owner, w)
        draft = ResultRun.objects.create(
            institution_id=org.north.pk, exam=exam, number=99, status="done", draft=True,
            scheme_version_id=exam.scheme_version_id,
        )  # fmt: skip
        with pytest.raises(ValidationError, match="final run"):
            publication.publish(actor=owner.user, run=draft)
        with pytest.raises(PermissionDenied):
            publication.publish(actor=org.teacher, run=run)
        with django_capture_on_commit_callbacks(execute=True):
            run = publication.publish(actor=owner.user, run=run)
        exam.refresh_from_db()
        assert exam.status == ExamStatus.PUBLISHED and run.published_at is not None
        assert (_notes(family["rina"]), _notes(family["ana"])) == (1, 1)
        with pytest.raises(ValidationError, match="already published"):
            publication.publish(actor=owner.user, run=run)
        # An appeal: a fresh run, then Science is unlocked and re-locked: that run is stale.
        fresh = processing.process(actor=owner.user, exam=exam)
        paper = Paper.objects.get(exam=exam, offering=w["a_sci"])
        paper = marks.unlock(actor=owner.user, paper=paper, reason="Appeal")
        marks.lock(actor=owner.user, paper=paper, version=paper.version)
        with pytest.raises(ValidationError, match="Marks changed"):
            publication.publish(actor=owner.user, run=fresh)
        newer = processing.process(actor=owner.user, exam=exam)
        with django_capture_on_commit_callbacks(execute=True):
            publication.publish(actor=owner.user, run=newer)
        run.refresh_from_db()
        assert run.unpublished_at is not None and "Superseded" in run.unpublish_reason
        assert _notes(family["rina"]) == 1  # republishing does not notify again


def test_unpublishing_hides_results_and_cgpa_follows(org, owner, two, family):
    w = two
    with tenant_atomic(org.tenant):
        Offering.objects.filter(pk=w["a_maths"].pk).update(credits=Decimal(3))
        Offering.objects.filter(pk=w["a_sci"].pk).update(credits=Decimal(1))
        exam, run = _processed(org, owner, w)
        assert publication.published_results(family["rina"], w["ana"].pk)["results"] == []
        publication.publish(actor=owner.user, run=run)
        seen = publication.published_results(family["rina"], w["ana"].pk)
        [result] = seen["results"]
        assert (result["grade"], result["gpa"], seen["cgpa"]) == (
            "A", Decimal("4.75"), Decimal("4.75"),  # credit-weighted: (5 x 3 + 4 x 1) / 4
        )  # fmt: skip
        assert {s["name"] for s in result["subjects"]} == {"Maths", "Sci"}
        assert result["positions"] == {"section": 1, "class": 1}
        # Ana sees her own; Rina sees her child's; nobody else sees anything.
        assert publication.published_results(family["ana"], w["ana"].pk) is not None
        assert publication.published_results(family["rina"], w["bo"].pk) is None
        assert publication.published_results(org.teacher, w["ana"].pk) is None
        with pytest.raises(ValidationError, match="reason"):
            publication.unpublish(actor=owner.user, run=run, reason=" ")
        publication.unpublish(actor=owner.user, run=run, reason="Wrong scheme")
        exam.refresh_from_db()
        assert exam.status == ExamStatus.PROCESSED
        assert publication.published_results(family["rina"], w["ana"].pk)["results"] == []
        assert not Cumulative.objects.filter(student=w["ana"]).exists()
        with pytest.raises(ValidationError, match="not published"):
            publication.unpublish(actor=owner.user, run=run, reason="Again")


def test_the_publication_and_portal_api(org, owner, admin, two, family):
    w = two
    for module in ("academics", "students", "examinations", "parent_portal"):
        registry_services.set_override(
            actor=admin.user, tenant_id=org.tenant.id, module_code=module, kind="grant",
            reason="Pilot agreement for examinations",
        )  # fmt: skip
    with tenant_atomic(org.tenant):
        _, run = _processed(org, owner, w)
    controller = make_user("publish-controller@example.com", mfa=True)
    grant_role(org.tenant, controller.user, "exam_controller", institution=org.north)
    api = Api(host=tenant_host(org.tenant))
    api.login(controller, expect="authenticated")
    no_step_up = api.post(f"{V1}/runs/{run.pk}/publish/")
    assert no_step_up.status_code == 403 and no_step_up.json()["code"] == "step_up_required"
    api.step_up(controller)
    published = api.post(f"{V1}/runs/{run.pk}/publish/")
    assert published.status_code == 200 and published.json()["published_at"], published.content
    rina = Api(host=tenant_host(org.tenant))
    family["rina"].set_password(PASSWORD)
    family["rina"].save()
    rina.login(Person(user=family["rina"], password=PASSWORD))
    mine = rina.get(f"{V1}/portal/students/{w['ana'].pk}/")
    assert mine.status_code == 200 and mine.json()["results"][0]["grade"] == "A", mine.content
    assert rina.get(f"{V1}/portal/students/{w['bo'].pk}/").status_code == 404
    assert rina.get(f"{V1}/portal/students/not-a-uuid/").status_code == 404
    assert rina.get(f"{V1}/runs/{run.pk}/").status_code == 403
    unpublished = api.post(f"{V1}/runs/{run.pk}/unpublish/", {"reason": "Correction"})
    assert unpublished.json()["unpublished_at"], unpublished.content
    assert rina.get(f"{V1}/portal/students/{w['ana'].pk}/").json()["results"] == []
