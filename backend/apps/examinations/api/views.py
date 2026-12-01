"""Examinations API: grading schemes and exam setup (Phase 9 M3; ADR-083). Tenant host only,
module ``examinations``.

Staff with an examinations staff code see the institution's schemes and exams; teachers with
``examinations.marks.enter`` see the exams with papers of offerings they teach. Hidden rows
answer 404. Writes need ``examinations.scheme.manage`` / ``examinations.exam.manage`` for the
institution; services re-check them in the exact scope, uncached.
"""

from __future__ import annotations

import uuid
from typing import Any

from django.core.exceptions import ValidationError
from django.db.models import Prefetch
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.exceptions import NotFound
from rest_framework.request import Request
from rest_framework.response import Response

from apps.core.tenancy import require_tenant
from apps.examinations import calculator, selectors, services
from apps.examinations.api import serializers as s
from apps.examinations.models import (
    CompositePart,
    Exam,
    ExamComponent,
    GradingScheme,
    GradingSchemeVersion,
    Paper,
)
from apps.identity.api.utils import service_errors
from apps.identity.models import User
from apps.rbac.engine import ScopeTarget, has_perm
from apps.tenancy.api.permissions import HasTenantAnyPermission, visible_institution
from apps.tenancy.api.views_tenant import TenantView

TAGS = ["examinations"]
STAFF = selectors.STAFF_CODES
READERS = (*STAFF, selectors.ENTER)
SCHEME_MANAGE, EXAM_MANAGE = services.SCHEME_MANAGE, services.EXAM_MANAGE


def _actor(request: Request) -> User:
    assert isinstance(request.user, User)  # noqa: S101 - permission classes guarantee it
    return request.user


def _valid(serializer: Any, data: Any) -> dict[str, Any]:
    form = serializer(data=data)
    form.is_valid(raise_exception=True)
    return dict(form.validated_data)


def _in(model: Any, institution_id: Any, pk: Any, field: str) -> Any:
    """A row of the institution by id, or a field error (no existence disclosure)."""
    if pk is None:
        return None
    row = model.objects.filter(institution_id=institution_id, pk=pk).first()
    if row is None:
        raise ValidationError({field: "Not found in this institution."})
    return row


def _many(model: Any, institution_id: Any, pks: list[Any], field: str) -> list[Any]:
    rows = list(model.objects.filter(institution_id=institution_id, pk__in=pks))
    if len(rows) != len(set(pks)):
        raise ValidationError({field: "Not found in this institution."})
    return rows


def _reader_institution(actor: User, institution_id: Any) -> Any:
    for code in READERS:
        try:
            return visible_institution(actor, code, institution_id)
        except NotFound:
            continue
    raise NotFound()


def _can_manage(actor: User, institution_id: Any) -> bool:
    target = ScopeTarget(require_tenant().id, institution_id)
    return has_perm(actor, EXAM_MANAGE, target=target, use_cache=False)


def _exam(request: Request, exam_id: str) -> Exam:
    row = selectors.visible_exam(_actor(request), exam_id)
    if row is None:
        raise NotFound()
    return row


def _scheme(request: Request, scheme_id: str) -> GradingScheme:
    row = selectors.visible_scheme(_actor(request), scheme_id)
    if row is None:
        raise NotFound()
    return row


def _exam_detail(actor: User, exam: Exam) -> dict[str, Any]:
    return {
        "exam": exam,
        "components": ExamComponent.objects.filter(exam=exam).order_by("order", "code"),
        "parts": CompositePart.objects.filter(exam=exam),
        "papers": Paper.objects.filter(exam=exam).count(),
        "can_manage": _can_manage(actor, exam.institution_id),
    }


def _versions() -> Prefetch[Any]:
    """Built per request: the tenant-aware manager binds the tenant when the queryset is made."""
    return Prefetch("versions", queryset=GradingSchemeVersion.objects.order_by("number"))


class ExaminationsView(TenantView):
    module_code = "examinations"


