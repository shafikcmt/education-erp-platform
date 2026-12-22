"""Examinations routes (Phase 9 M3). Tenant host only."""

from django.urls import path

from apps.examinations.api import document_views as d
from apps.examinations.api import marks_views as m
from apps.examinations.api import run_views as r
from apps.examinations.api import views as v

app_name = "examinations"

urlpatterns = [
    path("examinations/schemes/", v.SchemesView.as_view(), name="schemes"),
    path("examinations/schemes/adopt/", v.SchemeAdoptView.as_view(), name="schemes-adopt"),
    path("examinations/schemes/preview/", v.SchemePreviewView.as_view(), name="schemes-preview"),
    path("examinations/schemes/<str:scheme_id>/", v.SchemeView.as_view(), name="scheme"),
    path(
        "examinations/schemes/<str:scheme_id>/versions/",
        v.SchemeVersionsView.as_view(),
        name="scheme-versions",
    ),
    path("examinations/exams/", v.ExamsView.as_view(), name="exams"),
    path("examinations/exams/<str:exam_id>/", v.ExamView.as_view(), name="exam"),
    path(
        "examinations/exams/<str:exam_id>/transition/",
        v.ExamTransitionView.as_view(),
        name="exam-transition",
    ),
    path(
        "examinations/exams/<str:exam_id>/components/",
        v.ExamComponentsView.as_view(),
        name="exam-components",
    ),
    path("examinations/exams/<str:exam_id>/parts/", v.ExamPartsView.as_view(), name="exam-parts"),
    path(
        "examinations/exams/<str:exam_id>/papers/", v.ExamPapersView.as_view(), name="exam-papers"
    ),
    path("examinations/papers/mine/", m.MyPapersView.as_view(), name="papers-mine"),
    path("examinations/papers/<str:paper_id>/", v.PaperScheduleView.as_view(), name="paper"),
    # Phase 9 M4: marks entry
    path("examinations/papers/<str:paper_id>/marks/", m.MarksSheetView.as_view(), name="marks"),
    path(
        "examinations/papers/<str:paper_id>/marks/save/",
        m.MarksSaveView.as_view(),
        name="marks-save",
    ),
    path(
        "examinations/papers/<str:paper_id>/marks/submit/",
        m.MarksSubmitView.as_view(),
        name="marks-submit",
    ),
    path(
        "examinations/papers/<str:paper_id>/marks/lock/",
        m.MarksLockView.as_view(),
        name="marks-lock",
    ),
    path(
        "examinations/papers/<str:paper_id>/marks/unlock/",
        m.MarksUnlockView.as_view(),
        name="marks-unlock",
    ),
    path(
        "examinations/papers/<str:paper_id>/marks/csv/", m.MarksCsvView.as_view(), name="marks-csv"
    ),
    path(
        "examinations/papers/<str:paper_id>/marks/import/",
        m.MarksImportView.as_view(),
        name="marks-import",
    ),
    # Phase 9 M5: result runs
    path("examinations/exams/<str:exam_id>/runs/", r.ExamRunsView.as_view(), name="exam-runs"),
    path("examinations/runs/<str:run_id>/", r.RunView.as_view(), name="run"),
    path("examinations/runs/<str:run_id>/compare/", r.RunCompareView.as_view(), name="run-compare"),
    # Phase 9 M6: publication and the portal
    path("examinations/runs/<str:run_id>/publish/", r.RunPublishView.as_view(), name="run-publish"),
    path(
        "examinations/runs/<str:run_id>/unpublish/",
        r.RunUnpublishView.as_view(),
        name="run-unpublish",
    ),
    path(
        "examinations/portal/students/<str:student_id>/",
        r.PortalResultsView.as_view(),
        name="portal-student",
    ),
    # Phase 9 M7b-M8: documents and seat plans
    path("examinations/documents/", d.DocumentsView.as_view(), name="documents"),
    path(
        "examinations/portal/students/<str:student_id>/documents/",
        d.FamilyDocumentsView.as_view(),
        name="portal-documents",
    ),
    path(
        "examinations/runs/<str:run_id>/tabulation.csv",
        d.TabulationCsvView.as_view(),
        name="run-tabulation-csv",
    ),
    path("examinations/exams/<str:exam_id>/rooms/", d.ExamRoomsView.as_view(), name="exam-rooms"),
    path("examinations/exams/<str:exam_id>/seat-plan/", d.SeatPlanView.as_view(), name="seat-plan"),
]
