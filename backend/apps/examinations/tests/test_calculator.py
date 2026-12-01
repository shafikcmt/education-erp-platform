"""The grading calculator (Phase 9 M2; ADR-085), tested against each preset's starting scheme with
hand-computed results: boundaries, component pass marks, absent and exempt components, the
optional-subject rule, credit weighting, divisions, pass/fail, composite weights, merit
positions and the reproducibility hash. No database."""

from __future__ import annotations

import random
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

from apps.examinations.calculator import (
    ComponentInput,
    SchemeError,
    StudentInput,
    SubjectInput,
    combine,
    input_hash,
    parse_scheme,
    positions,
    student_result,
    subject_result,
)

D = Decimal  # a short alias keeps the hand-computed fixtures readable
PRESETS = Path(__file__).resolve().parents[2] / "customization" / "presets"


def preset_scheme(preset: str, code: str):
    data = yaml.safe_load((PRESETS / f"{preset}.v4.yaml").read_text())
    for raw in data["settings"]["examinations.starting_schemes"]:
        if raw["code"] == code:
            return raw["kind"], raw["definition"]
    raise LookupError(code)


def scheme(preset: str, code: str, **changes):
    kind, definition = preset_scheme(preset, code)
    return parse_scheme(kind, {**definition, **changes})


def one(subject: str, marks: str | None, full: str = "100", **kw) -> SubjectInput:
    status = kw.pop("status", "present")
    pass_marks = kw.pop("pass_marks", None)
    component = ComponentInput(
        code="written", full_marks=D(full), marks=None if marks is None else D(marks),
        status=status, pass_marks=None if pass_marks is None else D(pass_marks),
    )  # fmt: skip
    return SubjectInput(subject=subject, components=(component,), **kw)


def bangla(written: str, mcq: str) -> SubjectInput:
    return SubjectInput(
        subject="bangla",
        components=(
            ComponentInput("written", D(70), D(written), pass_marks=D(23)),
            ComponentInput("mcq", D(30), D(mcq), pass_marks=D(10)),
        ),
    )


# ------------------------------------------------------------------ GPA 5 (school, college, Alia)
@pytest.mark.parametrize("preset", ["school.general", "college.general", "madrasa.general"])
def test_gpa5_letters_points_optional_bonus_and_overall_grade(preset):
    gpa5 = scheme(preset, "gpa5")
    student = StudentInput(
        "s1",
        (
            bangla("56", "24"),  # 80/100 -> A+ 5.00
            one("maths", "72.50"),  # A 4.00
            one("english", "59.99"),  # just below A- -> B 3.00
            one("agri", "75", optional=True),  # A 4.00: 2.00 above the threshold
        ),
    )
    result = student_result(gpa5, student)
    by = {s.subject: s for s in result.subjects}
    assert (by["bangla"].percentage, by["bangla"].letter, by["bangla"].point) == (
        D("80.00"), "A+", D("5.00"),
    )  # fmt: skip
    assert (by["maths"].letter, by["english"].letter) == ("A", "B")
    # (5.00 + 4.00 + 3.00 + bonus 2.00) / 3 counted subjects = 4.666... -> 4.67
    assert result.gpa == D("4.67") and result.grade == "A" and result.passed
    assert (result.total, result.full_total, result.percentage) == (
        D("287.49"), D("400"), D("71.87"),
    )  # fmt: skip


def test_gpa5_boundaries_component_pass_marks_and_failure():
    gpa5 = scheme("school.general", "gpa5")
    assert subject_result(gpa5, one("x", "33")).letter == "D"
    assert subject_result(gpa5, one("x", "32.99")).letter == "F"
    assert subject_result(gpa5, one("x", "80")).point == D("5.00")
    # 22 written is below the written pass marks (23): the subject fails although 50% is a B.
    failed = subject_result(gpa5, bangla("22", "28"))
    assert (failed.percentage, failed.letter, failed.passed) == (D("50.00"), "F", False)
    assert failed.reasons == ("component_failed:written",)
    result = student_result(gpa5, StudentInput("s2", (bangla("22", "28"), one("maths", "95"))))
    assert (result.passed, result.gpa, result.grade) == (False, D("0.00"), "F")
    assert result.reasons == ("subject_failed",)


def test_gpa5_optional_subject_never_fails_the_result_and_gpa_is_capped():
    gpa5 = scheme("school.general", "gpa5")
    result = student_result(
        gpa5, StudentInput("s", (one("a", "90"), one("b", "90"), one("o", "10", optional=True)))
    )
    assert result.passed and result.gpa == D("5.00")
    # Three A+ and an optional A+ (3.00 above the threshold): (15 + 3) / 3 = 6 -> capped at 5.
    capped = student_result(
        gpa5,
        StudentInput(
            "s", (one("a", "90"), one("b", "90"), one("c", "90"), one("o", "90", optional=True))
        ),
    )
    assert capped.gpa == D("5.00")