# ------------------------------------------------------------------ schemes
class SchemesView(ExaminationsView):
    permission_classes = [HasTenantAnyPermission(*STAFF)]

    @extend_schema(
        tags=TAGS,
        summary="Grading schemes of an institution",
        parameters=[OpenApiParameter("institution", str, required=True)],
        responses=s.GradingSchemeSerializer(many=True),
    )
    def get(self, request: Request) -> Response:
        inst = _reader_institution(_actor(request), request.query_params.get("institution"))
        if not selectors.sees_institution(_actor(request), inst.pk):
            raise NotFound()
        rows = (
            GradingScheme.objects.filter(institution_id=inst.pk)
            .prefetch_related(_versions())
            .order_by("code")
        )
        return Response(s.GradingSchemeSerializer(rows, many=True).data)

    @extend_schema(
        tags=TAGS,
        summary="Create a grading scheme (version 1)",
        request=s.SchemeCreateSerializer,
        responses={201: s.GradingSchemeSerializer},
    )
    def post(self, request: Request) -> Response:
        v = _valid(s.SchemeCreateSerializer, request.data)
        inst = visible_institution(_actor(request), SCHEME_MANAGE, v["institution"])
        with service_errors():
            row = services.create_scheme(
                actor=_actor(request),
                institution=inst,
                code=v["code"],
                name=v["name"],
                name_i18n=v.get("name_i18n"),
                kind=v["kind"],
                definition=v["definition"],
                request=request._request,
            )
        row = GradingScheme.objects.prefetch_related(_versions()).get(pk=row.pk)
        return Response(s.GradingSchemeSerializer(row).data, status=status.HTTP_201_CREATED)


class SchemeAdoptView(ExaminationsView):
    permission_classes = [HasTenantAnyPermission(SCHEME_MANAGE)]

    @extend_schema(
        tags=TAGS,
        summary="Create the institution's starting schemes (preset copies)",
        request=s.SchemeAdoptSerializer,
        responses=s.GradingSchemeSerializer(many=True),
    )
    def post(self, request: Request) -> Response:
        v = _valid(s.SchemeAdoptSerializer, request.data)
        inst = visible_institution(_actor(request), SCHEME_MANAGE, v["institution"])
        with service_errors():
            created = services.adopt_starting_schemes(
                actor=_actor(request), institution=inst, request=request._request
            )
        rows = GradingScheme.objects.filter(pk__in=[c.pk for c in created]).prefetch_related(
            "versions"
        )
        return Response(s.GradingSchemeSerializer(rows, many=True).data)


class SchemeView(ExaminationsView):
    permission_classes = [HasTenantAnyPermission(*STAFF)]

    @extend_schema(
        tags=TAGS, summary="A grading scheme with its versions", responses=s.GradingSchemeSerializer
    )
    def get(self, request: Request, scheme_id: str) -> Response:
        row = _scheme(request, scheme_id)
        row = GradingScheme.objects.prefetch_related(_versions()).get(pk=row.pk)
        return Response(s.GradingSchemeSerializer(row).data)


class SchemeVersionsView(ExaminationsView):
    permission_classes = [HasTenantAnyPermission(SCHEME_MANAGE)]

    @extend_schema(
        tags=TAGS,
        summary="Add a new version of a grading scheme",
        request=s.SchemeVersionCreateSerializer,
        responses={201: s.SchemeVersionSerializer},
    )
    def post(self, request: Request, scheme_id: str) -> Response:
        row = _scheme(request, scheme_id)
        v = _valid(s.SchemeVersionCreateSerializer, request.data)
        with service_errors():
            version = services.add_version(
                actor=_actor(request),
                scheme=row,
                definition=v["definition"],
                request=request._request,
            )
        return Response(s.SchemeVersionSerializer(version).data, status=status.HTTP_201_CREATED)


class SchemePreviewView(ExaminationsView):
    permission_classes = [HasTenantAnyPermission(*STAFF)]

    @extend_schema(
        tags=TAGS,
        summary="Try marks against a scheme definition (nothing is stored)",
        request=s.SchemePreviewSerializer,
        responses=s.SchemePreviewResultSerializer,
    )
    def post(self, request: Request) -> Response:
        v = _valid(s.SchemePreviewSerializer, request.data)
        try:
            scheme = calculator.parse_scheme(v["kind"], v["definition"])
        except calculator.SchemeError as exc:
            with service_errors():
                raise ValidationError({"definition": exc.errors}) from exc
        student = calculator.StudentInput(
            "preview",
            tuple(
                calculator.SubjectInput(
                    subject=row["subject"],
                    components=(
                        calculator.ComponentInput("total", row["full_marks"], row["marks"]),
                    ),
                    credits=row.get("credits"),
                    optional=row["optional"],
                )
                for row in v["subjects"]
            ),
        )
        result = calculator.student_result(scheme, student)
        return Response(
            s.SchemePreviewResultSerializer(
                {
                    "percentage": result.percentage,
                    "gpa": result.gpa,
                    "grade": result.grade,
                    "passed": result.passed,
                    "reasons": list(result.reasons),
                    "subjects": [
                        {
                            "subject": r.subject,
                            "percentage": r.percentage,
                            "letter": r.letter,
                            "point": r.point,
                            "passed": r.passed,
                        }
                        for r in result.subjects
                    ],
                }
            ).data
        )


