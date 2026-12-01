"""examinations manifest (Phase 9; ADR-083 to ADR-088).

Grading schemes as versioned data, exams with components and papers, marks entry by offering
teachers (ADR-073 relationship scope) with moderation and locking, reproducible result runs,
merit positions, publication and documents. Ranking, positions, absent handling, notices and
document retention are Studio settings resolved Core -> preset -> tenant -> institution ->
campus (ADR-057).
"""

MODULE = {
    "code": "examinations",
    "name": "Examinations",
    "category": "standard",
    "version": "1.0.0",
    "dependencies": ["academics", "students"],
    "sellable": True,
}

PERMISSIONS = [
    {
        "code": "examinations.scheme.manage",
        "description": "Create grading schemes and new scheme versions",
        "requires_mfa": True,
    },
    {
        "code": "examinations.exam.manage",
        "description": "Create exams, components, papers and schedules; open and close marks",
    },
    {"code": "examinations.exam.view", "description": "View exams and papers in scope"},
    {
        "code": "examinations.marks.enter",
        "description": "Enter marks for the papers of offerings one teaches",
    },
    {"code": "examinations.marks.view", "description": "View marks sheets in scope"},
    {
        "code": "examinations.marks.moderate",
        "description": "Edit any marks sheet in scope with a reason, lock and unlock",
        "requires_mfa": True,
    },
    {
        "code": "examinations.result.process",
        "description": "Process results and compare runs",
    },
    {"code": "examinations.result.view", "description": "View results and positions in scope"},
    {
        "code": "examinations.result.publish",
        "description": "Publish and unpublish results",
        "requires_mfa": True,
    },
    {
        "code": "examinations.result.view_own",
        "description": "View one's own or one's children's published results",
    },
    {
        "code": "examinations.document.generate",
        "description": "Generate admit cards, report cards, transcripts, tabulation sheets and "
        "seat plans",
    },
]

_SCOPES = ["tenant", "institution", "campus"]

# Declared configuration keys (ADR-057, plan §11).
SETTINGS = {
    "examinations.merit_ranking": {
        "description": "Ranking style: standard (1, 2, 2, 4) or dense (1, 2, 2, 3)",
        "schema": {"type": "string", "enum": ["standard", "dense"]},
        "default": "standard",
        "scopes": _SCOPES,
    },
    "examinations.merit_scopes": {
        "description": "Where merit positions are computed",
        "schema": {
            "type": "array",
            "items": {"type": "string", "enum": ["section", "class", "institution"]},
            "uniqueItems": True,
            "maxItems": 3,
        },
        "default": ["section", "class"],
        "scopes": _SCOPES,
    },
    "examinations.position_for_failed": {
        "description": "Whether students who failed get a merit position",
        "schema": {"type": "boolean"},
        "default": False,
        "scopes": _SCOPES,
    },
    "examinations.show_position_on_card": {
        "description": "Print merit positions on report cards",
        "schema": {"type": "boolean"},
        "default": True,
        "scopes": _SCOPES,
    },
    "examinations.absent_counts_as": {
        "description": "An absent component counts as zero marks or fails the subject",
        "schema": {"type": "string", "enum": ["zero", "fail"]},
        "default": "zero",
        "scopes": _SCOPES,
    },
    "examinations.notify_email": {
        "description": "Also email the result publication notice",
        "schema": {"type": "boolean"},
        "default": False,
        "scopes": _SCOPES,
    },
    "examinations.document_retention_days": {
        "description": "Days after which generated PDFs expire (re-rendered on demand)",
        "schema": {"type": "integer", "minimum": 1, "maximum": 365},
        "default": 30,
        "scopes": ["tenant", "institution"],
    },
}

# Phase 9 M2 (ADR-083, ADR-088 Q1-Q2): the starting grading schemes an institution gets as
# editable copies. Presets v4 set them per institution type (drafts to check with real
# institutions); the definitions are validated by ``examinations.calculator.parse_scheme``.
SETTINGS["examinations.starting_schemes"] = {
    "description": "Grading schemes created as editable copies when an institution adopts them",
    "schema": {
        "type": "array",
        "maxItems": 10,
        "items": {
            "type": "object",
            "required": ["code", "kind", "name", "definition"],
            "additionalProperties": False,
            "properties": {
                "code": {"type": "string", "pattern": "^[a-z][a-z0-9_]{1,31}$"},
                "kind": {"type": "string", "enum": ["gpa", "percentage", "division", "pass_fail"]},
                "name": {"type": "object", "additionalProperties": {"type": "string"}},
                "definition": {"type": "object"},
            },
        },
    },
    "default": [],
    "scopes": ["tenant", "institution"],
}

# Phase 9 M4 (ADR-084, ADR-088 Q4): marks sheets may run through a tenant workflow instead of
# the built-in submit -> review -> lock. Its start permission should be
# ``examinations.marks.enter`` so the subject teacher can start it on submit.
SETTINGS["examinations.marks_workflow"] = {
    "description": "Key of the published workflow that submitted marks sheets run through",
    "schema": {"type": "string", "pattern": "^([a-z][a-z0-9_]{1,63})?$"},
    "default": "",
    "scopes": ["tenant", "institution"],
}
WORKFLOW_SUBJECTS = {"examinations.marks_sheet": {"label": "Marks sheet"}}

# Phase 9 M5 (ADR-087): a tenant rule deciding eligibility (admit cards, results). Variables:
# ``attendance.*`` (from the year's start to the exam) and ``result.*`` of the run.
RULE_NAMESPACES = {
    "examinations.eligibility": {
        "description": "A student is eligible when the rule is true",
        "variables": ["attendance.*", "result.*", "student.*"],
        "result": "boolean",
    },
}