def test_absent_and_exempt_components():
    gpa5 = scheme("school.general", "gpa5")
    subject = SubjectInput(
        "sci",
        (
            ComponentInput("written", D(50), D(40)),
            ComponentInput("practical", D(25), None, status="absent"),
            ComponentInput("viva", D(25), None, status="exempt"),
        ),
    )
    zero = subject_result(gpa5, subject)  # 40 / 75 = 53.33% -> B
    assert (zero.marks, zero.full_marks, zero.percentage, zero.letter) == (
        D(40), D(75), D("53.33"), "B",
    )  # fmt: skip
    failed = subject_result(gpa5, subject, absent_counts_as="fail")
    assert (failed.passed, failed.letter, failed.reasons) == (False, "F", ("absent:practical",))
    cheat = subject_result(gpa5, one("x", None, status="malpractice"))
    assert (cheat.passed, cheat.reasons) == (False, ("malpractice:written", "failing_band"))
    # A wholly exempt subject is left out of the result.
    result = student_result(
        gpa5, StudentInput("s", (one("a", "80"), one("b", None, status="exempt")))
    )
    assert [s.subject for s in result.subjects] == ["a"] and result.gpa == D("5.00")


def test_rounding_mode_down():
    gpa5 = scheme("school.general", "gpa5", rounding={"percentage": 2, "gpa": 2, "mode": "down"})
    result = student_result(
        gpa5,
        StudentInput(
            "s",
            (
                bangla("56", "24"),
                one("m", "72.5"),
                one("e", "59.99"),
                one("o", "75", optional=True),
            ),
        ),
    )
    assert result.gpa == D("4.66")


# ------------------------------------------------------------------ credit GPA 4 (university)
def test_credit_weighted_gpa_without_failing_the_term():
    cgpa4 = scheme("university.credit", "cgpa4")
    student = StudentInput(
        "u1",
        (
            one("c1", "85", credits=D(3)),  # A+ 4.00
            one("c2", "62", credits=D("1.5")),  # B 3.00
            one("c3", "38", credits=D(3)),  # F 0.00 (the course is failed, the term is not)
        ),
    )
    result = student_result(cgpa4, student)
    # (4.00 x 3 + 3.00 x 1.5 + 0 x 3) / 7.5 = 16.5 / 7.5 = 2.20 -> D (the highest point <= 2.20)
    assert (result.gpa, result.grade, result.passed) == (D("2.20"), "D", True)
    assert {s.subject: s.letter for s in result.subjects} == {"c1": "A+", "c2": "B", "c3": "F"}
    assert subject_result(cgpa4, one("x", "74.99")).letter == "A-"


# ------------------------------------------------------------------ divisions (madrasa placeholder)
def test_division_scheme_places_students_in_divisions():
    divisions = scheme("madrasa.general", "division")
    first = student_result(divisions, StudentInput("m1", (one("a", "82"), one("b", "82"))))
    assert (first.grade, first.passed) == ("Division 1 (placeholder)", True)
    third = student_result(divisions, StudentInput("m2", (one("a", "64.99"),)))
    assert third.grade == "Division 3 (placeholder)"
    failed = student_result(divisions, StudentInput("m3", (one("a", "90"), one("b", "32"))))
    assert (failed.grade, failed.passed) == ("Fail", False)


# ------------------------------------------------------------------ percentage and pass/fail
def test_percentage_scheme_with_a_subject_pass_percentage():
    percent = scheme("coaching.general", "percent")
    ok = student_result(percent, StudentInput("c1", (one("a", "40"), one("b", "90"))))
    assert (ok.passed, ok.percentage, ok.gpa, ok.grade) == (True, D("65.00"), None, "")
    low = student_result(percent, StudentInput("c2", (one("a", "39.99"), one("b", "90"))))
    assert (low.passed, low.reasons) == (False, ("subject_failed",))


def test_pass_fail_scheme():
    passfail = scheme("training.general", "passfail")
    assert student_result(passfail, StudentInput("t", (one("a", "50"),))).grade == "Pass"
    failed = student_result(passfail, StudentInput("t", (one("a", "49.99"),)))
    assert (failed.grade, failed.passed) == ("Fail", False)


# ------------------------------------------------------------------ composite exams
def test_composite_weights():
    combined = combine([(D(30), {"m": D(60), "e": D(50)}), (D(70), {"m": D(80)})])
    assert combined == {"e": D(15), "m": D(74)}  # English missing from the final counts as 0
    with pytest.raises(ValueError, match="sum to 100"):
        combine([(D(30), {"m": D(60)}), (D(60), {"m": D(80)})])


# ------------------------------------------------------------------ merit positions
def _results():
    gpa5 = scheme("school.general", "gpa5")
    marks = {"s1": "95", "s2": "95", "s3": "85", "s4": "20", "s5": "70"}
    return [student_result(gpa5, StudentInput(s, (one("a", m),))) for s, m in marks.items()]


