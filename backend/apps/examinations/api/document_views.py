"""Exam documents and seat plans API (Phase 9 M7b-M8; ADR-086). Tenant host only, module
``examinations``.

``examinations.document.generate`` queues staff documents; families queue only their own or
their children's published report cards and transcripts. The answer is a document to poll at
``/files/documents/{id}/``. Hidden rows answer 404.
"""

from __future__ import annotations

import uuid
from typing import Any

from django.core.exceptions import ValidationError
from django.http import HttpResponse
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.exceptions import NotFound
from rest_framework.request import Request
from rest_framework.response import Response

from apps.examinations import documents, selectors
from apps.examinations.api.run_views import _run
from apps.examinations.api.views import ExaminationsView, _actor, _exam, _valid
from apps.examinations.models import Exam
from apps.files.api.serializers import GeneratedDocumentSerializer
from apps.identity.api.utils import service_errors
from apps.students.models import Student
from apps.students.selectors import holds_in_institution
from apps.tenancy.api.permissions import HasTenantAnyPermission

TAGS = ["examinations"]
KINDS = ["report_card", "transcript", "admit_card", "tabulation_sheet", "seat_plan"]


class SeatPlanRequestSerializer(serializers.Serializer[Any]):
    date = serializers.DateField()
    start_time = serializers.TimeField(required=False, allow_null=True)
    rooms = serializers.ListField(child=serializers.UUIDField(), min_length=1, max_length=50)
    mix = serializers.BooleanField(default=False)
    locale = serializers.CharField(max_length=5, default="en")


class DocumentRequestSerializer(serializers.Serializer[Any]):
    kind = serializers.ChoiceField(choices=KINDS)
    run = serializers.UUIDField(required=False)
    exam = serializers.UUIDField(required=False)
    student = serializers.UUIDField(required=False)
    unit = serializers.UUIDField(required=False)
    template = serializers.CharField(required=False, max_length=64, allow_blank=True)
    locale = serializers.CharField(max_length=5, default="en")
    date = serializers.DateField(required=False)
    start_time = serializers.TimeField(required=False, allow_null=True)
    rooms = serializers.ListField(child=serializers.UUIDField(), required=False, max_length=50)
    mix = serializers.BooleanField(default=False)


class FamilyDocumentRequestSerializer(serializers.Serializer[Any]):
    kind = serializers.ChoiceField(choices=["report_card", "transcript"])
    exam = serializers.UUIDField(required=False)
    locale = serializers.CharField(max_length=5, default="en")


class SeatSerializer(serializers.Serializer[Any]):
    seat = serializers.IntegerField()
    student = serializers.UUIDField()
    name = serializers.CharField()
    roll = serializers.CharField(allow_blank=True)
    unit = serializers.CharField(allow_blank=True)


class SeatPlanRoomSerializer(serializers.Serializer[Any]):
    room = serializers.UUIDField()
    name = serializers.CharField()
    seats = SeatSerializer(many=True)


class ExamRoomSerializer(serializers.Serializer[Any]):
    id = serializers.UUIDField()
    code = serializers.CharField()
    name = serializers.CharField()
    capacity = serializers.IntegerField(allow_null=True)


def _need(data: dict[str, Any], *fields: str) -> None:
    missing = {f: "This field is required." for f in fields if data.get(f) in (None, "", [])}
    if missing:
        raise ValidationError(missing)


def _staff_student(request: Request, student_id: uuid.UUID) -> Student:
    row = Student.objects.filter(pk=student_id).first()
    if row is None or not holds_in_institution(
        _actor(request), documents.GENERATE, row.institution_id
    ):
        raise NotFound()
    return row


def _accepted(row: Any) -> Response:
    row.url = None
    return Response(GeneratedDocumentSerializer(row).data, status=status.HTTP_202_ACCEPTED)


