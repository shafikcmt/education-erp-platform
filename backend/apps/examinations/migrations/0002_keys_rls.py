"""Composite tenant keys, standard RLS and immutability guards for examinations (Phase 9 M1;
ADR-083, ADR-085).

Every reference stays inside the row's institution (offerings and memberships: inside the
tenant; services check the offering's institution). A mark's paper must belong to the mark's
exam, and its component must be that exam's component *with the same full marks*, so the
range check on the mark row is always against the component's real full marks and a
component's full marks cannot change under existing marks. A result's run must belong to the
result's exam.

Two triggers keep the reproducibility guarantees in the database: a frozen grading scheme
version can be neither changed nor deleted, and result rows are never updated (a new run is
processed instead). Reversal is refused.
"""

from django.db import migrations

from apps.core.db_operations import EnableTenantRLS, refuse_isolation_rollback

INST = "tenancy_institution (tenant_id, id)"
MEMBER = "tenancy_membership (tenant_id, id)"
EXAM = "examinations_exam (tenant_id, institution_id, id)"
VERSION = "examinations_gradingschemeversion (tenant_id, institution_id, id)"
STUDENT = "students_student (tenant_id, institution_id, id)"
COMPOSITE_FKS = [
    ("examinations_gradingscheme", "examinations_scheme_institution_fk", "tenant_id, institution_id", INST),
    ("examinations_gradingschemeversion", "examinations_version_scheme_fk",
     "tenant_id, institution_id, scheme_id", "examinations_gradingscheme (tenant_id, institution_id, id)"),
    ("examinations_exam", "examinations_exam_institution_fk", "tenant_id, institution_id", INST),
    ("examinations_exam", "examinations_exam_year_fk", "tenant_id, institution_id, year_id",
     "academics_academicyear (tenant_id, institution_id, id)"),
    ("examinations_exam", "examinations_exam_term_fk", "tenant_id, institution_id, term_id",
     "academics_term (tenant_id, institution_id, id)"),
    ("examinations_exam", "examinations_exam_scheme_version_fk", "tenant_id, institution_id, scheme_version_id", VERSION),
    ("examinations_examunit", "examinations_examunit_exam_fk", "tenant_id, institution_id, exam_id", EXAM),
    ("examinations_examunit", "examinations_examunit_unit_fk", "tenant_id, institution_id, unit_id",
     "academics_unit (tenant_id, institution_id, id)"),
    ("examinations_examcomponent", "examinations_component_exam_fk", "tenant_id, institution_id, exam_id", EXAM),
    ("examinations_examcomponent", "examinations_component_subject_fk", "tenant_id, institution_id, subject_id",
     "academics_subject (tenant_id, institution_id, id)"),
    ("examinations_paper", "examinations_paper_exam_fk", "tenant_id, institution_id, exam_id", EXAM),
    ("examinations_paper", "examinations_paper_offering_fk", "tenant_id, offering_id", "academics_offering (tenant_id, id)"),
    ("examinations_paper", "examinations_paper_entered_by_fk", "tenant_id, entered_by_id", MEMBER),
    ("examinations_paper", "examinations_paper_locked_by_fk", "tenant_id, locked_by_id", MEMBER),
    ("examinations_mark", "examinations_mark_paper_fk", "tenant_id, institution_id, exam_id, paper_id",
     "examinations_paper (tenant_id, institution_id, exam_id, id)"),
    ("examinations_mark", "examinations_mark_component_fk", "tenant_id, exam_id, component_id, full_marks",
     "examinations_examcomponent (tenant_id, exam_id, id, full_marks)"),
    ("examinations_mark", "examinations_mark_student_fk", "tenant_id, institution_id, student_id", STUDENT),
    ("examinations_compositepart", "examinations_part_exam_fk", "tenant_id, institution_id, exam_id", EXAM),
    ("examinations_compositepart", "examinations_part_source_fk", "tenant_id, institution_id, source_id", EXAM),
    ("examinations_resultrun", "examinations_run_exam_fk", "tenant_id, institution_id, exam_id", EXAM),
    ("examinations_resultrun", "examinations_run_scheme_version_fk", "tenant_id, institution_id, scheme_version_id", VERSION),
    ("examinations_resultrun", "examinations_run_started_by_fk", "tenant_id, started_by_id", MEMBER),
    ("examinations_resultrun", "examinations_run_published_by_fk", "tenant_id, published_by_id", MEMBER),
    ("examinations_result", "examinations_result_run_fk", "tenant_id, institution_id, exam_id, run_id",
     "examinations_resultrun (tenant_id, institution_id, exam_id, id)"),
    ("examinations_result", "examinations_result_student_fk", "tenant_id, institution_id, student_id", STUDENT),
    ("examinations_cumulative", "examinations_cumulative_institution_fk", "tenant_id, institution_id", INST),
    ("examinations_cumulative", "examinations_cumulative_student_fk", "tenant_id, institution_id, student_id", STUDENT),
    ("examinations_cumulative", "examinations_cumulative_year_fk", "tenant_id, institution_id, year_id",
     "academics_academicyear (tenant_id, institution_id, id)"),
]  # fmt: skip
TABLES = [
    "examinations_gradingscheme",
    "examinations_gradingschemeversion",
    "examinations_exam",
    "examinations_examunit",
    "examinations_examcomponent",
    "examinations_paper",
    "examinations_mark",
    "examinations_compositepart",
    "examinations_resultrun",
    "examinations_result",
    "examinations_cumulative",
]

GUARDS_FORWARD = """
CREATE FUNCTION public.examinations_version_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.frozen_at IS NOT NULL THEN
    RAISE EXCEPTION 'a frozen grading scheme version cannot be changed or deleted'
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF TG_OP = 'DELETE' THEN
    RETURN OLD;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER examinations_version_guard BEFORE UPDATE OR DELETE
  ON examinations_gradingschemeversion
  FOR EACH ROW EXECUTE FUNCTION public.examinations_version_guard();

CREATE FUNCTION public.examinations_result_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'results are derived and never updated; process a new run'
    USING ERRCODE = 'integrity_constraint_violation';
END $$;
CREATE TRIGGER examinations_result_guard BEFORE UPDATE ON examinations_result
  FOR EACH ROW EXECUTE FUNCTION public.examinations_result_guard();
"""
GUARDS_REVERSE = """
DROP TRIGGER IF EXISTS examinations_result_guard ON examinations_result;
DROP FUNCTION IF EXISTS public.examinations_result_guard();
DROP TRIGGER IF EXISTS examinations_version_guard ON examinations_gradingschemeversion;
DROP FUNCTION IF EXISTS public.examinations_version_guard();
"""


def _refuse(apps, schema_editor):  # type: ignore[no-untyped-def]
    refuse_isolation_rollback("examinations keys, row-level security and guards")


class Migration(migrations.Migration):
    dependencies = [("examinations", "0001_initial")]
    operations = [
        migrations.RunSQL(
            [
                f"ALTER TABLE {table} ADD CONSTRAINT {name} FOREIGN KEY ({cols}) REFERENCES {ref} "
                "MATCH SIMPLE ON DELETE RESTRICT NOT DEFERRABLE"
                for table, name, cols, ref in COMPOSITE_FKS
            ],
            [
                f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {name}"
                for table, name, _, _ in COMPOSITE_FKS
            ],
        ),
        migrations.RunSQL(GUARDS_FORWARD, GUARDS_REVERSE),
        *[EnableTenantRLS(table) for table in TABLES],
        migrations.RunPython(migrations.RunPython.noop, _refuse),
    ]
