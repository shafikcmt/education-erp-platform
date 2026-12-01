"""The grading calculator (Phase 9 M2; ADR-085): a pure module.

No database, no clock, no settings lookups: every input arrives as an argument, so the same
inputs always give the same output, and the processing run (M5) can hash its inputs. Decimal
arithmetic only, with explicit rounding.

**Scheme definition** (stored in ``GradingSchemeVersion.definition``, validated here):

* ``bands``: ``[{"min": "80", "letter": "A+", "point": "5.00", "fail": false, "label": {...}}]``.
  Percentage bands, ``min`` inclusive, covering 0-100 without gaps (one band must start at 0).
  ``point`` is required for ``gpa`` schemes. A ``fail`` band fails the subject.
* ``rounding``: ``{"percentage": 2, "gpa": 2, "mode": "half_up" | "down"}`` (decimals).
* ``pass``: ``{"subject_percent": "33" | null, "component_pass_marks": true,
  "any_subject_fail_fails": true, "min_percentage": null, "min_gpa": null,
  "gpa_zero_on_fail": true}``.
* ``gpa`` schemes: ``scale_max`` and an optional ``optional_subject`` rule
  ``{"threshold": "2.00"}``: the points of an optional subject above the threshold are added to
  the total points; the subject is not counted in the divisor and never fails the result.
* ``division`` schemes: ``divisions`` ``[{"min": "60", "label": {...}, "code": "first"}]`` and
  ``fail_label``.
* ``pass_fail`` schemes: ``pass_percent``.

**Marks:** a subject's percentage is ``sum(marks x weight) / sum(full marks x weight) x 100``
over its components (with weight 1 everywhere, simply the total marks over the full marks).
Exempt components are left out. Absent components count as zero, or fail the subject when the
``absent_counts_as`` setting is ``fail``. Malpractice fails the subject.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

KINDS = ("gpa", "percentage", "division", "pass_fail")
STATUSES = ("present", "absent", "exempt", "malpractice")
HUNDRED = Decimal(100)
ZERO = Decimal(0)


class SchemeError(ValueError):
    """The scheme definition is invalid; ``errors`` lists every problem found."""

    def __init__(self, errors: list[str]) -> None:
        super().__init__("; ".join(errors))
        self.errors = errors


# ------------------------------------------------------------------ inputs and outputs
@dataclass(frozen=True)
class ComponentInput:
    code: str
    full_marks: Decimal
    marks: Decimal | None = None
    status: str = "present"
    pass_marks: Decimal | None = None
    weight: Decimal = Decimal(1)


@dataclass(frozen=True)
class SubjectInput:
    subject: str  # an id; never a name
    components: tuple[ComponentInput, ...]
    credits: Decimal | None = None
    optional: bool = False


@dataclass(frozen=True)
class StudentInput:
    student: str
    subjects: tuple[SubjectInput, ...]


@dataclass(frozen=True)
class SubjectResult:
    subject: str
    marks: Decimal
    full_marks: Decimal
    percentage: Decimal
    letter: str
    point: Decimal | None
    passed: bool
    optional: bool
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class StudentResult:
    student: str
    total: Decimal
    full_total: Decimal
    percentage: Decimal
    gpa: Decimal | None
    grade: str
    passed: bool
    subjects: tuple[SubjectResult, ...]
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class Scheme:
    kind: str
    bands: tuple[dict[str, Any], ...]  # sorted by min, descending
    percentage_places: int
    gpa_places: int
    rounding: str
    subject_percent: Decimal | None
    component_pass_marks: bool
    any_subject_fail_fails: bool
    min_percentage: Decimal | None
    min_gpa: Decimal | None
    gpa_zero_on_fail: bool
    scale_max: Decimal | None
    optional_threshold: Decimal | None
    divisions: tuple[dict[str, Any], ...] = field(default=())
    fail_label: str = "Fail"
    pass_percent: Decimal | None = None


# ------------------------------------------------------------------ validation
def _dec(value: Any, where: str, errors: list[str], *, required: bool = True) -> Decimal | None:
    if value is None or value == "":
        if required:
            errors.append(f"{where}: required")
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        errors.append(f"{where}: not a number")
        return None
    if not number.is_finite():
        errors.append(f"{where}: not a number")
        return None
    return number


def _percent(value: Any, where: str, errors: list[str], *, required: bool = True) -> Decimal | None:
    number = _dec(value, where, errors, required=required)
    if number is not None and not ZERO <= number <= HUNDRED:
        errors.append(f"{where}: must be between 0 and 100")
    return number


def _label(raw: Any) -> str:
    if isinstance(raw, Mapping):
        return str(raw.get("en") or next(iter(raw.values()), ""))
    return str(raw or "")


def parse_scheme(kind: str, definition: Mapping[str, Any]) -> Scheme:
    """Validate a definition and return the normalised scheme, or raise ``SchemeError``."""
    errors: list[str] = []
    if kind not in KINDS:
        raise SchemeError([f"kind: must be one of {', '.join(KINDS)}"])
    if not isinstance(definition, Mapping):
        raise SchemeError(["definition: must be an object"])
    rounding = definition.get("rounding") or {}
    places_p = rounding.get("percentage", 2)
    places_g = rounding.get("gpa", 2)
    mode = rounding.get("mode", "half_up")
    for name, places in (("percentage", places_p), ("gpa", places_g)):
        if not isinstance(places, int) or isinstance(places, bool) or not 0 <= places <= 4:
            errors.append(f"rounding.{name}: an integer from 0 to 4")
    if mode not in ("half_up", "down"):
        errors.append("rounding.mode: half_up or down")

    scale_max = None
    if kind == "gpa":
        scale_max = _dec(definition.get("scale_max"), "scale_max", errors)
        if scale_max is not None and scale_max <= 0:
            errors.append("scale_max: must be positive")

    bands: list[dict[str, Any]] = []
    raw_bands = definition.get("bands") or []
    if not isinstance(raw_bands, list):
        errors.append("bands: must be a list")
        raw_bands = []
    if kind == "gpa" and not raw_bands:
        errors.append("bands: a grade point scheme needs bands")
    for i, raw in enumerate(raw_bands):
        if not isinstance(raw, Mapping):
            errors.append(f"bands[{i}]: must be an object")
            continue
        minimum = _percent(raw.get("min"), f"bands[{i}].min", errors)
        letter = str(raw.get("letter") or "").strip()
        if not letter or len(letter) > 16:
            errors.append(f"bands[{i}].letter: 1 to 16 characters")
        point = _dec(raw.get("point"), f"bands[{i}].point", errors, required=kind == "gpa")
        if point is not None and (point < 0 or (scale_max is not None and point > scale_max)):
            errors.append(f"bands[{i}].point: between 0 and the scale maximum")
        bands.append(
            {
                "min": minimum,
                "letter": letter,
                "point": point,
                "fail": bool(raw.get("fail", False)),
                "label": raw.get("label") or {},
            }
        )
    if bands and not errors:
        mins = [b["min"] for b in bands]
        if len(set(mins)) != len(mins):
            errors.append("bands: two bands start at the same percentage")
        if ZERO not in mins:
            errors.append("bands: one band must start at 0 so every mark has a grade")
        bands.sort(key=lambda b: b["min"], reverse=True)
        if kind == "gpa" and any(
            bands[i]["point"] < bands[i + 1]["point"] for i in range(len(bands) - 1)
        ):
            errors.append("bands: grade points must not rise as the percentage falls")

    passing = definition.get("pass") or {}
    if not isinstance(passing, Mapping):
        errors.append("pass: must be an object")
        passing = {}
    subject_percent = _percent(
        passing.get("subject_percent"), "pass.subject_percent", errors, required=False
    )
    min_percentage = _percent(
        passing.get("min_percentage"), "pass.min_percentage", errors, required=False
    )
    min_gpa = _dec(passing.get("min_gpa"), "pass.min_gpa", errors, required=False)

    optional_threshold = None
    optional = definition.get("optional_subject")
    if optional is not None:
        if kind != "gpa" or not isinstance(optional, Mapping):
            errors.append("optional_subject: only for grade point schemes, as an object")
        else:
            optional_threshold = _dec(
                optional.get("threshold"), "optional_subject.threshold", errors
            )

    divisions: list[dict[str, Any]] = []
    if kind == "division":
        raw_divisions = definition.get("divisions") or []
        if not isinstance(raw_divisions, list) or not raw_divisions:
            errors.append("divisions: a division scheme needs divisions")
            raw_divisions = []
        for i, raw in enumerate(raw_divisions):
            if not isinstance(raw, Mapping):
                errors.append(f"divisions[{i}]: must be an object")
                continue
            minimum = _percent(raw.get("min"), f"divisions[{i}].min", errors)
            code = str(raw.get("code") or "").strip()
            if not code or len(code) > 32:
                errors.append(f"divisions[{i}].code: 1 to 32 characters")
            divisions.append({"min": minimum, "code": code, "label": raw.get("label") or {}})
        if divisions and not errors:
            divisions.sort(key=lambda d: d["min"], reverse=True)

    pass_percent = None
    if kind == "pass_fail":
        pass_percent = _percent(definition.get("pass_percent"), "pass_percent", errors)

    if errors:
        raise SchemeError(errors)
    return Scheme(
        kind=kind,
        bands=tuple(bands),
        percentage_places=places_p,
        gpa_places=places_g,
        rounding=mode,
        subject_percent=subject_percent,
        component_pass_marks=bool(passing.get("component_pass_marks", True)),
        any_subject_fail_fails=bool(passing.get("any_subject_fail_fails", True)),
        min_percentage=min_percentage,
        min_gpa=min_gpa,
        gpa_zero_on_fail=bool(passing.get("gpa_zero_on_fail", True)),
        scale_max=scale_max,
        optional_threshold=optional_threshold,
        divisions=tuple(divisions),
        fail_label=_label(definition.get("fail_label")) or "Fail",
        pass_percent=pass_percent,
    )


# ------------------------------------------------------------------ calculation
def _round(value: Decimal, places: int, mode: str) -> Decimal:
    quantum = Decimal(1).scaleb(-places)
    return value.quantize(quantum, rounding=ROUND_DOWN if mode == "down" else ROUND_HALF_UP)


def _band(scheme: Scheme, percentage: Decimal) -> dict[str, Any] | None:
    for band in scheme.bands:  # descending
        if percentage >= band["min"]:
            return band
    return None


def _fail_band(scheme: Scheme) -> dict[str, Any] | None:
    failing = [b for b in scheme.bands if b["fail"]]
    return failing[-1] if failing else None  # the lowest failing band


def subject_result(
    scheme: Scheme, subject: SubjectInput, *, absent_counts_as: str = "zero"
) -> SubjectResult:
    marks = full = ZERO
    reasons: list[str] = []
    for c in subject.components:
        if c.status not in STATUSES:
            raise ValueError(f"unknown mark status {c.status!r}")
        if c.status == "exempt":
            continue
        full += c.full_marks * c.weight
        if c.status == "present":
            if c.marks is None or not ZERO <= c.marks <= c.full_marks:
                raise ValueError(f"marks out of range in {subject.subject}/{c.code}")
            marks += c.marks * c.weight
            if scheme.component_pass_marks and c.pass_marks is not None and c.marks < c.pass_marks:
                reasons.append(f"component_failed:{c.code}")
        elif c.status == "malpractice":
            reasons.append(f"malpractice:{c.code}")
        else:  # absent
            if absent_counts_as == "fail":
                reasons.append(f"absent:{c.code}")
            elif scheme.component_pass_marks and c.pass_marks is not None and c.pass_marks > 0:
                reasons.append(f"component_failed:{c.code}")
    if full == 0:  # every component exempt: the subject is left out by the caller
        percentage = ZERO
    else:
        percentage = _round(marks / full * HUNDRED, scheme.percentage_places, scheme.rounding)
    if scheme.subject_percent is not None and percentage < scheme.subject_percent:
        reasons.append("below_subject_percent")
    band = _band(scheme, percentage)
    if band is not None and band["fail"]:
        reasons.append("failing_band")
    passed = not reasons
    if not passed and (band is None or not band["fail"]):
        band = _fail_band(scheme) or band
    return SubjectResult(
        subject=subject.subject,
        marks=marks,
        full_marks=full,
        percentage=percentage,
        letter=band["letter"] if band else "",
        point=band["point"] if band else None,
        passed=passed,
        optional=subject.optional,
        reasons=tuple(dict.fromkeys(reasons)),
    )


def _gpa(
    scheme: Scheme, subjects: Sequence[SubjectResult], credits: Mapping[str, Decimal]
) -> Decimal:
    counted = [s for s in subjects if not s.optional]
    if not counted:
        return ZERO
    weighted = all(credits.get(s.subject) for s in counted)
    if weighted:
        points = sum(((s.point or ZERO) * credits[s.subject] for s in counted), ZERO)
        divisor = sum((credits[s.subject] for s in counted), ZERO)
    else:
        points = sum(((s.point or ZERO) for s in counted), ZERO)
        divisor = Decimal(len(counted))
    if scheme.optional_threshold is not None:
        for s in subjects:
            if s.optional and s.point is not None and s.point > scheme.optional_threshold:
                bonus = s.point - scheme.optional_threshold
                points += (
                    bonus * credits[s.subject] if weighted and credits.get(s.subject) else bonus
                )
    gpa = points / divisor
    if scheme.scale_max is not None:
        gpa = min(gpa, scheme.scale_max)
    return _round(gpa, scheme.gpa_places, scheme.rounding)


def student_result(
    scheme: Scheme, student: StudentInput, *, absent_counts_as: str = "zero"
) -> StudentResult:
    results = []
    credits: dict[str, Decimal] = {}
    for subject in sorted(student.subjects, key=lambda s: s.subject):
        result = subject_result(scheme, subject, absent_counts_as=absent_counts_as)
        if result.full_marks == 0:
            continue  # wholly exempt
        results.append(result)
        if subject.credits:
            credits[subject.subject] = subject.credits
    total = sum((r.marks for r in results), ZERO)
    full_total = sum((r.full_marks for r in results), ZERO)
    percentage = (
        _round(total / full_total * HUNDRED, scheme.percentage_places, scheme.rounding)
        if full_total
        else ZERO
    )
    reasons: list[str] = []
    failed = [r for r in results if not r.passed and not r.optional]
    if failed and scheme.any_subject_fail_fails:
        reasons.append("subject_failed")
    if scheme.min_percentage is not None and percentage < scheme.min_percentage:
        reasons.append("below_min_percentage")

    gpa: Decimal | None = None
    grade = ""
    if scheme.kind == "gpa":
        gpa = _gpa(scheme, results, credits)
        if scheme.min_gpa is not None and gpa < scheme.min_gpa:
            reasons.append("below_min_gpa")
        if reasons and scheme.gpa_zero_on_fail:
            gpa = _round(ZERO, scheme.gpa_places, scheme.rounding)
        grade = _grade_for_gpa(scheme, gpa, failed=bool(reasons))
    elif scheme.kind == "percentage":
        band = _band(scheme, percentage) if scheme.bands else None
        if reasons and scheme.bands:
            band = _fail_band(scheme) or band
        grade = band["letter"] if band else ""
    elif scheme.kind == "division":
        grade = scheme.fail_label
        if not reasons:
            for division in scheme.divisions:
                if percentage >= division["min"]:
                    grade = _label(division["label"]) or division["code"]
                    break
            else:
                reasons.append("below_divisions")
    else:  # pass_fail
        assert scheme.pass_percent is not None  # noqa: S101 - parse_scheme guarantees it
        if percentage < scheme.pass_percent:
            reasons.append("below_pass_percent")
        grade = "Fail" if reasons else "Pass"
    return StudentResult(
        student=student.student,
        total=total,
        full_total=full_total,
        percentage=percentage,
        gpa=gpa,
        grade=grade,
        passed=not reasons,
        subjects=tuple(results),
        reasons=tuple(reasons),
    )


def _grade_for_gpa(scheme: Scheme, gpa: Decimal, *, failed: bool) -> str:
    if failed:
        band = _fail_band(scheme)
        return band["letter"] if band else ""
    for band in scheme.bands:  # descending percentage = descending points
        if band["point"] is not None and gpa >= band["point"]:
            return str(band["letter"])
    return ""


# ------------------------------------------------------------------ composite exams
def combine(parts: Sequence[tuple[Decimal, Mapping[str, Decimal]]]) -> dict[str, Decimal]:
    """Weighted subject percentages of a composite exam: ``parts`` pairs each source exam's
    weight (summing to 100) with its subject percentages. A subject missing from a source counts
    as 0 there."""
    weights = sum((w for w, _ in parts), ZERO)
    if weights != HUNDRED:
        raise ValueError("composite weights must sum to 100")
    subjects = sorted({s for _, percentages in parts for s in percentages})
    return {
        s: sum((w * percentages.get(s, ZERO) for w, percentages in parts), ZERO) / HUNDRED
        for s in subjects
    }


# ------------------------------------------------------------------ merit positions
def positions(
    results: Iterable[StudentResult],
    groups: Mapping[str, Mapping[str, str]],
    *,
    ranking: str = "standard",
    position_for_failed: bool = False,
) -> dict[str, dict[str, int | None]]:
    """Merit positions per scope. ``groups`` maps each scope (``section``, ``class``, ...) to
    ``{student: group key}``. Order: passed first, then GPA, total marks and percentage, all
    descending; equal keys share a position. ``standard`` ranking skips after a tie (1, 2, 2,
    4), ``dense`` does not (1, 2, 2, 3). Students who failed get ``None`` unless
    ``position_for_failed``; they never take positions ahead of a student who passed."""
    if ranking not in ("standard", "dense"):
        raise ValueError("ranking: standard or dense")
    listed = list(results)
    out: dict[str, dict[str, int | None]] = {r.student: {} for r in listed}

    def key(r: StudentResult) -> tuple[int, Decimal, Decimal, Decimal]:
        return (1 if r.passed else 0, r.gpa if r.gpa is not None else ZERO, r.total, r.percentage)

    for scope, membership in sorted(groups.items()):
        by_group: dict[str, list[StudentResult]] = {}
        for r in listed:
            group = membership.get(r.student)
            if group is not None:
                by_group.setdefault(group, []).append(r)
        for members in by_group.values():
            ranked = sorted(
                (r for r in members if r.passed or position_for_failed),
                key=lambda r: (key(r), r.student),
                reverse=True,
            )
            previous = None
            position = 0
            for index, r in enumerate(ranked, start=1):
                if key(r) != previous:
                    position = index if ranking == "standard" else position + 1
                    previous = key(r)
                out[r.student][scope] = position
            for r in members:
                out[r.student].setdefault(scope, None)
    return out


# ------------------------------------------------------------------ reproducibility
def _plain(value: Any) -> Any:
    if isinstance(value, Decimal):  # 72.5 and 72.50 are the same input
        return format(value.normalize(), "f")
    if isinstance(value, Mapping):
        return {str(k): _plain(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if hasattr(value, "__dataclass_fields__"):
        return _plain(asdict(value))
    return value


def input_hash(
    definition: Mapping[str, Any],
    students: Iterable[StudentInput],
    settings: Mapping[str, Any],
) -> str:
    """SHA-256 of the canonical inputs. Students and subjects are sorted first, so the order in
    which rows were read never changes the hash."""
    canonical = {
        "definition": _plain(definition),
        "settings": _plain(settings),
        "students": [
            _plain(
                StudentInput(
                    s.student,
                    tuple(
                        SubjectInput(
                            sub.subject,
                            tuple(sorted(sub.components, key=lambda c: c.code)),
                            sub.credits,
                            sub.optional,
                        )
                        for sub in sorted(s.subjects, key=lambda x: x.subject)
                    ),
                )
            )
            for s in sorted(students, key=lambda x: x.student)
        ],
    }
    data = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(data.encode()).hexdigest()
