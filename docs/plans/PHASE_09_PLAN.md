# Phase 9 Plan — Examination and Results

- **Status:** **Approved** (owner, 2026-12-01: "approval all ur recommended and continue develop same") with the recommended answers to Q1–Q9 (ADR-088). ADR-083 to ADR-088 Accepted.
- **Depends on:**
  - Phase 8 (**Approved** by the owner, 2026-11-29; ADR-082).
  - Accepted ADRs:
    - tenancy and isolation: ADR-009, ADR-043, ADR-046;
    - modules and entitlements: ADR-050 to ADR-054;
    - Customization (settings, rules, workflows, templates, presets): ADR-055 to ADR-062;
    - academics, files: ADR-063, ADR-064;
    - students, staff, timetable, relationship scopes: ADR-068 to ADR-074;
    - attendance: ADR-076 to ADR-081 (the attendance percentage is a result input).
- **Roadmap scope (`DEVELOPMENT_ROADMAP.md` Phase 9):**
  - grading schemes (marks, letters, GPA/CGPA, divisions, configurable pass rules);
  - exams and components;
  - marks entry (locking, moderation, optimistic concurrency);
  - result processing (reproducible);
  - publish and unpublish (audited);
  - report cards, transcripts and admit cards via templates, with PDF rendering verified for Bengali and Arabic script;
  - merit positions;
  - guardian and student result views.
- **Roadmap exit criteria:**
  - grading calculators unit-tested for each preset;
  - PDF output verified for all scripts.
- **Requirements:**
  - EXM-01 (grading schemes), EXM-02 (exam setup, components, weightage), EXM-03 (marks entry with locking and moderation), EXM-04 (processing, publication, report cards, transcripts, merit): *must*, Phase 9;
  - EXM-05 (admit cards, seat plans): *should*, Phase 9 (see Q7 for seat plans).
- **Model sketch already in the docs:** `DATABASE_DESIGN.md` §2 (`examinations_gradingscheme`, `examinations_exam`, `examinations_markentry`, `examinations_result`). This plan refines it.
- **Promise carried from Phase 7 (ADR-074 Q5):** server-side PDF arrives in Phase 9, for ID cards, transfer certificates and the attendance monthly register as well.

## 1. Goals

1. **One examination engine for every institution type, configured rather than coded.**
   - A school or Alia madrasa may use a 5-point GPA with letter grades.
   - A university uses a credit-weighted 4-point GPA and a CGPA.
   - A Qawmi madrasa may use divisions.
   - A coaching centre may use marks and percentages with merit positions.
   - A training institute may use pass/fail.
   - Each of these is a **grading scheme as data**, chosen per exam. There are no `if institution_type` branches.
2. **Trustworthy marks.**
   - Marks are entered only by the teachers of the offering (relationship scope, ADR-073) or by the exam controller.
   - Two people entering the same sheet cannot silently overwrite each other.
   - Every change after submission has a reason and is audited.
   - Locked sheets change only through an audited unlock with step-up.
3. **Reproducible results.**
   - A result is a pure function of the marks, the frozen grading scheme version and the declared rules.
   - Processing the same inputs again gives the same output, byte for byte. Each run records an input hash.
   - Published results are a snapshot: they are never edited in place.
4. **Correct documents in every script.** Report cards, transcripts, admit cards and tabulation sheets render as PDF with correctly shaped Bengali and Arabic text, verified automatically and by a person (§9).
5. **Results reach families safely.** Results are visible only after publication, and only to the student and their guardians. The publication notifies them in-app, and unpublishing is audited.
6. **The same guarantees as every phase:**
   - RLS on every tenant table;
   - permissions in views and services;
   - module entitlement on every route;
   - isolation tests;
   - en and bn, mobile-first;
   - tenant hosts stay disabled.

## 2. Data model (proposed ADR-083)

All tables are tenant-owned, with standard RLS (ENABLE + FORCE) and composite tenant/institution keys, as in Phases 6–8.

- **`examinations_gradingscheme`** — a named scheme per institution, with immutable versions:
  - code, name (i18n), kind `gpa | percentage | division | pass_fail`;
  - `current_version`.
- **`examinations_gradingschemeversion`** — the frozen definition:
  - bands (ordered, non-overlapping percentage ranges → letter, grade point, label i18n, `is_fail`);
  - pass rules (§4);
  - GPA rounding and scale maximum;
  - optional-subject rule;
  - division cut-offs.
  - Validated on save.
  - **A version used by any processed result can never change.** Editing creates a new version (ADR-058 pattern).
- **`examinations_exam`** — an assessment event:
  - institution, academic year, term (optional), name (i18n), kind (`term | final | class_test | model_test | composite`);
  - grading scheme version (pinned when the exam leaves draft);
  - start and end dates;
  - status `draft → scheduled → marks_open → marks_closed → processed → published`;
  - the units (leaf or parent) it covers.
- **`examinations_examcomponent`** — the parts of a paper, defined per exam with optional per-subject overrides:
  - code (`written`, `mcq`, `practical`, `viva`, …), name (i18n);
  - full marks, pass marks (optional; a separate component pass rule), weight;
  - order.
- **`examinations_paper`** — one exam × offering:
  - date, start time, duration and room (optional, for admit cards and seat plans);
  - full marks per component, which may override the exam default;
  - marks sheet status `open | submitted | moderated | locked`;
  - `version` (optimistic concurrency, as in ADR-077);
  - entered by, submitted at, locked at.
- **`examinations_mark`** — one row per paper × student × component:
  - marks `NUMERIC(6,2)` (never float), status `present | absent | exempt | malpractice`;
  - remark (short, optional);
  - unique (paper, student, component).
  - A database check keeps marks between 0 and the component's full marks. The full marks are copied onto the row, so the check needs no join.
