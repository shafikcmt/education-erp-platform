"""Examinations routes (Phase 9 M3). Tenant host only."""

from django.urls import path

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
    path("examinations/papers/<str:paper_id>/", v.PaperScheduleView.as_view(), name="paper"),
]
