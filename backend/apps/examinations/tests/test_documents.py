"""Exam documents and seat plans (Phase 9 M7b-M8; ADR-086, ADR-088 Q7): real PDFs in English and
Bengali through the sandbox and the file task; scope and relation checks; unpublishing withdraws;
expired documents are purged; seats are allocated by capacity and can mix classes."""

from __future__ import annotations

import datetime as dt
import subprocess
import tempfile
from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone

from apps.core.tenancy import tenant_atomic
from apps.examinations import documents, publication, seating
from apps.examinations.document_templates import default_template
from apps.examinations.models import Paper
from apps.examinations.tests.test_publication import PASSWORD, V1, _processed
from apps.files import documents as files_documents
from apps.files import storage
from apps.files.models import GeneratedDocument, StoredFile
from apps.files.tasks import purge_documents
from apps.module_registry import services as registry_services
from apps.timetable.models import Room
from tests.helpers import Api, Person, make_user
from tests.isolation.factories import grant_role, tenant_host

pytestmark = pytest.mark.django_db(databases=["default", "audit_durable"])


@pytest.fixture
def bucket(monkeypatch):
    objects: dict[str, bytes] = {}
    monkeypatch.setattr(storage, "put", lambda key, body, content_type: objects.update({key: body}))
    monkeypatch.setattr(storage, "delete", lambda key: objects.pop(key, None))
    return objects


def _ready(callbacks, make):
    """Queue a document and run its task (on commit, eagerly)."""
    with callbacks(execute=True):
        row = make()
    row = GeneratedDocument.objects.get(pk=row.pk)
    assert row.status == "ready", row.error
    assert row.html == ""  # cleared once laid out
    return row


def _pdf(bucket, row) -> bytes:
    body: bytes = bucket[StoredFile.objects.get(pk=row.file_id).key]
    assert body.startswith(b"%PDF-")
    return body


def _assert_fonts(data: bytes, locale: str) -> None:
    """The labels are set in the bundled font of their script, never a system fallback."""
    with tempfile.NamedTemporaryFile(suffix=".pdf") as file:
        file.write(data)
        file.flush()
        fonts = subprocess.run(  # noqa: S603 - fixed arguments, our own file
            ["pdffonts", file.name],  # noqa: S607
            check=True,
            capture_output=True,
            text=True,
        ).stdout
    family = {"en": "ERP-Latin", "bn": "ERP-Bengali", "ar": "ERP-Arabic"}[locale]
    assert family in fonts and "DejaVu" not in fonts, fonts


@pytest.mark.parametrize("locale", ["en", "bn", "ar"])
def test_staff_documents_render(
    org,
    owner,
    two,
    family,
    bucket,
    django_capture_on_commit_callbacks,
    locale,
):
    w, actor = two, owner.user
    later = django_capture_on_commit_callbacks
    with tenant_atomic(org.tenant):
        exam, run = _processed(org, owner, w)
        room = Room.objects.create(institution_id=org.north.pk, code="R1", name="101", capacity=30)
        Paper.objects.filter(exam=exam).update(
            date=exam.start_date, start_time=dt.time(10, 0), room_ref=room.pk
        )
        ana = w["ana"]
        exam.refresh_from_db()
        for make in (
            lambda: documents.report_cards(actor=actor, run=run, locale=locale),
            lambda: documents.tabulation_sheet(actor=actor, run=run, locale=locale),
            lambda: documents.admit_cards(actor=actor, exam=exam, locale=locale),
            lambda: documents.seat_plan_document(
                actor=actor, exam=exam, date=exam.start_date, room_ids=[room.pk], locale=locale
            ),
        ):
            _assert_fonts(_pdf(bucket, _ready(later, make)), locale)
        with pytest.raises(ValidationError, match="nothing to print"):
            documents.transcript(actor=actor, student=ana, locale=locale)  # not published yet
        publication.publish(actor=actor, run=run)
        row = _ready(later, lambda: documents.transcript(actor=actor, student=ana, locale=locale))
        _assert_fonts(_pdf(bucket, row), locale)
        csv = documents.tabulation_csv(actor=actor, run=run)
        assert "Ana" in csv and "position_section" in csv
        # the requester only, while they still hold the permission
        assert files_documents.visible_document(actor, row.pk) is not None
        assert files_documents.visible_document(org.teacher, row.pk) is None
        assert files_documents.download_url(row)