- **`examinations_compositepart`** — for `composite` exams (for example a final result = 30% midterm + 70% final): the source exam and its weight. Weights must sum to 100.
- **`examinations_resultrun`** — one processing run:
  - exam, run number, status `running | done | failed`, started by;
  - the scheme version, a settings snapshot, and the SHA-256 of the canonical input set;
  - published at, unpublished at (with reason).
- **`examinations_result`** — one per run × student:
  - totals, percentage, GPA (`NUMERIC(4,2)`), letter or division, pass/fail;
  - positions (§6);
  - a JSONB `subjects` array: per subject, marks per component, total, letter, grade point and pass/fail.
  - Derived and never edited.
- **`examinations_cumulative`** — CGPA per student per year and overall, for credit-based institutions. It is derived from published term results, recomputed when a result is published or unpublished, and never edited.
- **Roster:** the students of a paper are the active enrollments of the offering's unit on the exam's start date (Phase 7). Students enrolled later appear only if the controller adds them (audited).

## 3. Grading schemes and presets (EXM-01)

- **Presets carry starting schemes as data** (a new **v4 preset version**; presets stay immutable and opt-in, ADR-058).
  - Adopting v4 creates the institution's schemes as **editable copies**.
  - Institutions on v1–v3 can create schemes from the same catalogue in Studio.
  - **These scheme contents are drafts to verify with real institutions and boards (ADR-060 Q4).** They are not authoritative rules and are not presented as such.

| Preset | Starting scheme (draft) |
|---|---|
| school, madrasa (Alia-style) | 5-point GPA with letter bands (A+ … F) as commonly used for Bangladesh secondary and higher-secondary results; any failed subject fails the whole result; an optional-subject bonus rule (points above a threshold are added) |
| college | the same 5-point scheme |
| university | a credit-weighted 4-point scale with letter bands, CGPA over terms |
| madrasa (Qawmi-style) | a division scheme; the division names and cut-offs are placeholders to confirm with madrasa users (Q2) |
| coaching | percentage with merit positions; no letter grades |
| training | pass/fail at a configurable percentage |

- **Nothing is country-specific in code:** band tables, scales, rounding and pass rules are data, and any tenant can define a different scheme.

## 4. Pass rules and rule namespace

- **Declarative pass rules in the scheme version:**
  - pass marks per component (for example written and MCQ passed separately);
  - pass percentage per subject;
  - "any failed subject fails the result";
  - a minimum overall percentage or GPA;
  - the optional-subject rule.
- **A new rule namespace `examinations.eligibility`** (ADR-055 evaluator, true/false) for extra conditions a tenant writes. Example: "attendance.percent ≥ 75" to sit an exam (admit card) or to be marked eligible in the result.
  - Variables: `attendance.percent` (from Phase 8), student fields, `result.gpa`, `result.failed_subjects` and `result.percentage` (for the result stage).
  - A rule that fails to evaluate blocks nothing silently. It is reported to the controller as an error on that student.
- **The `academics.promotion` namespace** (Phase 6) gains `exam.gpa`, `exam.percentage` and `exam.failed_subjects` from the year's final published result. This completes the promotion inputs promised in Phase 7 §2.

## 5. Marks entry and moderation (proposed ADR-084, EXM-03)

- **Who may enter:**
  - `examinations.marks.enter`: only papers of offerings the member teaches (`OfferingTeacher`, ADR-073), while the exam is `marks_open`.
  - `examinations.marks.moderate` (MFA): any paper in the member's institution or campus scope (exam controller, coordinator).
- **Flow:**
  1. Open the paper's marks sheet: roster × components, current values, full marks.
  2. Save in one request: all `{student, component, marks, status}` with the sheet's `version`. A stale version returns **409**, the same pattern and UI as attendance.
  3. Submit: the teacher declares the sheet complete. Every student needs a mark or a status in every component.
  4. Moderation:
     - Built-in: the controller reviews, may adjust marks with a **mandatory reason**, and locks the sheet.
     - If the tenant has published a workflow for the subject `examinations.marks_sheet`, that workflow is used instead (Phase 5 engine: multi-step, guards, SLA).
  5. Locked sheets feed processing. Unlocking needs `examinations.marks.moderate`, a reason, MFA and a fresh step-up, and it marks the exam's last run as stale.
- **Audit:** one event per save (`examinations.marks.saved`) with ids and old → new values (as strings, at most 50, plus a count; the Phase 8 audit format), plus submit, moderate, lock and unlock events. No student names in audit.
- **Import:** a CSV upload per paper (the same columns as the export), validated row by row, through the formula-safe spreadsheet helpers in `apps.core.spreadsheets`.
- **Not in Phase 9:** double-blind entry by two examiners (Q5).

## 6. Result processing (proposed ADR-085, EXM-04)

- **The calculator is a pure module** (`examinations/calculator.py`): inputs → outputs, with no database or clock access. This is what the exit criterion "grading calculators unit-tested for each preset" tests.
  - Per subject: weighted component totals → percentage → band → letter and grade point; component and subject pass rules.
  - Per student: total, percentage, GPA (credit-weighted when the offering has credits), the optional-subject rule, the overall letter or division, pass or fail.
  - **Decimal arithmetic only**, with explicit rounding per scheme (`ROUND_HALF_UP` by default, configurable). Ties never depend on float noise.
  - Composite exams combine the source exams' subject percentages by weight before banding.
- **Merit positions:**
  - computed per section (leaf unit), per class (parent unit) and per institution, as configured;
  - ordering: passed before failed, then GPA, then total marks, then a configurable tie-break;
  - ranking style `standard` (1, 2, 2, 4) or `dense` (1, 2, 2, 3), as a setting;
  - students who failed can be shown without a position (setting).
- **The run:**
  - It runs as a tenant task (no platform scope).
  - It needs every paper locked, or it is a **draft run** that is clearly marked and never publishable.
  - It writes `resultrun` and `result` rows in one transaction, with the input hash.
  - Re-running creates run *n*+1. Earlier runs are kept for comparison, and the UI shows what changed between two runs.
