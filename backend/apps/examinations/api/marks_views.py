"""Marks entry API (Phase 9 M4; ADR-084). Tenant host only, module ``examinations``.

Subject teachers enter the marks of their offerings' papers while the exam is open; moderators
adjust (with a reason) and lock any sheet in scope; unlocking also needs MFA and a fresh
step-up. Hidden papers answer 404. Services re-check everything uncached.
"""

from __future__ import annotations

from typing import Any

from django.http import HttpResponse
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework.exceptions import NotFound
from rest_framework.request import Request
from rest_framework.response import Response

from apps.examinations import marks
from apps.examinations.api import serializers as s
from apps.examinations.api.views import ExaminationsView
from apps.examinations.models import Exam, ExamStatus, Paper
from apps.identity import errors
from apps.identity import session_state as state
from apps.identity.api.utils import service_errors
from apps.identity.models import User
from apps.tenancy.api.permissions import HasTenantAnyPermission

TAGS = ["examinations"]
CODES = (marks.ENTER, marks.VIEW, marks.MODERATE)


def _actor(request: Request) -> User:
    assert isinstance(request.user, User)  # noqa: S101 - permission classes guarantee it
    return request.user


def _valid(serializer: Any, data: Any) -> dict[str, Any]:
    form = serializer(data=data)
    form.is_valid(raise_exception=True)
    return dict(form.validated_data)


def _paper(request: Request, paper_id: str) -> tuple[Paper, Exam]:
    from django.core.exceptions import ValidationError

    try:
        row = (
            Paper.objects.select_related("offering__subject", "offering__unit")
            .filter(pk=paper_id)
            .first()
        )
    except (ValueError, ValidationError):
        row = None
    if row is None or not marks.can_view(_actor(request), row):
        raise NotFound()
    return row, Exam.objects.get(pk=row.exam_id)


def _sheet(actor: User, paper: Paper, exam: Exam) -> dict[str, Any]:
    paper = Paper.objects.select_related("offering__subject", "offering__unit").get(pk=paper.pk)
    data = marks.sheet(paper, exam)
    return {
        "paper": paper, "exam_status": exam.status, "components": data["components"],
        "rows": data["rows"], "can_enter": marks.can_enter(actor, paper, exam),
        "can_moderate": marks.can_moderate(actor, paper),
    }  # fmt: skip


class MyPapersView(ExaminationsView):
    permission_classes = [HasTenantAnyPermission(marks.ENTER)]

    @extend_schema(tags=TAGS, summary="Papers I enter marks for (exams with marks open)",
                   responses=s.MyPaperSerializer(many=True))  # fmt: skip
    def get(self, request: Request) -> Response:
        from apps.academics.models import OfferingTeacher
        from apps.students.selectors import memberships

        taught = OfferingTeacher.objects.filter(
            membership_id__in=memberships(_actor(request))
        ).values("offering_id")
        rows = (
            Paper.objects.filter(offering_id__in=taught, exam__status=ExamStatus.MARKS_OPEN)
            .select_related("exam", "offering__subject", "offering__unit")
            .order_by("exam__start_date", "offering__unit__code", "offering__subject__code")
        )
        mine = [p for p in rows[:200] if marks.can_view(_actor(request), p)]
        return Response(s.MyPaperSerializer(mine, many=True).data)


class MarksSheetView(ExaminationsView):
    permission_classes = [HasTenantAnyPermission(*CODES)]

    @extend_schema(tags=TAGS, summary="A paper's marks sheet", responses=s.MarksSheetSerializer)
    def get(self, request: Request, paper_id: str) -> Response:
        paper, exam = _paper(request, paper_id)
        return Response(s.MarksSheetSerializer(_sheet(_actor(request), paper, exam)).data)


class MarksSaveView(ExaminationsView):
    permission_classes = [HasTenantAnyPermission(marks.ENTER, marks.MODERATE)]

    @extend_schema(tags=TAGS, summary="Save marks (with the sheet's version)",
                   request=s.MarksSaveSerializer, responses=s.MarksSheetSerializer)  # fmt: skip
    def post(self, request: Request, paper_id: str) -> Response:
        actor = _actor(request)
        paper, exam = _paper(request, paper_id)
        v = _valid(s.MarksSaveSerializer, request.data)
        with service_errors():
            paper = marks.save(
                actor=actor, paper=paper, version=v["version"], entries=v["entries"],
                reason=v.get("reason", ""), request=request._request,
            )  # fmt: skip
        return Response(s.MarksSheetSerializer(_sheet(actor, paper, exam)).data)