def test_arabic_keeps_left_to_right_values_in_order():
    source = default_template("examinations.report_card", "ar")
    assert source.startswith('<div dir="rtl" lang="ar">')
    assert "\u200e{{ s.letter }}\u200e" in source and "\u200e{{ issued_on }}\u200e" in source
    assert "\u200e{{ name }}" not in source  # names keep their own direction
    assert "\u200e" not in default_template("examinations.report_card", "bn")


def test_every_default_template_parses():
    from apps.customization.templates_engine import check_source

    for locale in ("en", "bn", "ar"):
        for kind in ("report_card", "transcript", "admit_card", "tabulation_sheet", "seat_plan"):
            source = default_template(f"examinations.{kind}", locale)
            check_source(source, html=True)
            assert "[name]" not in source


def test_only_the_members_own_students_and_codes(org, owner, two, bucket):
    w = two
    advisor = make_user("adv-docs@example.com").user
    grant_role(org.tenant, advisor, "class_teacher")
    with tenant_atomic(org.tenant):
        _, run = _processed(org, owner, w)
        with pytest.raises(PermissionDenied):
            documents.report_cards(actor=org.teacher, run=run)
        # an advisor of nothing sees no students
        assert documents.allowed_students(advisor, org.north.pk) == set()
        with pytest.raises(ValidationError, match="nothing to print"):
            documents.report_cards(actor=advisor, run=run)
        assert documents.allowed_students(owner.user, org.north.pk) is None


def test_families_get_only_published_documents_and_unpublishing_withdraws(
    org,
    owner,
    two,
    family,
    bucket,
    django_capture_on_commit_callbacks,
):
    w, rina = two, family["rina"]
    with tenant_atomic(org.tenant):
        exam, run = _processed(org, owner, w)
        ask = {"actor": rina, "student_id": w["ana"].pk, "kind": "report_card", "exam_id": exam.pk}
        assert documents.family_document(**ask) is None  # not published
        run = publication.publish(actor=owner.user, run=run)
        assert documents.family_document(**{**ask, "student_id": w["bo"].pk}) is None  # not hers
        row = _ready(django_capture_on_commit_callbacks, lambda: documents.family_document(**ask))
        assert row.expires_at < timezone.now() + timedelta(days=2)
        assert files_documents.visible_document(rina, row.pk) is not None
        publication.unpublish(actor=owner.user, run=run, reason="Correction")
        assert files_documents.visible_document(rina, row.pk) is None
        assert documents.family_document(**ask) is None


def test_expired_documents_are_purged(org, owner, two, bucket, django_capture_on_commit_callbacks):
    with tenant_atomic(org.tenant):
        _, run = _processed(org, owner, two)
        row = _ready(
            django_capture_on_commit_callbacks,
            lambda: documents.report_cards(actor=owner.user, run=run),
        )
        GeneratedDocument.objects.filter(pk=row.pk).update(expires_at=timezone.now())
    assert bucket
    assert purge_documents.apply(kwargs={"tenant_id": str(org.tenant.id)}).get() == 1
    assert not bucket
    with tenant_atomic(org.tenant):
        assert not GeneratedDocument.objects.exists()
        assert not StoredFile.objects.filter(purpose="files.document").exists()


