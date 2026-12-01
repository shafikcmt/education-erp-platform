"""Examinations API serializers (Phase 9 M3). Names carry an ``Exam``/``Scheme`` prefix so they
never collide with other modules' OpenAPI components."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from rest_framework import serializers

from apps.examinations.models import (
    CompositePart,
    Exam,
    ExamComponent,
    ExamKind,
    ExamStatus,
    GradingScheme,
    GradingSchemeVersion,
    MarkStatus,
    Paper,
    Result,
    ResultRun,
    SchemeKind,
)

CODE = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$"


class SchemeVersionSerializer(serializers.ModelSerializer[GradingSchemeVersion]):
    class Meta:
        model = GradingSchemeVersion
        fields = ["id", "number", "definition", "frozen_at", "created_at"]
        read_only_fields = fields


class GradingSchemeSerializer(serializers.ModelSerializer[GradingScheme]):
    versions = SchemeVersionSerializer(many=True, read_only=True)

    class Meta:
        model = GradingScheme
        fields = [
            "id",
            "institution",
            "code",
            "name",
            "name_i18n",
            "kind",
            "current_version",
            "archived_at",
            "versions",
        ]
        read_only_fields = fields


class SchemeCreateSerializer(serializers.Serializer[Any]):
    institution = serializers.UUIDField()
    code = serializers.RegexField(r"^[a-z][a-z0-9_]{1,31}$")
    name = serializers.CharField(max_length=160)
    name_i18n = serializers.DictField(child=serializers.CharField(max_length=160), required=False)
    kind = serializers.ChoiceField(choices=SchemeKind.choices)
    definition = serializers.DictField()


class SchemeVersionCreateSerializer(serializers.Serializer[Any]):
    definition = serializers.DictField()


class SchemeAdoptSerializer(serializers.Serializer[Any]):
    institution = serializers.UUIDField()


class PreviewSubjectSerializer(serializers.Serializer[Any]):
    subject = serializers.CharField(max_length=32)
    marks = serializers.DecimalField(max_digits=6, decimal_places=2, min_value=0)
    full_marks = serializers.DecimalField(max_digits=6, decimal_places=2, min_value=1)
    credits = serializers.DecimalField(
        max_digits=5, decimal_places=2, min_value=0, required=False, allow_null=True
    )
    optional = serializers.BooleanField(default=False)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        if attrs["marks"] > attrs["full_marks"]:
            raise serializers.ValidationError({"marks": "Above the full marks."})
        return attrs


class SchemePreviewSerializer(serializers.Serializer[Any]):
    kind = serializers.ChoiceField(choices=SchemeKind.choices)
    definition = serializers.DictField()
    subjects = serializers.ListField(child=PreviewSubjectSerializer(), max_length=30)


class PreviewSubjectResultSerializer(serializers.Serializer[Any]):
    subject = serializers.CharField()
    percentage = serializers.DecimalField(max_digits=6, decimal_places=2)
    letter = serializers.CharField(allow_blank=True)
    point = serializers.DecimalField(max_digits=4, decimal_places=2, allow_null=True)
    passed = serializers.BooleanField()


class SchemePreviewResultSerializer(serializers.Serializer[Any]):
    percentage = serializers.DecimalField(max_digits=6, decimal_places=2)
    gpa = serializers.DecimalField(max_digits=4, decimal_places=2, allow_null=True)
    grade = serializers.CharField(allow_blank=True)
    passed = serializers.BooleanField()
    reasons = serializers.ListField(child=serializers.CharField())
    subjects = PreviewSubjectResultSerializer(many=True)


class ExamComponentSerializer(serializers.ModelSerializer[ExamComponent]):
    class Meta:
        model = ExamComponent
        fields = [
            "id",
            "subject",
            "code",
            "name",
            "name_i18n",
            "full_marks",
            "pass_marks",
            "weight",
            "order",
        ]
        read_only_fields = fields


class ExamPartSerializer(serializers.ModelSerializer[CompositePart]):
    class Meta:
        model = CompositePart
        fields = ["id", "source", "weight"]
        read_only_fields = fields


class ExamSerializer(serializers.ModelSerializer[Exam]):
    units = serializers.SerializerMethodField()
    scheme = serializers.UUIDField(source="scheme_version.scheme_id", default=None, read_only=True)
    scheme_version_number = serializers.IntegerField(
        source="scheme_version.number", default=None, read_only=True
    )

    class Meta:
        model = Exam
        fields = [
            "id",
            "institution",
            "year",
            "term",
            "code",
            "name",
            "name_i18n",
            "kind",
            "scheme",
            "scheme_version",
            "scheme_version_number",
            "start_date",
            "end_date",
            "status",
            "units",
        ]
        read_only_fields = fields

    def get_units(self, obj: Exam) -> list[str]:
        return [str(u.unit_id) for u in obj.units.all()]


class ExamDetailSerializer(serializers.Serializer[Any]):
    exam = ExamSerializer()
    components = ExamComponentSerializer(many=True)
    parts = ExamPartSerializer(many=True)
    papers = serializers.IntegerField()
    can_manage = serializers.BooleanField()


class ExamCreateSerializer(serializers.Serializer[Any]):
    institution = serializers.UUIDField()
    year = serializers.UUIDField()
    term = serializers.UUIDField(required=False, allow_null=True)
    code = serializers.RegexField(CODE)
    name = serializers.CharField(max_length=160)
    name_i18n = serializers.DictField(child=serializers.CharField(max_length=160), required=False)
    kind = serializers.ChoiceField(choices=ExamKind.choices)
    scheme = serializers.UUIDField(required=False, allow_null=True)
    start_date = serializers.DateField()
    end_date = serializers.DateField(required=False, allow_null=True)
    units = serializers.ListField(child=serializers.UUIDField(), min_length=1, max_length=200)


class ExamUpdateSerializer(serializers.Serializer[Any]):
    name = serializers.CharField(max_length=160, required=False)
    name_i18n = serializers.DictField(child=serializers.CharField(max_length=160), required=False)
    scheme = serializers.UUIDField(required=False)
    start_date = serializers.DateField(required=False)
    end_date = serializers.DateField(required=False, allow_null=True)
    units = serializers.ListField(
        child=serializers.UUIDField(), min_length=1, max_length=200, required=False
    )


class ExamTransitionSerializer(serializers.Serializer[Any]):
    to = serializers.ChoiceField(
        choices=[
            ExamStatus.DRAFT,
            ExamStatus.SCHEDULED,
            ExamStatus.MARKS_OPEN,
            ExamStatus.MARKS_CLOSED,
        ]
    )


class ComponentInputSerializer(serializers.Serializer[Any]):
    subject = serializers.UUIDField(required=False, allow_null=True)
    code = serializers.RegexField(r"^[a-z][a-z0-9_]{0,31}$")
    name = serializers.CharField(max_length=80)
    name_i18n = serializers.DictField(child=serializers.CharField(max_length=80), required=False)
    full_marks = serializers.DecimalField(max_digits=6, decimal_places=2, min_value=1)
    pass_marks = serializers.DecimalField(
        max_digits=6, decimal_places=2, min_value=0, required=False, allow_null=True
    )
    weight = serializers.DecimalField(
        max_digits=5,
        decimal_places=2,
        min_value=Decimal("0.01"),
        required=False,
    )
    order = serializers.IntegerField(min_value=0, max_value=100, required=False)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        if attrs.get("pass_marks") is not None and attrs["pass_marks"] > attrs["full_marks"]:
            raise serializers.ValidationError({"pass_marks": "Above the full marks."})
        return attrs


class ComponentsSerializer(serializers.Serializer[Any]):
    components = serializers.ListField(child=ComponentInputSerializer(), max_length=12)


class PartInputSerializer(serializers.Serializer[Any]):
    source_exam = serializers.UUIDField()
    weight = serializers.DecimalField(max_digits=5, decimal_places=2, min_value=Decimal("0.01"))


class PartsSerializer(serializers.Serializer[Any]):
    parts = serializers.ListField(child=PartInputSerializer(), min_length=1, max_length=10)


class ExamPaperSerializer(serializers.ModelSerializer[Paper]):
    subject_name = serializers.CharField(source="offering.subject.name", read_only=True)
    unit_name = serializers.CharField(source="offering.unit.name", read_only=True)

    class Meta:
        model = Paper
        fields = [
            "id",
            "exam",
            "offering",
            "subject_name",
            "unit_name",
            "date",
            "start_time",
            "duration_minutes",
            "room_ref",
            "state",
            "version",
            "submitted_at",
            "locked_at",
        ]
        read_only_fields = fields


class PapersAddSerializer(serializers.Serializer[Any]):
    offerings = serializers.ListField(
        child=serializers.UUIDField(), required=False, allow_null=True, max_length=200
    )


class PaperScheduleSerializer(serializers.Serializer[Any]):
    date = serializers.DateField(allow_null=True)
    start_time = serializers.TimeField(required=False, allow_null=True)
    duration_minutes = serializers.IntegerField(
        min_value=1, max_value=720, required=False, allow_null=True
    )
    room_ref = serializers.UUIDField(required=False, allow_null=True)


# ------------------------------------------------------------------ marks entry (Phase 9 M4)
class MarkCellSerializer(serializers.Serializer[Any]):
    component = serializers.UUIDField()
    marks = serializers.DecimalField(max_digits=6, decimal_places=2, allow_null=True)
    status = serializers.ChoiceField(choices=MarkStatus.choices, allow_null=True)
    remark = serializers.CharField(allow_blank=True)


class MarkRowSerializer(serializers.Serializer[Any]):
    student_id = serializers.UUIDField()
    name = serializers.CharField()
    number = serializers.CharField()
    roll_number = serializers.CharField()
    cells = MarkCellSerializer(many=True)


class MarksSheetSerializer(serializers.Serializer[Any]):
    paper = ExamPaperSerializer()
    exam_status = serializers.ChoiceField(choices=ExamStatus.choices)
    components = ExamComponentSerializer(many=True)
    rows = MarkRowSerializer(many=True)
    can_enter = serializers.BooleanField()
    can_moderate = serializers.BooleanField()


class MarkEntrySerializer(serializers.Serializer[Any]):
    student = serializers.UUIDField()
    component = serializers.UUIDField()
    marks = serializers.DecimalField(
        max_digits=6, decimal_places=2, min_value=Decimal(0), required=False, allow_null=True
    )
    status = serializers.ChoiceField(choices=MarkStatus.choices, default=MarkStatus.PRESENT)
    remark = serializers.CharField(max_length=160, required=False, allow_blank=True)


class MarksSaveSerializer(serializers.Serializer[Any]):
    version = serializers.IntegerField(min_value=1)
    entries = serializers.ListField(child=MarkEntrySerializer(), max_length=5000)
    reason = serializers.CharField(max_length=300, required=False, allow_blank=True)


class SheetVersionSerializer(serializers.Serializer[Any]):
    version = serializers.IntegerField(min_value=1)


class SheetUnlockSerializer(serializers.Serializer[Any]):
    reason = serializers.CharField(max_length=300)


class MarksImportSerializer(serializers.Serializer[Any]):
    version = serializers.IntegerField(min_value=1)
    csv = serializers.CharField(max_length=500_000)
    reason = serializers.CharField(max_length=300, required=False, allow_blank=True)


class MyPaperSerializer(ExamPaperSerializer):
    exam_name = serializers.CharField(source="exam.name", read_only=True)
    exam_status = serializers.CharField(source="exam.status", read_only=True)

    class Meta(ExamPaperSerializer.Meta):
        fields = [*ExamPaperSerializer.Meta.fields, "exam_name", "exam_status"]
        read_only_fields = fields


# ------------------------------------------------------------------ result runs (Phase 9 M5)
class ResultRunSerializer(serializers.ModelSerializer[ResultRun]):
    stale = serializers.SerializerMethodField()
    students = serializers.IntegerField(source="results.count", read_only=True)

    class Meta:
        model = ResultRun
        fields = [
            "id",
            "exam",
            "number",
            "status",
            "draft",
            "scheme_version",
            "settings",
            "input_hash",
            "started_by",
            "finished_at",
            "published_at",
            "unpublished_at",
            "created_at",
            "stale",
            "students",
        ]
        read_only_fields = fields

    def get_stale(self, obj: ResultRun) -> bool:
        from apps.examinations.processing import is_stale

        return is_stale(obj)


class ResultSubjectSerializer(serializers.Serializer[Any]):
    subject = serializers.UUIDField()
    marks = serializers.DecimalField(max_digits=8, decimal_places=2)
    full_marks = serializers.DecimalField(max_digits=8, decimal_places=2)
    percentage = serializers.DecimalField(max_digits=6, decimal_places=2)
    letter = serializers.CharField(allow_blank=True)
    point = serializers.DecimalField(max_digits=4, decimal_places=2, allow_null=True)
    passed = serializers.BooleanField()
    optional = serializers.BooleanField()
    reasons = serializers.ListField(child=serializers.CharField())


class ExamResultSerializer(serializers.ModelSerializer[Result]):
    name = serializers.CharField(source="student.name", read_only=True)
    number = serializers.CharField(source="student.number", read_only=True)
    subjects = ResultSubjectSerializer(many=True, read_only=True)
    positions = serializers.SerializerMethodField()

    class Meta:
        model = Result
        fields = [
            "id",
            "student",
            "name",
            "number",
            "total",
            "percentage",
            "gpa",
            "grade",
            "passed",
            "eligible",
            "positions",
            "subjects",
            "messages",
        ]
        read_only_fields = fields

    def get_positions(self, obj: Result) -> dict[str, int | None]:
        return {k: v for k, v in obj.positions.items() if not k.startswith("_")}


class ResultRunDetailSerializer(serializers.Serializer[Any]):
    run = ResultRunSerializer()
    results = ExamResultSerializer(many=True)


class RunChangeValuesSerializer(serializers.Serializer[Any]):
    total = serializers.DecimalField(max_digits=8, decimal_places=2)
    gpa = serializers.DecimalField(max_digits=4, decimal_places=2, allow_null=True)
    grade = serializers.CharField(allow_blank=True)
    passed = serializers.BooleanField()
    eligible = serializers.BooleanField()


class RunChangeSerializer(serializers.Serializer[Any]):
    student = serializers.UUIDField()
    before = RunChangeValuesSerializer(allow_null=True)
    after = RunChangeValuesSerializer(allow_null=True)


# ------------------------------------------------------------------ publication and portal (M6)
class RunUnpublishSerializer(serializers.Serializer[Any]):
    reason = serializers.CharField(max_length=300)


class PortalSubjectResultSerializer(ResultSubjectSerializer):
    name = serializers.CharField(allow_blank=True)


class PortalExamResultSerializer(serializers.Serializer[Any]):
    exam = serializers.UUIDField()
    exam_name = serializers.CharField()
    exam_kind = serializers.ChoiceField(choices=ExamKind.choices)
    published_at = serializers.DateTimeField()
    total = serializers.DecimalField(max_digits=8, decimal_places=2)
    percentage = serializers.DecimalField(max_digits=6, decimal_places=2)
    gpa = serializers.DecimalField(max_digits=4, decimal_places=2, allow_null=True)
    grade = serializers.CharField(allow_blank=True)
    passed = serializers.BooleanField()
    positions = serializers.DictField(child=serializers.IntegerField(allow_null=True))
    subjects = PortalSubjectResultSerializer(many=True)


class PortalResultsSerializer(serializers.Serializer[Any]):
    student = serializers.UUIDField()
    results = PortalExamResultSerializer(many=True)
    cgpa = serializers.DecimalField(max_digits=4, decimal_places=2, allow_null=True)
    credits = serializers.DecimalField(max_digits=7, decimal_places=2, allow_null=True)