# ------------------------------------------------------------------ exams
class ExamsView(ExaminationsView):
    permission_classes = [HasTenantAnyPermission(*READERS)]

    @extend_schema(
        tags=TAGS,
        summary="Exams of an institution (optionally one year)",
        parameters=[
            OpenApiParameter("institution", str, required=True),
            OpenApiParameter("year", str),
        ],
        responses=s.ExamSerializer(many=True),
    )
    def get(self, request: Request) -> Response:
        actor = _actor(request)
        inst = _reader_institution(actor, request.query_params.get("institution"))
        rows = selectors.exams_in(actor, inst.pk).select_related("scheme_version")
        if year := request.query_params.get("year"):
            try:
                rows = rows.filter(year_id=uuid.UUID(year))
            except ValueError:
                raise NotFound() from None
        rows = rows.prefetch_related("units").order_by("-start_date", "code")[:300]
        return Response(s.ExamSerializer(rows, many=True).data)

    @extend_schema(
        tags=TAGS,
        summary="Create an exam (draft)",
        request=s.ExamCreateSerializer,
        responses={201: s.ExamDetailSerializer},
    )
    def post(self, request: Request) -> Response:
        from apps.academics.models import AcademicYear, Term, Unit

        actor = _actor(request)
        v = _valid(s.ExamCreateSerializer, request.data)
        inst = visible_institution(actor, EXAM_MANAGE, v["institution"])
        with service_errors():
            row = services.create_exam(
                actor=actor,
                institution=inst,
                year=_in(AcademicYear, inst.pk, v["year"], "year"),
                term=_in(Term, inst.pk, v.get("term"), "term"),
                code=v["code"],
                name=v["name"],
                name_i18n=v.get("name_i18n"),
                kind=v["kind"],
                scheme=_in(GradingScheme, inst.pk, v.get("scheme"), "scheme"),
                start_date=v["start_date"],
                end_date=v.get("end_date"),
                units=_many(Unit, inst.pk, v["units"], "units"),
                request=request._request,
            )
        return Response(
            s.ExamDetailSerializer(_exam_detail(actor, row)).data, status=status.HTTP_201_CREATED
        )


class ExamView(ExaminationsView):
    permission_classes = [HasTenantAnyPermission(*READERS)]

    @extend_schema(
        tags=TAGS, summary="An exam with its components and parts", responses=s.ExamDetailSerializer
    )
    def get(self, request: Request, exam_id: str) -> Response:
        row = _exam(request, exam_id)
        return Response(s.ExamDetailSerializer(_exam_detail(_actor(request), row)).data)

    @extend_schema(
        tags=TAGS,
        summary="Change an exam (draft or scheduled)",
        request=s.ExamUpdateSerializer,
        responses=s.ExamDetailSerializer,
    )
    def patch(self, request: Request, exam_id: str) -> Response:
        from apps.academics.models import Unit

        actor, row = _actor(request), _exam(request, exam_id)
        v = _valid(s.ExamUpdateSerializer, request.data)
        with service_errors():
            if "scheme" in v:
                v["scheme"] = _in(GradingScheme, row.institution_id, v["scheme"], "scheme")
            if "units" in v:
                v["units"] = _many(Unit, row.institution_id, v["units"], "units")
            row = services.update_exam(actor=actor, exam=row, request=request._request, **v)
        return Response(s.ExamDetailSerializer(_exam_detail(actor, row)).data)


class ExamTransitionView(ExaminationsView):
    permission_classes = [HasTenantAnyPermission(EXAM_MANAGE)]

    @extend_schema(
        tags=TAGS,
        summary="Move an exam to another status",
        request=s.ExamTransitionSerializer,
        responses=s.ExamDetailSerializer,
    )
    def post(self, request: Request, exam_id: str) -> Response:
        actor, row = _actor(request), _exam(request, exam_id)
        v = _valid(s.ExamTransitionSerializer, request.data)
        with service_errors():
            row = services.transition(actor=actor, exam=row, to=v["to"], request=request._request)
        return Response(s.ExamDetailSerializer(_exam_detail(actor, row)).data)


