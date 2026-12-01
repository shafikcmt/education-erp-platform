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

from apps.examinations import processing, publication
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


# ------------------------------------------------------------------ publication (M6)
def _step_up(request: Request) -> None:
    from apps.identity import errors
    from apps.identity import session_state as state

    if not state.mfa_verified(request._request):
        raise errors.MfaRequired()
    if not state.step_up_fresh(request._request):
        raise errors.StepUpRequired()


class RunPublishView(ExaminationsView):
    permission_classes = [HasTenantAnyPermission(publication.PUBLISH)]

    @extend_schema(
        tags=TAGS,
        summary="Publish a final run (MFA and step-up)",
        request=None,
        responses=s.ResultRunSerializer,
    )
    def post(self, request: Request, run_id: str) -> Response:
        run = _run(request, run_id)
        _step_up(request)
        with service_errors():
            run = publication.publish(actor=_actor(request), run=run, request=request._request)
        return Response(s.ResultRunSerializer(run).data)


class RunUnpublishView(ExaminationsView):
    permission_classes = [HasTenantAnyPermission(publication.PUBLISH)]

    @extend_schema(
        tags=TAGS,
        summary="Unpublish a run with a reason (MFA and step-up)",
        request=s.RunUnpublishSerializer,
        responses=s.ResultRunSerializer,
    )
    def post(self, request: Request, run_id: str) -> Response:
        run = _run(request, run_id)
        _step_up(request)
        form = s.RunUnpublishSerializer(data=request.data)
        form.is_valid(raise_exception=True)
        with service_errors():
            run = publication.unpublish(
                actor=_actor(request),
                run=run,
                reason=form.validated_data["reason"],
                request=request._request,
            )
        return Response(s.ResultRunSerializer(run).data)


class PortalResultsView(ExaminationsView):
    permission_classes = [HasTenantAnyPermission("examinations.result.view_own")]

    @extend_schema(
        tags=TAGS,
        summary="A child's (or my own) published results and CGPA",
        responses=s.PortalResultsSerializer,
    )
    def get(self, request: Request, student_id: str) -> Response:
        import uuid

        try:
            sid = uuid.UUID(student_id)
        except ValueError:
            raise NotFound() from None
        data = publication.published_results(_actor(request), sid)
        if data is None:
            raise NotFound()
        return Response(s.PortalResultsSerializer(data).data)