def test_seats_follow_capacity_roll_order_and_class_mixing():
    people = [
        seating.Candidate(f"{g}{n}", g, str(n), f"{g}{n}") for g in ("A", "B") for n in (2, 10, 1)
    ]
    rooms = [seating.Room("1", "101", 4), seating.Room("2", "102", 4), seating.Room("3", "103", 4)]
    plain = seating.allocate(people, rooms)
    assert [c.student for _, c in plain[0]["seats"]] == ["A1", "A2", "A10", "B1"]
    assert len(plain) == 2  # the third room is not needed
    mixed = seating.allocate(people, rooms, mix=True)
    assert [c.student for _, c in mixed[0]["seats"]] == ["A1", "B1", "A2", "B2"]
    assert [n for n, _ in mixed[1]["seats"]] == [1, 2]
    with pytest.raises(seating.SeatingError, match="need seats"):
        seating.allocate(people, rooms[:1])
    with pytest.raises(seating.SeatingError, match="capacity"):
        seating.allocate(people, [seating.Room("x", "Hall", None)])
    with pytest.raises(seating.SeatingError):
        seating.allocate(people, [])


def test_the_document_apis(
    org,
    owner,
    admin,
    two,
    family,
    bucket,
    django_capture_on_commit_callbacks,
):
    w = two
    for module in ("academics", "students", "examinations", "parent_portal", "timetable"):
        registry_services.set_override(
            actor=admin.user, tenant_id=org.tenant.id, module_code=module, kind="grant",
            reason="Pilot agreement for examinations",
        )  # fmt: skip
    with tenant_atomic(org.tenant):
        exam, run = _processed(org, owner, w)
        room = Room.objects.create(institution_id=org.north.pk, code="R1", name="101", capacity=30)
        Paper.objects.filter(exam=exam).update(date=exam.start_date)
    controller = make_user("docs-controller@example.com", mfa=True)
    grant_role(org.tenant, controller.user, "exam_controller", institution=org.north)
    api = Api(host=tenant_host(org.tenant))
    api.login(controller, expect="authenticated")
    with django_capture_on_commit_callbacks(execute=True):
        asked = api.post(f"{V1}/documents/", {"kind": "report_card", "run": str(run.pk)})
    assert asked.status_code == 202, asked.content
    state = api.get(f"/api/v1/files/documents/{asked.json()['id']}/")
    assert state.status_code == 200 and state.json()["status"] == "ready", state.content
    assert state.json()["url"]
    assert api.post(f"{V1}/documents/", {"kind": "report_card"}).status_code == 400
    rooms = api.get(f"{V1}/exams/{exam.pk}/rooms/")
    assert [r["name"] for r in rooms.json()] == ["101"], rooms.content
    plan = api.post(
        f"{V1}/exams/{exam.pk}/seat-plan/",
        {"date": exam.start_date.isoformat(), "rooms": [str(room.pk)]},
    )
    assert [s["name"] for s in plan.json()[0]["seats"]] == ["Ana", "Bo"], plan.content
    csv = api.get(f"{V1}/runs/{run.pk}/tabulation.csv")
    assert csv.status_code == 200 and b"Ana" in csv.content
    with tenant_atomic(org.tenant):
        publication.publish(actor=owner.user, run=run)
    rina = Api(host=tenant_host(org.tenant))
    family["rina"].set_password(PASSWORD)
    family["rina"].save()
    rina.login(Person(user=family["rina"], password=PASSWORD))
    assert (
        rina.post(f"{V1}/documents/", {"kind": "report_card", "run": str(run.pk)}).status_code
        == 403
    )
    mine = f"{V1}/portal/students/{w['ana'].pk}/documents/"
    body = {"kind": "report_card", "exam": str(exam.pk), "locale": "bn"}
    with django_capture_on_commit_callbacks(execute=True):
        queued = rina.post(mine, body)
    assert queued.status_code == 202, queued.content
    path = f"/api/v1/files/documents/{queued.json()['id']}/"
    assert rina.get(path).json()["status"] == "ready"
    assert api.get(path).status_code == 404  # someone else's document
    other = f"{V1}/portal/students/{w['bo'].pk}/documents/"
    assert rina.post(other, body).status_code == 404