class MarksSubmitView(ExaminationsView):
    permission_classes = [HasTenantAnyPermission(marks.ENTER, marks.MODERATE)]

    @extend_schema(tags=TAGS, summary="Submit a complete marks sheet",
                   request=s.SheetVersionSerializer, responses=s.MarksSheetSerializer)  # fmt: skip
    def post(self, request: Request, paper_id: str) -> Response:
        actor = _actor(request)
        paper, exam = _paper(request, paper_id)
        v = _valid(s.SheetVersionSerializer, request.data)
        with service_errors():
            paper = marks.submit(actor=actor, paper=paper, version=v["version"],
                                 request=request._request)  # fmt: skip
        return Response(s.MarksSheetSerializer(_sheet(actor, paper, exam)).data)


class MarksLockView(ExaminationsView):
    permission_classes = [HasTenantAnyPermission(marks.MODERATE)]

    @extend_schema(tags=TAGS, summary="Lock a submitted sheet (moderators)",
                   request=s.SheetVersionSerializer, responses=s.MarksSheetSerializer)  # fmt: skip
    def post(self, request: Request, paper_id: str) -> Response:
        actor = _actor(request)
        paper, exam = _paper(request, paper_id)
        v = _valid(s.SheetVersionSerializer, request.data)
        with service_errors():
            paper = marks.lock(actor=actor, paper=paper, version=v["version"],
                               request=request._request)  # fmt: skip
        return Response(s.MarksSheetSerializer(_sheet(actor, paper, exam)).data)


class MarksUnlockView(ExaminationsView):
    permission_classes = [HasTenantAnyPermission(marks.MODERATE)]

    @extend_schema(tags=TAGS, summary="Unlock a sheet (moderators; MFA and step-up)",
                   request=s.SheetUnlockSerializer, responses=s.MarksSheetSerializer)  # fmt: skip
    def post(self, request: Request, paper_id: str) -> Response:
        actor = _actor(request)
        paper, exam = _paper(request, paper_id)
        if not state.mfa_verified(request._request):
            raise errors.MfaRequired()
        if not state.step_up_fresh(request._request):
            raise errors.StepUpRequired()
        v = _valid(s.SheetUnlockSerializer, request.data)
        with service_errors():
            paper = marks.unlock(actor=actor, paper=paper, reason=v["reason"],
                                 request=request._request)  # fmt: skip
        return Response(s.MarksSheetSerializer(_sheet(actor, paper, exam)).data)


class MarksCsvView(ExaminationsView):
    permission_classes = [HasTenantAnyPermission(*CODES)]

    @extend_schema(tags=TAGS, summary="Download a marks sheet as CSV (formula-safe)",
                   responses={(200, "text/csv"): OpenApiResponse(description="CSV")})  # fmt: skip
    def get(self, request: Request, paper_id: str) -> HttpResponse:
        paper, exam = _paper(request, paper_id)
        response = HttpResponse(
            marks.export_csv(paper, exam), content_type="text/csv; charset=utf-8"
        )
        response["Content-Disposition"] = f'attachment; filename="marks-{paper.pk}.csv"'
        return response


class MarksImportView(ExaminationsView):
    permission_classes = [HasTenantAnyPermission(marks.ENTER, marks.MODERATE)]

    @extend_schema(tags=TAGS, summary="Import marks from CSV text (the export's columns)",
                   request=s.MarksImportSerializer, responses=s.MarksSheetSerializer)  # fmt: skip
    def post(self, request: Request, paper_id: str) -> Response:
        actor = _actor(request)
        paper, exam = _paper(request, paper_id)
        v = _valid(s.MarksImportSerializer, request.data)
        with service_errors():
            entries = marks.parse_csv(paper, exam, v["csv"])
            paper = marks.save(
                actor=actor, paper=paper, version=v["version"], entries=entries,
                reason=v.get("reason", ""), request=request._request,
            )  # fmt: skip
        return Response(s.MarksSheetSerializer(_sheet(actor, paper, exam)).data)