class DocumentsView(ExaminationsView):
    permission_classes = [HasTenantAnyPermission(documents.GENERATE)]

    @extend_schema(
        tags=TAGS,
        summary="Queue an exam document as PDF",
        request=DocumentRequestSerializer,
        responses={202: GeneratedDocumentSerializer},
    )
    def post(self, request: Request) -> Response:
        v = _valid(DocumentRequestSerializer, request.data)
        actor, kind = _actor(request), v["kind"]
        common = {
            "actor": actor,
            "template": v.get("template", ""),
            "locale": v["locale"],
            "request": request._request,
        }
        with service_errors():
            if kind in ("report_card", "tabulation_sheet"):
                _need(v, "run")
                run = _run(request, v["run"])
                if kind == "report_card":
                    row = documents.report_cards(
                        run=run, unit_id=v.get("unit"), student_id=v.get("student"), **common
                    )
                else:
                    row = documents.tabulation_sheet(run=run, unit_id=v.get("unit"), **common)
            elif kind == "transcript":
                _need(v, "student")
                student = _staff_student(request, v["student"])
                row = documents.transcript(student=student, **common)
            else:
                _need(v, "exam")
                exam = _exam(request, str(v["exam"]))
                if kind == "admit_card":
                    row = documents.admit_cards(
                        exam=exam, unit_id=v.get("unit"), student_id=v.get("student"), **common
                    )
                else:
                    _need(v, "date", "rooms")
                    row = documents.seat_plan_document(
                        exam=exam,
                        date=v["date"],
                        start_time=v.get("start_time"),
                        room_ids=v["rooms"],
                        mix=v["mix"],
                        **common,
                    )
        return _accepted(row)


class FamilyDocumentsView(ExaminationsView):
    permission_classes = [HasTenantAnyPermission(documents.OWN)]

    @extend_schema(
        tags=TAGS,
        summary="Queue a child's (or my own) report card or transcript as PDF",
        request=FamilyDocumentRequestSerializer,
        responses={202: GeneratedDocumentSerializer},
    )
    def post(self, request: Request, student_id: str) -> Response:
        v = _valid(FamilyDocumentRequestSerializer, request.data)
        try:
            sid = uuid.UUID(student_id)
        except ValueError:
            raise NotFound() from None
        with service_errors():
            if v["kind"] == "report_card":
                _need(v, "exam")
            row = documents.family_document(
                actor=_actor(request),
                student_id=sid,
                kind=v["kind"],
                exam_id=v.get("exam"),
                locale=v["locale"],
                request=request._request,
            )
        if row is None:
            raise NotFound()
        return _accepted(row)


class TabulationCsvView(ExaminationsView):
    permission_classes = [HasTenantAnyPermission(documents.GENERATE)]

    @extend_schema(
        tags=TAGS,
        summary="Tabulation sheet and merit list as CSV",
        parameters=[OpenApiParameter("unit", str)],
        responses={(200, "text/csv"): OpenApiResponse(response=str)},
    )
    def get(self, request: Request, run_id: str) -> HttpResponse:
        run = _run(request, run_id)
        unit = request.query_params.get("unit")
        try:
            unit_id = uuid.UUID(unit) if unit else None
        except ValueError:
            raise NotFound() from None
        with service_errors():
            text = documents.tabulation_csv(actor=_actor(request), run=run, unit_id=unit_id)
        response = HttpResponse(text, content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="tabulation-{run.number}.csv"'
        return response


def _document_exam(request: Request, exam_id: str) -> Exam:
    row = selectors.visible_exam(_actor(request), exam_id)
    if row is None:
        raise NotFound()
    return row


class ExamRoomsView(ExaminationsView):
    permission_classes = [HasTenantAnyPermission(documents.GENERATE)]

    @extend_schema(
        tags=TAGS, summary="Rooms a seat plan can use", responses=ExamRoomSerializer(many=True)
    )
    def get(self, request: Request, exam_id: str) -> Response:
        exam = _document_exam(request, exam_id)
        rooms = documents._rooms(exam.institution_id).values()
        return Response(ExamRoomSerializer(rooms, many=True).data)


class SeatPlanView(ExaminationsView):
    permission_classes = [HasTenantAnyPermission(documents.GENERATE)]

    @extend_schema(
        tags=TAGS,
        summary="Allocate seats for one sitting (nothing is stored)",
        request=SeatPlanRequestSerializer,
        responses=SeatPlanRoomSerializer(many=True),
    )
    def post(self, request: Request, exam_id: str) -> Response:
        exam = _document_exam(request, exam_id)
        v = _valid(SeatPlanRequestSerializer, request.data)
        with service_errors():
            plan = documents.seat_plan(
                actor=_actor(request),
                exam=exam,
                date=v["date"],
                start_time=v.get("start_time"),
                room_ids=v["rooms"],
                mix=v["mix"],
                locale=v["locale"],
            )
        return Response(SeatPlanRoomSerializer(plan, many=True).data)