class ExamComponentsView(ExaminationsView):
    permission_classes = [HasTenantAnyPermission(EXAM_MANAGE)]

    @extend_schema(
        tags=TAGS,
        summary="Replace the exam's components",
        request=s.ComponentsSerializer,
        responses=s.ExamDetailSerializer,
    )
    def put(self, request: Request, exam_id: str) -> Response:
        from apps.academics.models import Subject

        actor, row = _actor(request), _exam(request, exam_id)
        v = _valid(s.ComponentsSerializer, request.data)
        with service_errors():
            components = [
                {**c, "subject": _in(Subject, row.institution_id, c.get("subject"), "subject")}
                for c in v["components"]
            ]
            services.set_components(
                actor=actor, exam=row, components=components, request=request._request
            )
        return Response(s.ExamDetailSerializer(_exam_detail(actor, row)).data)


class ExamPartsView(ExaminationsView):
    permission_classes = [HasTenantAnyPermission(EXAM_MANAGE)]

    @extend_schema(
        tags=TAGS,
        summary="Replace a composite exam's source exams and weights",
        request=s.PartsSerializer,
        responses=s.ExamDetailSerializer,
    )
    def put(self, request: Request, exam_id: str) -> Response:
        actor, row = _actor(request), _exam(request, exam_id)
        v = _valid(s.PartsSerializer, request.data)
        with service_errors():
            parts = [
                (_in(Exam, row.institution_id, p["source_exam"], "source_exam"), p["weight"])
                for p in v["parts"]
            ]
            services.set_parts(actor=actor, exam=row, parts=parts, request=request._request)
        return Response(s.ExamDetailSerializer(_exam_detail(actor, row)).data)


class ExamPapersView(ExaminationsView):
    permission_classes = [HasTenantAnyPermission(*READERS)]

    @extend_schema(
        tags=TAGS,
        summary="Papers of an exam (teachers: their offerings)",
        responses=s.ExamPaperSerializer(many=True),
    )
    def get(self, request: Request, exam_id: str) -> Response:
        actor, row = _actor(request), _exam(request, exam_id)
        papers = Paper.objects.filter(exam=row).select_related(
            "offering__subject", "offering__unit"
        )
        if not selectors.sees_institution(actor, row.institution_id):
            papers = papers.filter(
                offering_id__in=selectors.taught_offering_ids(actor, row.institution_id)
            )
        papers = papers.order_by("offering__unit__code", "offering__subject__code")
        return Response(s.ExamPaperSerializer(papers, many=True).data)

    @extend_schema(
        tags=TAGS,
        summary="Add papers (all the exam's offerings when none are given)",
        request=s.PapersAddSerializer,
        responses={201: s.ExamPaperSerializer(many=True)},
    )
    def post(self, request: Request, exam_id: str) -> Response:
        from apps.academics.models import Offering

        actor, row = _actor(request), _exam(request, exam_id)
        if not _can_manage(actor, row.institution_id):
            raise NotFound()
        v = _valid(s.PapersAddSerializer, request.data)
        with service_errors():
            chosen = v.get("offerings")
            offerings = (
                None if chosen is None else _many(Offering, row.institution_id, chosen, "offerings")
            )
            created = services.add_papers(
                actor=actor, exam=row, offerings=offerings, request=request._request
            )
        rows = Paper.objects.filter(pk__in=[p.pk for p in created]).select_related(
            "offering__subject", "offering__unit"
        )
        return Response(s.ExamPaperSerializer(rows, many=True).data, status=status.HTTP_201_CREATED)


class PaperScheduleView(ExaminationsView):
    permission_classes = [HasTenantAnyPermission(EXAM_MANAGE)]

    @extend_schema(
        tags=TAGS,
        summary="Schedule a paper (date, time, duration, room)",
        request=s.PaperScheduleSerializer,
        responses=s.ExamPaperSerializer,
    )
    def patch(self, request: Request, paper_id: str) -> Response:
        actor = _actor(request)
        paper = selectors.visible_paper(actor, paper_id)
        if paper is None:
            raise NotFound()
        v = _valid(s.PaperScheduleSerializer, request.data)
        with service_errors():
            paper = services.schedule_paper(
                actor=actor,
                paper=paper,
                date=v["date"],
                start_time=v.get("start_time"),
                duration_minutes=v.get("duration_minutes"),
                room_ref=v.get("room_ref"),
                request=request._request,
            )
        paper = Paper.objects.select_related("offering__subject", "offering__unit").get(pk=paper.pk)
        return Response(s.ExamPaperSerializer(paper).data)
