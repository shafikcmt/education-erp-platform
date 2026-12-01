"""Marks entry and moderation (Phase 9 M4; ADR-084): subject teachers enter their own papers
while marks are open; stale saves get 409; submit needs a complete sheet; moderators adjust with
a reason, lock and unlock (step-up at the API); a published workflow gates locking; subject
component overrides; CSV export and import; who sees which sheet."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Any

import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from apps.core.tenancy import tenant_atomic
from apps.customization import services as config
from apps.customization import workflows
from apps.customization.scopes import ConfigScope
from apps.examinations import marks, services
from apps.examinations.models import ExamStatus, Mark, Paper, PaperState
from apps.module_registry import services as registry_services
from apps.students import services as students
from tests.helpers import Api, Person, make_user
from tests.isolation.factories import grant_role, tenant_host

pytestmark = pytest.mark.django_db(databases=["default", "audit_durable"])
V1 = "/api/v1/examinations"
TODAY = dt.date.today()
PASSWORD = "Correct-Horse-9-Battery"


@pytest.fixture
def open_exam(org, owner, world):
    """Term 1 with an exam-wide written (100, pass 33), a Maths override written (70, pass 23)
    plus MCQ (30); papers for Maths and Science in A; marks open. Bo joins A too."""
    w = world
    with tenant_atomic(org.tenant):
        bo = students.create_student(
            actor=owner.user, institution=org.north, values={"name": "Bo"}, number="N-2"
        )
        students.enroll(actor=owner.user, student=bo, year=w["year"], unit=w["a"])
        exam = services.create_exam(
            actor=owner.user, institution=org.north, year=w["year"], code="T1", name="Term 1",
            kind="term", start_date=TODAY + dt.timedelta(days=10), units=[w["six"]],
            scheme=w["gpa5"],
        )  # fmt: skip
        services.set_components(
            actor=owner.user, exam=exam,
            components=[
                {"code": "written", "name": "Written", "full_marks": Decimal(100),
                 "pass_marks": Decimal(33)},
                {"code": "written", "name": "Written", "subject": w["maths"],
                 "full_marks": Decimal(70), "pass_marks": Decimal(23)},
                {"code": "mcq", "name": "MCQ", "subject": w["maths"], "full_marks": Decimal(30)},
            ],
        )  # fmt: skip
        services.add_papers(actor=owner.user, exam=exam, offerings=[w["a_maths"], w["a_sci"]])
        services.transition(actor=owner.user, exam=exam, to=ExamStatus.SCHEDULED)
        services.transition(actor=owner.user, exam=exam, to=ExamStatus.MARKS_OPEN)
        maths = Paper.objects.get(exam=exam, offering=w["a_maths"])
        sci = Paper.objects.get(exam=exam, offering=w["a_sci"])
    return {"exam": exam, "maths": maths, "sci": sci, "bo": bo}


def _codes(paper: Paper) -> dict[str, Any]:
    return {c.code: c for c in marks.components_for(paper)}


def _full(w: dict[str, Any], e: dict[str, Any], paper: Paper, values: dict[str, str]) -> list:
    """Entries for Ana and Bo in every component of ``paper`` (``values``: code -> marks)."""
    comps = _codes(paper)
    return [
        {"student": s.pk, "component": comps[code].pk, "marks": Decimal(v)}
        for s in (w["ana"], e["bo"])
        for code, v in values.items()
    ]


def test_subject_components_override_the_exam_wide_ones(org, open_exam):
    with tenant_atomic(org.tenant):
        maths = _codes(open_exam["maths"])
        sci = _codes(open_exam["sci"])
    assert {c: m.full_marks for c, m in maths.items()} == {"written": 70, "mcq": 30}
    assert {c: m.full_marks for c, m in sci.items()} == {"written": 100}


def test_the_teacher_enters_saves_with_a_version_and_submits(org, owner, world, open_exam):
    w, e = world, open_exam
    with tenant_atomic(org.tenant):
        paper = e["maths"]
        comps = _codes(paper)
        entries = [{"student": w["ana"].pk, "component": comps["written"].pk, "marks": "56"}]
        paper = marks.save(actor=org.teacher, paper=paper, version=1, entries=entries)
        assert paper.version == 2 and paper.entered_by_id is not None
        with pytest.raises(marks.StaleSheet):
            marks.save(actor=org.teacher, paper=paper, version=1, entries=entries)
        bad: list[dict[str, Any]] = [
            {"student": w["ana"].pk, "component": comps["written"].pk, "marks": "70.50"},
            {"student": w["ana"].pk, "component": _codes(e["sci"])["written"].pk, "marks": "5"},
            {"student": owner.user.pk, "component": comps["written"].pk, "marks": "5"},
            {"student": w["ana"].pk, "component": comps["mcq"].pk, "marks": None},
        ]
        for entry in bad:
            with pytest.raises(ValidationError):
                marks.save(actor=org.teacher, paper=paper, version=2, entries=[entry])
        with pytest.raises(ValidationError, match="Every student"):
            marks.submit(actor=org.teacher, paper=paper, version=2)
        everything = _full(w, e, paper, {"written": "56", "mcq": "24"})
        everything[-1] = {"student": e["bo"].pk, "component": comps["mcq"].pk,
                          "status": "absent", "marks": None}  # fmt: skip
        paper = marks.save(actor=org.teacher, paper=paper, version=2, entries=everything)
        paper = marks.submit(actor=org.teacher, paper=paper, version=3)
        assert paper.state == PaperState.SUBMITTED
        assert Mark.objects.get(paper=paper, student=e["bo"], component=comps["mcq"]).status \
            == "absent"  # fmt: skip
        # Submitted: the teacher can no longer change it.
        with pytest.raises(PermissionDenied):
            marks.save(actor=org.teacher, paper=paper, version=4, entries=entries)


def test_only_the_offerings_teacher_enters_and_only_while_marks_are_open(org, owner, world,
                                                                          open_exam):  # fmt: skip
    w, e = world, open_exam
    with tenant_atomic(org.tenant):
        sci = e["sci"]
        entry = [{"student": w["ana"].pk, "component": _codes(sci)["written"].pk, "marks": "50"}]
        with pytest.raises(PermissionDenied):  # the teacher does not teach Science
            marks.save(actor=org.teacher, paper=sci, version=1, entries=entry)
        assert marks.can_view(org.teacher, sci) is False
        services.transition(actor=owner.user, exam=e["exam"], to=ExamStatus.MARKS_CLOSED)
        maths = e["maths"]
        entry = [{"student": w["ana"].pk, "component": _codes(maths)["mcq"].pk, "marks": "5"}]
        with pytest.raises(PermissionDenied):  # closed: only moderators
            marks.save(actor=org.teacher, paper=maths, version=1, entries=entry)
        marks.save(actor=owner.user, paper=maths, version=1, entries=entry)


def test_moderation_reason_lock_and_unlock(org, owner, world, open_exam):
    w, e = world, open_exam
    with tenant_atomic(org.tenant):
        paper = e["maths"]
        paper = marks.save(actor=org.teacher, paper=paper, version=1,
                           entries=_full(w, e, paper, {"written": "40", "mcq": "20"}))  # fmt: skip
        paper = marks.submit(actor=org.teacher, paper=paper, version=2)
        fix = [{"student": w["ana"].pk, "component": _codes(paper)["written"].pk, "marks": "45"}]
        with pytest.raises(ValidationError, match="reason"):
            marks.save(actor=owner.user, paper=paper, version=3, entries=fix)
        paper = marks.save(actor=owner.user, paper=paper, version=3, entries=fix,
                           reason="Re-check of page 2")  # fmt: skip
        assert paper.state == PaperState.MODERATED
        with pytest.raises(PermissionDenied):
            marks.lock(actor=org.teacher, paper=paper, version=4)
        paper = marks.lock(actor=owner.user, paper=paper, version=4)
        assert paper.state == PaperState.LOCKED and paper.locked_at is not None
        with pytest.raises(ValidationError, match="locked"):
            marks.save(actor=owner.user, paper=paper, version=5, entries=fix, reason="x")
        with pytest.raises(ValidationError, match="reason"):
            marks.unlock(actor=owner.user, paper=paper, reason=" ")
        paper = marks.unlock(actor=owner.user, paper=paper, reason="Appeal accepted")
        assert paper.state == PaperState.MODERATED


def test_a_published_workflow_gates_locking(org, owner, world, open_exam):
    w, e = world, open_exam
    spec = {
        "states": [{"key": "submitted", "labels": {"en": "Submitted"}},
                   {"key": "reviewed", "labels": {"en": "Reviewed"}, "final": True}],
        "initial": "submitted", "start_permission": "examinations.marks.enter",
        "transitions": [{"key": "review", "from": ["submitted"], "to": "reviewed",
                         "labels": {"en": "Review"},
                         "permission": "examinations.marks.moderate"}],
    }  # fmt: skip
    with tenant_atomic(org.tenant):
        workflows.save_workflow_draft(actor=owner.user, key="marks_review", name="Review",
                                      subject="examinations.marks_sheet", spec=spec)  # fmt: skip
        workflows.publish_workflow(actor=owner.user, key="marks_review")
        scope = ConfigScope(org.north.pk)
        config.save_draft(actor=owner.user, scope=scope,
                          data={"examinations.marks_workflow": "marks_review"})  # fmt: skip
        config.publish(actor=owner.user, scope=scope)
        scores = _full(w, e, e["maths"], {"written": "60", "mcq": "25"})
        paper = marks.save(actor=org.teacher, paper=e["maths"], version=1, entries=scores)
        paper = marks.submit(actor=org.teacher, paper=paper, version=2)
        assert paper.workflow_instance_id is not None
        with pytest.raises(ValidationError, match="workflow first"):
            marks.lock(actor=owner.user, paper=paper, version=3)
        workflows.transition(actor=owner.user, instance_id=paper.workflow_instance_id,
                             transition_key="review")  # fmt: skip
        assert marks.lock(actor=owner.user, paper=paper, version=3).state == PaperState.LOCKED


def test_csv_export_and_import(org, owner, world, open_exam):
    e = open_exam
    with tenant_atomic(org.tenant):
        paper, exam = e["maths"], e["exam"]
        text = marks.export_csv(paper, exam)
        assert text.splitlines()[0] == "number,roll,name,written,mcq"
        upload = "number,written,mcq\nN-1,56,24\nN-2,absent,12.5\n"
        entries = marks.parse_csv(paper, exam, upload)
        paper = marks.save(actor=org.teacher, paper=paper, version=1, entries=entries)
        exported = marks.export_csv(paper, exam).splitlines()
        assert exported[1].endswith(",56.00,24.00") and exported[2].endswith(",absent,12.50")
        with pytest.raises(ValidationError) as bad:
            marks.parse_csv(paper, exam, "number,written\nN-9,5\nN-1,five\n")
        assert "line 2: unknown student number" in str(bad.value)
        assert "line 3: written is not a number" in str(bad.value)
        with pytest.raises(ValidationError, match="Unknown columns"):
            marks.parse_csv(paper, exam, "number,essay\nN-1,5\n")


def _login(org, user) -> Api:
    api = Api(host=tenant_host(org.tenant))
    user.set_password(PASSWORD)
    user.save()
    api.login(Person(user=user, password=PASSWORD))
    return api


def test_the_marks_api(org, owner, admin, world, open_exam):
    w, e = world, open_exam
    for module in ("academics", "students", "examinations"):
        registry_services.set_override(
            actor=admin.user, tenant_id=org.tenant.id, module_code=module, kind="grant",
            reason="Pilot agreement for examinations",
        )  # fmt: skip
    teacher = _login(org, org.teacher)
    mine = teacher.get(f"{V1}/papers/mine/").json()
    assert [p["id"] for p in mine] == [str(e["maths"].pk)], mine
    paper_id = str(e["maths"].pk)
    sheet = teacher.get(f"{V1}/papers/{paper_id}/marks/").json()
    assert [r["name"] for r in sheet["rows"]] == ["Ana", "Bo"] and sheet["can_enter"] is True
    comp = {c["code"]: c["id"] for c in sheet["components"]}
    pairs = (("written", "50"), ("mcq", "20"))
    entries = [
        {"student": str(s.pk), "component": comp[code], "marks": v}
        for s in (w["ana"], e["bo"])
        for code, v in pairs
    ]
    saved = teacher.post(f"{V1}/papers/{paper_id}/marks/save/", {"version": 1, "entries": entries})
    assert saved.status_code == 200 and saved.json()["paper"]["version"] == 2, saved.content
    stale = teacher.post(f"{V1}/papers/{paper_id}/marks/save/", {"version": 1, "entries": entries})
    assert stale.status_code == 409 and stale.json()["code"] == "stale_sheet"
    over = [{**entries[0], "marks": "71"}]
    assert teacher.post(f"{V1}/papers/{paper_id}/marks/save/",
                        {"version": 2, "entries": over}).status_code == 400  # fmt: skip
    csv = teacher.get(f"{V1}/papers/{paper_id}/marks/csv/")
    assert csv.status_code == 200 and csv["Content-Type"].startswith("text/csv")
    imported = teacher.post(f"{V1}/papers/{paper_id}/marks/import/",
                            {"version": 2, "csv": "number,mcq\nN-1,21\n"})  # fmt: skip
    assert imported.status_code == 200 and imported.json()["paper"]["version"] == 3
    submitted = teacher.post(f"{V1}/papers/{paper_id}/marks/submit/", {"version": 3})
    assert submitted.json()["paper"]["state"] == "submitted", submitted.content
    assert teacher.get(f"{V1}/papers/{e['sci'].pk}/marks/").status_code == 404
    assert teacher.post(f"{V1}/papers/{paper_id}/marks/lock/", {"version": 4}).status_code == 403
    # The controller locks, then unlocks only after a fresh step-up.
    controller = make_user("marks-controller@example.com", mfa=True)
    grant_role(org.tenant, controller.user, "exam_controller", institution=org.north)
    head = Api(host=tenant_host(org.tenant))
    head.login(controller, expect="authenticated")
    locked = head.post(f"{V1}/papers/{paper_id}/marks/lock/", {"version": 4})
    assert locked.json()["paper"]["state"] == "locked", locked.content
    no_step_up = head.post(f"{V1}/papers/{paper_id}/marks/unlock/", {"reason": "Appeal"})
    assert no_step_up.status_code == 403 and no_step_up.json()["code"] == "step_up_required"
    head.step_up(controller)
    unlocked = head.post(f"{V1}/papers/{paper_id}/marks/unlock/", {"reason": "Appeal"})
    assert unlocked.json()["paper"]["state"] == "moderated", unlocked.content
    assert head.get(f"{V1}/papers/not-a-uuid/marks/").status_code == 404
