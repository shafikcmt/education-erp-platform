"""Result processing API (Phase 9 M5; ADR-085). Tenant host only, module ``examinations``.

``examinations.result.process`` runs and compares; ``result.view`` (or process or publish)
reads runs and results in the institution. Hidden exams and runs answer 404.
"""

from __future__ import annotations

from typing import Any

from django.core.exceptions import ValidationError
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.exceptions import NotFound
from rest_framework.request import Request
from rest_framework.response import Response

from apps.examinations import processing
from apps.examinations.api import serializers as s
from apps.examinations.api.views import ExaminationsView
from apps.examinations.models import Exam, Result, ResultRun
from apps.identity.api.utils import service_errors
from apps.identity.models import User
from apps.students.selectors import holds_in_institution
from apps.tenancy.api.permissions import HasTenantAnyPermission

TAGS = ["examinations"]
PROCESS = processing.PROCESS
READERS = (PROCESS, "examinations.result.view", "examinations.result.publish")
MAX_RESULTS = 3000


def _actor(request: Request) -> User:
    assert isinstance(request.user, User)  # noqa: S101 - permission classes guarantee it
    return request.user


def _reads(actor: User, institution_id: Any) -> bool:
    return any(holds_in_institution(actor, code, institution_id) for code in READERS)


def _exam(request: Request, exam_id: str) -> Exam:
    try:
        row = Exam.objects.filter(pk=exam_id).first()
    except (ValueError, ValidationError):
        row = None
    if row is None or not _reads(_actor(request), row.institution_id):
        raise NotFound()
    return row


def _run(request: Request, run_id: Any) -> ResultRun:
    try:
        row = ResultRun.objects.filter(pk=run_id).first()
    except (ValueError, ValidationError):
        row = None
    if row is None or not _reads(_actor(request), row.institution_id):
        raise NotFound()
    return row


class ExamRunsView(ExaminationsView):
    permission_classes = [HasTenantAnyPermission(*READERS)]

    @extend_schema(
        tags=TAGS, summary="Result runs of an exam", responses=s.ResultRunSerializer(many=True)
    )
    def get(self, request: Request, exam_id: str) -> Response:
        exam = _exam(request, exam_id)
        rows = ResultRun.objects.filter(exam=exam).order_by("-number")
        return Response(s.ResultRunSerializer(rows, many=True).data)

    @extend_schema(
        tags=TAGS,
        summary="Process the exam's results (a new run)",
        request=None,
        responses={201: s.ResultRunSerializer},
    )
    def post(self, request: Request, exam_id: str) -> Response:
        exam = _exam(request, exam_id)
        with service_errors():
            run = processing.process(actor=_actor(request), exam=exam, request=request._request)
        return Response(s.ResultRunSerializer(run).data, status=status.HTTP_201_CREATED)


class RunView(ExaminationsView):
    permission_classes = [HasTenantAnyPermission(*READERS)]

    @extend_schema(
        tags=TAGS,
        summary="A run with its results (best first)",
        responses=s.ResultRunDetailSerializer,
    )
    def get(self, request: Request, run_id: str) -> Response:
        run = _run(request, run_id)
        results = (
            Result.objects.filter(run=run)
            .select_related("student")
            .order_by("-passed", "-gpa", "-total", "student__name")[:MAX_RESULTS]
        )
        return Response(s.ResultRunDetailSerializer({"run": run, "results": results}).data)


class RunCompareView(ExaminationsView):
    permission_classes = [HasTenantAnyPermission(PROCESS)]

    @extend_schema(
        tags=TAGS,
        summary="What changed between two runs of the same exam",
        parameters=[OpenApiParameter("with", str, required=True)],
        responses=s.RunChangeSerializer(many=True),
    )
    def get(self, request: Request, run_id: str) -> Response:
        run = _run(request, run_id)
        other = _run(request, request.query_params.get("with"))
        with service_errors():
            changes = processing.compare(run, other)
        return Response(s.RunChangeSerializer(changes, many=True).data)