- **Reproducibility test:** the same fixture processed twice gives identical rows and the same hash. A property test checks that the order of input rows never changes the output.

## 7. Publication and family views

- **Publish** (`examinations.result.publish`, MFA and step-up):
  - publishes one finished run;
  - sets the exam to `published`;
  - sends in-app notifications to students and to guardians with `receives_notices` and a portal login, after commit, once per student per exam;
  - email follows `examinations.notify_email` (off by default); SMS waits for Phase 14.
- **Unpublish:** same permission, a mandatory reason, audited. The rows are kept; the portal hides the result.
- **Changing a published result:** an unlock → re-process → publish of run *n*+1. The history of runs stays.
- **Portal (`parent_portal`):** published results per child (or one's own), subject breakdown, position if shown, the report card PDF, and the transcript for credit-based institutions.
  - The relation check is the Phase 7 child/own scope.
  - Unpublished and draft results are invisible (404).

## 8. Admit cards, seat plans and documents (EXM-05)

- **Admit cards:**
  - generated per exam for the students who pass the `examinations.eligibility` rule (when one is set);
  - list the student's papers with dates, times and rooms;
  - template kind `examinations.admit_card`.
- **Seat plans (Q7):**
  - assign students of a paper session to rooms (timetable `Room`, Phase 7) by capacity, in roll order, with an optional pattern to mix classes;
  - printable per room;
  - template kind `examinations.seat_plan`.
- **Document template kinds** (sandboxed Jinja2, ADR-056; plain-dict contexts with ids and display values only):
  - `examinations.report_card`;
  - `examinations.transcript`;
  - `examinations.admit_card`;
  - `examinations.tabulation_sheet` (a whole unit's results);
  - `examinations.seat_plan`.
- Each kind has a default template in en and bn, shipped with the module.
- **CSV exports** (formula-safe): tabulation sheet, marks sheets, merit list.

## 9. PDF rendering (proposed ADR-086)

- **Engine (recommendation): WeasyPrint** (HTML/CSS → PDF) in the API and worker images.
  - It uses Pango and HarfBuzz for text shaping, which handle Bengali conjuncts and Arabic joining and RTL.
  - It renders the same sandboxed HTML the templates already produce.
  - No browser runs in production.
  - **New dependency:** a Python package plus system libraries (Pango, HarfBuzz, fontconfig) in both images. The image size, Trivy results and licences are reported in the M7 PR before merging.
  - Alternatives considered:
    - headless Chromium: larger image and attack surface;
    - a separate rendering service such as Gotenberg: one more container to run and secure;
    - ReportLab: no HTML templates, and weaker complex-script shaping.
- **Fonts:** Noto Sans, Noto Sans Bengali and Noto Naskh Arabic, under the SIL Open Font License (free, no purchase). They are bundled in the images and pinned by checksum. Templates can only use these bundled fonts, never remote ones.
- **Safety:**
  - rendering happens inside a tenant task, with no network access for the renderer (a URL fetcher that refuses every URL, so templates cannot load external resources);
  - page and time limits;
  - the output is stored under tenant-prefixed keys in `files` (ADR-064) and served by short-lived presigned URLs;
  - generated files expire after a retention period (`examinations.document_retention_days`, default 30) and are re-rendered on demand.
- **Script verification (the exit criterion):**
  1. **Automated:**
     - render fixtures in English, Bengali (including conjuncts such as ক্ষ, ঙ্গ, ন্ত্র and vowel signs) and Arabic (joined letters, RTL lines);
     - check that the expected fonts are embedded;
     - check that extracted text round-trips;
     - rasterise the pages and compare them with approved reference images within a small tolerance.
  2. **Human:** the owner (or a person they choose) reviews the sample PDFs attached to the M7 PR. The automated checks catch regressions; a person confirms the shaping is correct.
- **Retrofit:** the Phase 7 ID cards and transfer certificates and the Phase 8 monthly register gain a "Download PDF" through the same service (the ADR-074 Q5 promise).

## 10. Permissions (new codes, proposal)

The names follow the codes already reserved in the role templates (`examinations.marks.enter`, `examinations.exam.manage`, `examinations.result.publish`, `examinations.result.view_own`).

| Code | Purpose | MFA |
|---|---|---|
| `examinations.scheme.manage` | create and version grading schemes | yes |
| `examinations.exam.manage` | create exams, components, papers, schedules; open and close marks | |
| `examinations.exam.view` | view exams and papers in scope | |
| `examinations.marks.enter` | enter marks for papers of offerings one teaches | |
| `examinations.marks.view` | view marks sheets in scope | |
| `examinations.marks.moderate` | edit any sheet in scope with a reason, lock and unlock | yes |
| `examinations.result.process` | run processing, compare runs | |
| `examinations.result.view` | view results and positions in scope (staff) | |
| `examinations.result.publish` | publish and unpublish | yes |
| `examinations.result.view_own` | the student's and guardian's published results (portal) | |
| `examinations.document.generate` | admit cards, report cards, transcripts, tabulation sheets, seat plans (PDF and CSV) | |

- **Step-up** is required for unlocking a sheet, publishing and unpublishing.
- The catalogue grows from **116 to 127 codes**. `examinations.result.view_own` is already named in the student template; guardians read their children's results through it and the child relation.

**Role templates:**

| Role | New permissions |
|---|---|
| owner, institution admin | all |
| campus admin | all in campus scope except `scheme.manage` |
| exam controller | scheme manage, exam manage/view, marks view/moderate, result process/view/publish, document generate |
| academic coordinator | exam view, marks view, result view, document generate |
| teacher | marks enter (already listed), exam view |
| class teacher | exam view, result view (own units through the scope), document generate (own units) |
| guardian, student | result view_own |

## 11. Studio settings (namespace `examinations`)

| Setting | Default | Meaning |
|---|---|---|
| `examinations.merit_ranking` | `standard` | `standard` (1, 2, 2, 4) or `dense` (1, 2, 2, 3) |
| `examinations.merit_scopes` | `[section, class]` | where positions are computed |
| `examinations.position_for_failed` | `false` | whether failed students get a position |
| `examinations.show_position_on_card` | `true` | print positions on report cards |
| `examinations.absent_counts_as` | `zero` | `zero` or `fail` for an absent component |
| `examinations.notify_email` | `false` | also email the publication notice |
| `examinations.document_retention_days` | `30` | generated PDFs expire and are re-rendered on demand |

## 12. Platform operations (catalogue additions)

| # | Operation | Actor | Mechanism |
|---|---|---|---|
| P30 | Generated-document cleanup: delete expired PDFs of every tenant (`files` records and objects) | system | I (per-tenant iteration) |

Processing, rendering and publication notices run as tenant tasks (no platform scope).

## 13. API and frontend

- **API** (tenant host, module-gated `examinations`):
  - `/api/v1/examinations/schemes/` (list, versions, create version, preview a calculation);
  - `/api/v1/examinations/exams/` (CRUD, components, papers, status transitions, composite parts);
  - `/api/v1/examinations/papers/{id}/marks/` (sheet, save, submit, moderate, lock, unlock, CSV import and export);
  - `/api/v1/examinations/exams/{id}/runs/` (process, list, compare, publish, unpublish);
  - `/api/v1/examinations/results/…` (tabulation, merit list, per student);
  - `/api/v1/examinations/documents/…` (request a PDF, poll its status, presigned download);
  - `/api/v1/portal/children/{id}/results/` (portal).
  - OpenAPI and the generated client.
- **Frontend (en and bn, mobile-first):**
  - grading scheme editor with a live "try a mark" preview;
  - exam setup (components, papers, schedule);
  - **marks entry sheet:** keyboard-friendly on a laptop, one student per card on a phone, with full-marks validation as you type, a sticky Save/Submit bar and the 409 dialog;
  - moderation queue (submitted sheets, adjust with a reason, lock);
  - processing (run, draft badge, compare runs), publish and unpublish dialogs with step-up;
  - tabulation and merit views with CSV download;
  - admit cards, report cards, transcripts and seat plans (generate and download PDF);
  - portal results view with the report card download.

## 14. Milestones

| # | Scope |
|---|---|
| M1 | Data model: schemes and versions, exams, components, papers, marks, composite parts, runs, results, cumulative; RLS and composite keys; settings; permission codes and role templates; isolation tests |
| M2 | Grading calculator (pure) and v4 preset schemes; unit tests per preset, property tests, the reproducibility hash |
| M3 | Exam setup services and API: exams, components, papers, schedule, status transitions, composite exams |
| M4 | Marks entry: sheets, save with optimistic concurrency, submit, built-in moderation and the workflow subject, lock and unlock with step-up, CSV import and export, audit; scope tests |
| M5 | Processing runs, merit positions, run comparison, CGPA; the `examinations.eligibility` namespace; promotion variables |
| M6 | Publication and unpublication, notifications, portal endpoints |
| M7 | PDF service (WeasyPrint, bundled fonts, no-network fetcher, limits, storage, P30); script verification (automated plus sample PDFs for the owner); report card, transcript, admit card, tabulation and seat plan templates; ID card, TC and monthly register PDF retrofit |
| M8 | Seat plans (if approved, Q7) |
| M9 | Frontend for M1–M8 (en and bn) |
| M10 | E2E (a teacher enters marks on a phone, the controller moderates and locks, results are processed and published, a guardian sees the result and downloads the report card PDF), docs, security self-review |

## 15. Proposed ADRs

- **ADR-083:** the examinations data model; grading schemes as immutable versioned data pinned by exams; marks with a database range check; composite exams by weight; results and CGPA as derived, never-edited rows.
- **ADR-084:** marks entry by relationship scope (offering teachers) or `examinations.marks.moderate`; a sheet version for optimistic concurrency; submit → moderate → lock (built-in, or a published workflow); unlock with a reason and step-up; audit without names.
- **ADR-085:** result processing as a pure Decimal calculator; numbered runs with an input hash; only fully locked runs are publishable; merit positions with configurable ranking style and scopes; publication audited with step-up; unpublication keeps the rows.
- **ADR-086:** PDF rendering with WeasyPrint and bundled Noto fonts (OFL), no network access for the renderer, tenant-prefixed storage with expiry (P30), automated plus human script verification.
- **ADR-087:** the `examinations.eligibility` rule namespace (attendance percentage and result variables) and the promotion variables from published results.
- **ADR-088:** the owner's answers to the §16 questions (Accepted 2026-12-01: all recommendations).

## 16. Questions for the owner

1. **Starting schemes:** ship the §3 schemes as **draft** preset data (a 5-point GPA for school, college and Alia-style madrasa; a 4-point credit-weighted scale with CGPA for university; percentage for coaching; pass/fail for training), always editable per institution and to be checked with real institutions? **Recommendation:** yes. It gives a same-day start without claiming official accuracy.
2. **Qawmi-style division scheme:** ship placeholder division names and cut-offs, marked as to-be-confirmed, or ship no madrasa division scheme until a madrasa user supplies the rules? **Recommendation:** ship it clearly marked as a placeholder, so the division mechanism is tested end to end; replace the values when real rules arrive.
3. **PDF engine:** WeasyPrint with bundled Noto fonts (a new dependency with system libraries in the images), as in §9? **Recommendation:** yes. It renders the existing HTML templates, shapes Bengali and Arabic through HarfBuzz and needs no browser in production. The sample PDFs come to you for review before merging.
4. **Moderation:** a built-in submit → controller review → lock, with tenants free to publish a multi-step workflow instead? **Recommendation:** yes.
5. **Double-blind entry** (two examiners enter independently and differences are reconciled): not in Phase 9, added later if an institution needs it? **Recommendation:** yes. It doubles the entry work, and most schools enter once and then moderate.
6. **Merit defaults:** `standard` ranking (1, 2, 2, 4); positions per section and per class; failed students without a position; positions on the report card, all as settings? **Recommendation:** yes.
7. **Seat plans (EXM-05, *should*):** build simple room seat plans (capacity, roll order, optional class mixing) as M8, or move them to a later phase? **Recommendation:** build the simple version in M8. It reuses the Phase 7 rooms and helps exam days, but it can be dropped without affecting the rest.
8. **Notification of results:** in-app to students and guardians with portal logins on publication; email optional (off); SMS in Phase 14 after your provider decision? **Recommendation:** yes, the same as Phase 8.
9. **Phase 8 follow-ups:** fix the two Phase 8 residual risks you approved for later (leave attachments; a follow-up alert after a correction) in Phase 14 with guardian communication, not in Phase 9? **Recommendation:** yes (ADR-082).

## 17. Exit criteria

- **Grading calculators:**
  - unit-tested for each preset's starting scheme, with hand-computed expected results, including boundary marks, absent components, the optional-subject rule, composite weights and credit weighting;
  - property tests show that the input order never changes the output;
  - the same inputs give the same hash.
- **PDF:**
  - report card, transcript and admit card PDFs pass the automated checks for English, Bengali and Arabic (fonts embedded, text round-trip, image comparison);
  - the sample PDFs are reviewed and accepted by the owner.
- **Real-stack E2E:**
  - a teacher enters marks on a **mobile viewport** and submits;
  - the controller moderates and locks;
  - the results are processed and published;
  - a guardian sees the published result in the portal and downloads the report card PDF;
  - an unpublished result stays invisible.
- **Scope tests, allowed and denied:**
  - teachers enter only their offerings;
  - `moderate` covers its scope;
  - guardians see only their children's published results;
  - 404 for hidden exams, papers and results.
- **Concurrency:**
  - two saves with the same sheet version: one wins, one gets 409;
  - duplicate marks rows are impossible (database constraints);
  - marks outside 0–full marks are refused by the database.
- **Integrity:**
  - a scheme version used by a run cannot change;
  - only fully locked runs can be published;
  - unlocking marks the run stale;
  - publish and unpublish are audited with step-up.
- **Platform gates:**
  - every new tenant table has RLS and isolation tests;
  - the URL audit, catalogue completeness (127 codes, P1–P30), host-route review and migration check pass.
- **Quality and docs:**
  - tests, lint, type checks, OpenAPI drift, Trivy (with the new image libraries), E2E and CI all pass;
  - the docs, progress file, decision log and security self-review are updated.

## 18. Implementation notes (appended during implementation)

### 18.1 M1 — data model (2026-12-01, branch `feat/phase-09-m1`)

- **New `examinations` app.** Eleven tenant tables as in §2, each with standard RLS (ENABLE + FORCE) and composite tenant/institution keys (`examinations.0002`). Isolation migrations refuse reversal.
- **Integrity in the database:**
  - A mark's paper must belong to the mark's exam.
  - A mark's component is referenced together with its full marks, `(tenant, exam, component, full_marks)`. So the range check `0 ≤ marks ≤ full_marks` is always against the real component, and a component's full marks cannot change under existing marks.
  - An exam leaves `draft` only with a pinned scheme version.
  - A run can be published only when it is finished and not a draft, and an exam has at most one live publication.
  - A result's run must belong to its exam.
- **Triggers:**
  - `examinations_version_guard` refuses any update or delete of a frozen scheme version.
  - `examinations_result_guard` refuses any update of a result row.
- **Deviation from §2:** per-paper full-marks overrides are expressed by subject-level components (`ExamComponent.subject`), not by a field on the paper. A component with a subject replaces the exam-wide component of the same code for that subject, so one rule serves every paper of the subject.
- **Settings:** the seven settings of §11, read in one place (`examinations/config.py`).
- **Permissions and role templates:**
  - 11 codes (catalogue 116 → **127**); MFA on `scheme.manage`, `marks.moderate` and `result.publish`.
  - Role templates as in §10. The teacher keeps `marks.enter` and gains `exam.view`; guardians gain `result.view_own`.
- **Not in M1:** services and API (M3–M6), the calculator and v4 presets (M2).
- **Verification (local, not GitHub CI):**
  - backend **1166 passed, 9 skipped** (8 new model tests), coverage 93.54%;
  - ruff, ruff format, mypy (462 files), import-linter 9/9 and `makemigrations --check` are clean;
  - OpenAPI unchanged.

### 18.2 M2 — grading calculator and v4 preset schemes (2026-12-01, branch `feat/phase-09-m2`)

- **`examinations/calculator.py`** is a pure module: it takes only arguments, with no database, clock or settings access, and uses Decimal throughout.
  - **Validation:** `parse_scheme(kind, definition)` checks the definition and reports every problem at once. Bands must cover 0–100 without duplicates, grade points never rise as the percentage falls, and the kind-specific fields are checked.
  - **Subjects:** `subject_result` computes `sum(marks × weight) / sum(full × weight)`. Exempt components are left out. Absent components count as zero, or fail the subject (setting). Malpractice, component pass marks and the subject pass percentage also fail it.
  - **Students:** `student_result` gives:
    - GPA: credit-weighted when every counted subject has credits; the optional-subject bonus above a threshold; capped at the scale maximum; zero on failure when the scheme says so;
    - percentage with optional bands;
    - divisions;
    - pass/fail.
  - **Composite exams:** `combine` merges the weighted subject percentages; the weights must sum to 100.
  - **Merit:** `positions` ranks `standard` or `dense`, per scope group. Students who passed come first; failed students get no position unless the setting allows one.
  - **Hash:** `input_hash` is the SHA-256 of canonical inputs. Students, subjects and components are sorted first, and 72.5 and 72.50 hash the same.
- **Presets v4** are the new default per type: v3 plus the setting `examinations.starting_schemes` (declared with a JSON schema; maximum 10 schemes):

  | Preset | Starting schemes |
  |---|---|
  | school, college | GPA 5 |
  | madrasa | GPA 5, plus a division scheme labelled as a placeholder (ADR-088 Q2) |
  | university | credit GPA 4 |
  | coaching | percentage |
  | training | pass/fail |

  - Every name carries "draft" or "placeholder". Every definition parses, and a test checks it.
  - The catalogue now has **24 presets**; the v3 presets are no longer the default.
  - Creating the institution copies from these definitions is M3.
- **Tests:** 27 calculator tests with hand-computed expected results. They cover:
  - every preset scheme;
  - boundaries (32.99/33, 59.99/60, 74.99/75);
  - component pass marks; absent, exempt and malpractice;
  - the optional bonus and the cap;
  - the credit-weighted GPA;
  - divisions; pass/fail;
  - composite weights;
  - merit (standard, dense, failed students);
  - 20 deterministic shuffles proving that the input order changes neither the results nor the hash;
  - hash sensitivity;
  - 11 invalid definitions.
  - Line coverage of the calculator is 92%.
- **Verification (local, not GitHub CI):** backend **1193 passed, 9 skipped**, coverage 93.51%; ruff, format, mypy, import-linter and the migration check are clean.

### 18.3 M3 — schemes and exam setup, services and API (2026-12-01, branch `feat/phase-09-m3`)

- **Services** (`examinations/services.py`):
  - **Schemes:**
    - `adopt_starting_schemes` copies the institution's `examinations.starting_schemes` that it does not have yet; running it again creates nothing.
    - `create_scheme` and `add_version` validate every definition with `parse_scheme`. A new version becomes current; earlier versions and the exams pinned to them stay untouched.
  - **Exams:** `create_exam` and `update_exam` check that:
    - the year is open and belongs to the institution;
    - the term belongs to the year;
    - the dates fall inside the year or term;
    - the units belong to the institution;
    - the scheme belongs to the institution; the exam pins the scheme's current version, and only in draft.
  - **Components:** `set_components` replaces the exam-wide components and the subject overrides. It is refused once marks exist, and refused for composite exams.
  - **Papers:** `add_papers` adds every offering of the covered units (and the units below them), in the exam's year and term. It is idempotent. `schedule_paper` sets the date, time, duration and room.
  - **Composite parts:** `set_parts` takes other, non-composite exams of the same year, with weights summing to 100.
  - **Transitions:**
    - `draft → scheduled → marks_open ⇄ marks_closed`, and `scheduled → draft` only while no marks exist;
    - leaving draft needs components and papers (a composite exam needs its parts) and **freezes the scheme version**;
    - a composite exam goes only between draft and scheduled in M3; the rest of its path comes with processing (M5).
- **Authorization:**
  - Writes need `scheme.manage` or `exam.manage` granted **for the institution itself**. An exam spans the institution, so a campus-scoped grant (for example a campus admin) only reads.
  - **Who reads:** staff with an examinations staff code (institution or campus). Teachers hold `exam.view` (plan §10), so they read the institution's exams, papers and schemes. A member with only `marks.enter` sees the exams with papers of their offerings.
  - Hidden rows answer 404, and checks are uncached.
- **API** (12 routes, module `examinations`):
  - schemes: list, create, adopt, detail, add a version, preview (try marks against a definition; nothing is stored);
  - exams: list, create, detail, change, transition;
  - components and composite parts (replace);
  - papers: list and add; schedule a paper.
  - OpenAPI enum names are fixed (`SchemeKindEnum`, `ExamKindEnum`, `ExamStatusEnum`, `PaperStateEnum`), and the generated client is updated.
- **Audit:** ten new events, carrying ids, refs, counts and statuses only (`code` is a sensitive audit key, so codes are logged as `ref`).
- **Not in M3:** marks entry (M4), runs (M5), publication (M6), the frontend (M9).
- **Verification (local, not GitHub CI):** backend **1201 passed, 9 skipped**, coverage 93.59%; lint, types, import contracts, migration check and OpenAPI are clean.

### 18.4 M4 — marks entry and moderation (2026-12-01, branch `feat/phase-09-m4`)

- **`examinations/marks.py`:**
  - **Who:**
    - **Enter:** `marks.enter` plus teaching the paper's offering, while the exam is `marks_open` and the sheet is `open`.
    - **Moderate:** `marks.moderate` for the institution or the offering unit's campus.
    - **View:** `marks.view` for the same scope, or either of the above.
    - Hidden sheets answer 404.
  - **The sheet:** the offering unit's roster on the exam's start date × the components that apply to the paper's subject (a subject's component replaces the exam-wide one of the same code).
  - **Save:** one request with the sheet's `version`.
    - A stale version → `StaleSheet` (409, `stale_sheet`).
    - Students outside the roster, components that do not apply, marks outside 0–full marks and a present student without marks are refused.
    - The audit event records `"<student>:<code>:<old>><new>"` strings (at most 50) and a count.
  - **Submit:** needs a mark or a status for every student in every component (`open → submitted`). If `examinations.marks_workflow` names a published workflow (subject `examinations.marks_sheet`), it starts here at the unit's campus scope, and **lock waits until it has finished**.
  - **Moderation:** a moderator's save after submission needs a reason and makes the sheet `moderated`.
    - **Lock:** `submitted | moderated → locked`.
    - **Unlock** needs a reason, plus MFA and a fresh step-up at the API: `locked → moderated`. `locked_at` keeps the last lock time, so the runs (M5) can tell that the marks changed since a run.
  - **CSV:** export with `number, roll, name` and one column per component code, formula-safe. Import uses the same columns; status words are allowed and empty cells are skipped. Every problem is reported with its line number (at most 2 000 rows).
- **Model:** `Paper.workflow_instance_id` (migration `0003`, additive). A new setting `examinations.marks_workflow` and the workflow subject `examinations.marks_sheet`.
- **API** (8 routes): my papers (exams with marks open); the sheet; save, submit, lock, unlock; CSV download and import. Four new audit events.
- **Not in M4:** double-blind entry (ADR-088 Q5).
- **Verification (local, not GitHub CI):** backend **1208 passed, 9 skipped**, coverage 93.66%; lint, types, import contracts, migration check and OpenAPI are clean.

### 18.5 M5 — result processing, merit, CGPA, eligibility (2026-12-01, branch `feat/phase-09-m5`)

- **`examinations/processing.py`:**
  - **Runs:** `process` builds the calculator inputs from each paper's applicable components and the roster's marks. A missing mark in a draft run counts as absent. Credits come from the offering, or its subject.
    - A run is numbered per exam. It pins the scheme version, keeps a snapshot of the settings it used, and stores the SHA-256 input hash. It writes one result per student in the same transaction.
    - A run is a **draft** while any paper is unlocked.
    - A final run moves `marks_closed → processed`.
  - **Composite exams** combine their sources' latest final runs by weight. A source without a final run makes the run a draft, and a missing student counts as 0 there. A composite moves `scheduled → processed`.
  - **Stale runs:** `is_stale` is true when a paper was (re-)locked after the run, or is unlocked now. For a composite, it is true when a source has a newer final run. Publication (M6) will refuse stale runs.
  - **Comparing runs:** `compare` lists the students whose total, GPA, grade, pass or eligibility changed between two runs of the same exam.
  - **Merit positions** per section (the paper's unit), class (its parent) and institution, following the settings.
  - **Eligibility:** published `examinations.eligibility` rules (ADR-087).
    - A rule that is not true makes a student ineligible.
    - A rule error blocks nobody and adds `eligibility_rule_error` to the row.
    - Variables: `result.*`, plus `attendance.*` through the new `EXAMINATIONS_ELIGIBILITY_CONTEXT` hook (`attendance.stats.exam_context`, from the year's start to the exam). Examinations never imports attendance.
  - **CGPA:** `recompute_cumulative` computes CGPA per year and overall from published term and final results. The credits are stored on each result's subject row at processing time, so CGPA is reproducible from the runs. It is called on publication in M6.
  - **Promotion variables:** `promotion_context` (hook `STUDENTS_PROMOTION_CONTEXT`) gives `exam.gpa`, `exam.percentage`, `exam.failed_subjects` and `exam.passed` from the year's latest published final. The `academics.promotion` namespace now lists `exam.*`.
- **Appeals:** moderators may now correct marks while an exam is `processed` or `published` (unlock → correct → lock → run n+1 → publish, plan §7). Subject teachers still enter only while marks are open.
- **API** (3 routes): runs of an exam (list, process); a run with its results (best first); compare two runs. `result.view`, `process` or `publish` reads; `process` runs and compares. One new audit event, `examinations.run.processed`.
- **Known gap:** the optional (fourth) subject. The calculator supports it, but the data model has no per-student choice of an optional subject yet, so runs never mark a subject optional. Recorded in `DEVELOPMENT_PROGRESS.md`.
- **Verification (local, not GitHub CI):** backend **1214 passed, 9 skipped**, coverage 93.73%; lint, types, import contracts, migration check and OpenAPI are clean.

### 18.6 M6 — publication and the family view (2026-12-01, branch `feat/phase-09-m6`)

- **`examinations/publication.py`:**
  - **`publish`** (`result.publish`; MFA and a fresh step-up at the API):
    - Only a finished final run that is not stale can be published. A draft, stale or already-published run is refused.
    - An earlier live publication of the exam is marked superseded; its rows are kept. The exam becomes `published`.
    - On the exam's **first** publication, the students with a login and the guardians who receive notices get one in-app notice each after the commit (plus email when `examinations.notify_email` is on). A re-publication after an appeal does not notify again.
  - **`unpublish`** needs a mandatory reason. The rows are kept, the portal hides the result, and the exam returns to `processed`.
  - **CGPA** is recomputed for the run's students on both publish and unpublish.
  - **`published_results`** shows only one's own or one's children's published results (the Phase 7 relation), newest first. It includes subject names, positions only when `examinations.show_position_on_card` is on, and the overall CGPA. Anyone else gets `None` (404).
- **API** (3 routes): publish, unpublish, and the portal (`examinations.result.view_own`). Two new audit events.
- **Deviation from §13:** the portal route is `/api/v1/examinations/portal/students/{id}/`, the same pattern as the Phase 8 attendance portal, instead of `/api/v1/portal/children/{id}/results/`.
- **Test helpers:** the shared exam helpers moved to `examinations/tests/helpers.py` and the `two` fixture to `conftest.py`.
- **Verification (local, not GitHub CI):** backend **1217 passed, 9 skipped**, coverage 93.77%; lint, types, import contracts, migration check and OpenAPI are clean.

### 18.7 M7a — PDF renderer, bundled fonts and script checks (2026-12-01, branch `feat/phase-09-m7`)

- **Deviation from §14: M7 is split into M7a and M7b.**
  - **M7a (this branch):** the rendering engine, fonts, system libraries, CI and the verification tests, plus sample PDFs for the owner's review (ADR-088 Q3). It must not be merged before the owner has reviewed the samples.
  - **M7b (next):** the document templates (report card, transcript, admit card, tabulation sheet, seat plan; en and bn defaults), tenant-prefixed storage with expiry and the P30 cleanup, the endpoints, and the retrofit of the earlier printable documents (ID card, transfer certificate, monthly register).
  - Reason: the renderer, its dependency and the fonts are a separate review question (dependency, licence, script quality) from the document content.
- **New dependency `weasyprint>=70,<71`** (ADR-086). It pulls in `pydyf`, `tinycss2`, `cssselect2`, `fonttools` and `zopfli` (pure Python or wheels). It needs the system libraries Pango and HarfBuzz for text shaping. The backend image installs `libpango-1.0-0`, `libpangoft2-1.0-0` and `libharfbuzz-subset0`, and the runtime stage runs a smoke render at build time. CI installs Pango and `poppler-utils`.
- **Fonts** (`apps/core/fonts`, about 344 KB): Noto Sans (Latin), Noto Sans Bengali and Noto Naskh Arabic, regular and bold, WOFF from @fontsource 5.3.0. Licence: SIL OFL 1.1 (`OFL-LICENSE.txt` shipped). They are pinned by `SHA256SUMS` and verified once per process; a mismatch stops the rendering.
- **`apps/core/pdf.py`:**
  - One font family per script, used as a stack. One shared family name merged the files into one embedded font with colliding glyph ids.
  - A URL fetcher serves only the bundled fonts. Any other URL (network, `file:`, `data:`) stops the rendering (fail closed).
  - Limits: `MAX_HTML` 2,000,000 characters and `MAX_PAGES` 200.
- **Tests (`core/tests/test_pdf.py`, 8):**
  - fonts are checksummed and embedded per script, with no system-font fallback;
  - Latin text round-trips exactly; Bengali text keeps every character;
  - a Bengali conjunct is shaped (narrower than its parts kept apart by a ZWNJ, measured on a raster);
  - an Arabic paragraph is laid out right to left;
  - external, file, stylesheet and background URLs are refused;
  - the page and size limits hold.
  - The tests fail (they do not skip) when the poppler tools are missing.
- **Known limitation (text extraction, not rendering):** the rendering is correct (checked visually). Copying text out of the PDF can reorder a Bengali conjunct's characters (for example ন্ত্র comes out in another order), and some Arabic glyphs map to the wrong characters (for example بسم can come out as جسم). The probable cause is the font-subsetting path: the local check ran without the HarfBuzz subsetter (WeasyPrint fell back to fontTools), while the image installs `libharfbuzz-subset0`. Bengali keeps every character (tested); Arabic copy-paste is imperfect locally. Arabic is not a launch language; re-check extraction on the image when Arabic documents are planned.
- **Local Docker build not run:** the local sandbox cannot reach the Debian mirror. GitHub CI builds the image, including the smoke render.

### 18.8 M7b and M8 — documents and seat plans (2026-12-22, branch `claude/confident-albattani-ezskle`)

- **Generated PDFs (`apps.files.documents`, table `files_generateddocument`, RLS):** a module authorises and renders the HTML in the request; the tenant task `files.render_document` lays it out and stores it. Only the requester downloads, while still holding the permission and before expiry. **P30** purges expired documents.
- **Documents (`examinations/documents.py`):** report cards, transcripts, admit cards, tabulation sheets and seat plans, with shipped en and bn templates and optional published tenant templates.
  - Staff need `document.generate` (plus `result.view` for results). Exam managers, moderators and holders of student view cover their institution or campus; others only their assigned units.
  - Families get published report cards and transcripts only. Their copies expire after one day, and unpublishing or superseding a run withdraws its PDFs at once.
  - Admit cards apply `examinations.eligibility` rules with `attendance.*` only, because no result exists yet.
  - At most 150 students per card document.
- **Seat plans (M8, `examinations/seating.py`):** pure allocation by class and roll, optional class mixing, room capacities. **Computed on demand and not stored** (a deviation from "assign" in §8): no new table; the printed PDF is the copy used.
- **Retrofit:** `POST …/pdf/` for ID cards, transfer certificates and the monthly register.
- **Also:** tabulation and merit CSV.
- **Still open:** the owner's review of sample PDFs (ADR-088 Q3).

### 18.9 M9 and M10 — screens, real-stack journey, self-review (2026-12-22, branch `claude/confident-albattani-ezskle`)

- **Screens (`/examinations`, en and bn):** marks entry and moderation (phone cards, CSV export and import, stale-sheet reload), exam setup, results (process, publish, unpublish, CSV), admit cards and seat plans, grading schemes; portal results with PDF downloads; PDF buttons for ID card, transfer certificate and monthly register.
- **Smaller than §13:** the scheme editor edits the definition as JSON with a try-a-mark preview (no field-by-field editor); run comparison shows the number of changed students, not the rows.
- **E2E (`frontend/e2e/examinations.spec.ts`):** teacher enters marks on a phone and submits; the owner locks, processes and publishes; the guardian sees nothing before publication, then the result, and downloads the report card.
- **Fixed in M10:** see `docs/security/PHASE_09_SECURITY_REVIEW.md` §1 (G1: publishing returned 500 and sent no notices).
- **Still open (exit criteria §17):** the owner's sample PDF review; Arabic document templates and their checks; GitHub CI on these commits.

### 18.10 Arabic documents and run comparison (2026-12-22)

- **Arabic templates** for the five documents, right to left, with a left-to-right mark around codes, numbers and dates (the renderer ignores `unicode-bidi: isolate`). The API accepts `locale: "ar"`; the screens still ask only for en or bn, as there is no Arabic UI. **The Arabic wording needs a native reader's review.**
- **Fixed:** page numbers fell back to a system font in every document (`@page` did not inherit the bundled fonts).
- **Tests:** staff documents and the transcript are checked for the bundled font of each script (en, bn, ar).
- **Run comparison** now lists each changed student with the values before and after.

### Change notes
- 2026-12-22 — §18.10 added (supersedes the Arabic and run-comparison items of §18.9).
- 2026-12-22 — §18.8 and §18.9 added.
- 2026-11-29 — Created (Proposed) after the owner approved Phase 8 (ADR-082).
- 2026-12-01 — Approved by the owner with all recommended answers (ADR-083 to ADR-088 Accepted).
- 2026-12-01 — §18.7 added (M7 split into M7a and M7b; M7a notes).