def test_merit_positions_standard_and_dense_per_group():
    results = _results()
    groups = {
        "section": {"s1": "A", "s2": "A", "s3": "A", "s4": "A", "s5": "B"},
        "class": dict.fromkeys(("s1", "s2", "s3", "s4", "s5"), "six"),
    }
    standard = positions(results, groups)
    assert {s: p["section"] for s, p in standard.items()} == {
        "s1": 1, "s2": 1, "s3": 3, "s4": None, "s5": 1,
    }  # fmt: skip
    assert {s: p["class"] for s, p in standard.items()} == {
        "s1": 1, "s2": 1, "s3": 3, "s4": None, "s5": 4,
    }  # fmt: skip
    dense = positions(results, groups, ranking="dense")
    assert {s: p["class"] for s, p in dense.items()} == {
        "s1": 1, "s2": 1, "s3": 2, "s4": None, "s5": 3,
    }  # fmt: skip
    with_failed = positions(results, {"class": groups["class"]}, position_for_failed=True)
    assert with_failed["s4"]["class"] == 5  # last, never ahead of a student who passed
    with pytest.raises(ValueError, match="ranking"):
        positions(results, groups, ranking="olympic")


# ------------------------------------------------------------------ reproducibility
def _cohort():
    return [
        StudentInput(
            f"s{i}",
            (
                bangla(str(30 + i), str(10 + i)),
                one("maths", f"{50 + i}.5"),
                one("agri", str(60 + i), optional=True),
            ),
        )
        for i in range(12)
    ]


def test_input_order_never_changes_results_or_the_hash():
    kind, definition = preset_scheme("school.general", "gpa5")
    gpa5 = parse_scheme(kind, definition)
    cohort = _cohort()
    settings = {"absent_counts_as": "zero"}
    expected = {s.student: student_result(gpa5, s) for s in cohort}
    expected_hash = input_hash(definition, cohort, settings)
    rng = random.Random(9)  # deterministic shuffles
    for _ in range(20):
        shuffled = [
            StudentInput(s.student, tuple(rng.sample(s.subjects, len(s.subjects))))
            for s in rng.sample(cohort, len(cohort))
        ]
        assert {s.student: student_result(gpa5, s) for s in shuffled} == expected
        assert input_hash(definition, shuffled, settings) == expected_hash


def test_the_hash_changes_with_any_input_and_ignores_trailing_zeros():
    _, definition = preset_scheme("school.general", "gpa5")
    base = [StudentInput("s", (one("m", "72.5"),))]
    h = input_hash(definition, base, {"absent_counts_as": "zero"})
    assert len(h) == 64
    assert input_hash(definition, [StudentInput("s", (one("m", "72.50"),))],
                      {"absent_counts_as": "zero"}) == h  # fmt: skip
    assert input_hash(definition, [StudentInput("s", (one("m", "72.75"),))],
                      {"absent_counts_as": "zero"}) != h  # fmt: skip
    assert input_hash(definition, base, {"absent_counts_as": "fail"}) != h
    assert input_hash({**definition, "pass": {}}, base, {"absent_counts_as": "zero"}) != h


# ------------------------------------------------------------------ validation
@pytest.mark.parametrize(
    ("kind", "definition", "message"),
    [
        ("letters", {}, "kind"),
        ("gpa", {"scale_max": "5", "bands": []}, "needs bands"),
        ("gpa", {"scale_max": "5", "bands": [{"min": "33", "letter": "D", "point": "1"}]},
         "start at 0"),
        ("gpa", {"scale_max": "5", "bands": [{"min": "0", "letter": "F", "point": "0"},
                                            {"min": "0", "letter": "D", "point": "1"}]},
         "same percentage"),
        ("gpa", {"scale_max": "5", "bands": [{"min": "50", "letter": "B", "point": "1"},
                                            {"min": "0", "letter": "F", "point": "2"}]},
         "must not rise"),
        ("gpa", {"scale_max": "5", "bands": [{"min": "0", "letter": "F", "point": "9"}]},
         "scale maximum"),
        ("gpa", {"scale_max": "5", "bands": [{"min": "101", "letter": "F", "point": "0"}]},
         "between 0 and 100"),
        ("division", {"bands": []}, "needs divisions"),
        ("pass_fail", {}, "pass_percent"),
        ("percentage", {"rounding": {"percentage": 9}}, "rounding.percentage"),
        ("percentage", {"optional_subject": {"threshold": "2"}}, "optional_subject"),
    ],
)  # fmt: skip
def test_invalid_definitions_are_refused_with_every_reason(kind, definition, message):
    with pytest.raises(SchemeError, match=message):
        parse_scheme(kind, definition)


def test_every_preset_starting_scheme_is_valid():
    for path in sorted(PRESETS.glob("*.v4.yaml")):
        schemes = yaml.safe_load(path.read_text())["settings"]["examinations.starting_schemes"]
        assert schemes, path.name
        for raw in schemes:
            parse_scheme(raw["kind"], raw["definition"])
            assert {"en", "bn"} <= set(raw["name"]), path.name
