# Phase 9 — Security Self-Review (M10)

- **Scope:** everything Phase 9 added (M1–M10; plan `docs/plans/PHASE_09_PLAN.md`; ADR-083–088):
  - `examinations`: grading schemes, exams, papers, marks, result runs, publication, the family view, documents and seat plans, and the frontend screens;
  - `files.GeneratedDocument` and the PDF renderer (`apps.core.pdf`, WeasyPrint, bundled fonts);
  - platform operation P30, and PDF endpoints for the earlier printable documents.
- **Method:** reading the code paths, the automated gates and tests, and a real-stack journey (`frontend/e2e/examinations.spec.ts`).
- **Status:** a self-review by the implementer. It is not an independent review and does not replace the owner's approval.
- **Tenant hosts:** they stay disabled in every committed configuration.

## 1. Defects found and fixed during M10

| # | Defect | How it was found | Fix |
|---|---|---|---|
| G1 | **Publishing a result committed and then returned 500.** The notification queries ran in an `on_commit` callback, outside any tenant transaction, so the tenant query guard refused them and no notice was sent. The unit tests ran the callback inside a bound transaction and missed it. | Real-stack E2E | Notices are written inside the publishing transaction (emails are still sent after commit); regression test |
| G2 | The component-code field accepted capitals that the server refuses, with only a generic error | Real-stack E2E | The form lowercases the code and explains the format |
| G3 | Two different buttons were both labelled "Schedule" | Real-stack E2E | The paper button is "Set date and time" |
| G5 | Page numbers used a system font in every PDF | Per-script font check added to the document tests | `@page` uses the bundled font stack |
| G4 | Report cards and tabulation sheets printed marks as `81.0000`, and merit positions as untranslated scope keys | Reading sample PDFs | Trailing zeros are trimmed; positions use en and bn words |

## 2. Review of the attack surface

| Area | Finding |
|---|---|
| **Tenant isolation** | New tables carry standard RLS (ENABLE + FORCE) and are covered by the isolation registry. PDF rendering is a tenant task; files are stored under tenant-prefixed keys. P30 iterates per tenant through the platform catalogue. |
| **Generated documents** | A module authorises and renders the HTML in the request. Only the requester can fetch the PDF, only while still holding the permission it was made with (checked uncached), and only before expiry. Downloads are short-lived presigned URLs. Unpublishing or superseding a run withdraws its PDFs and the affected transcripts. |
| **Renderer** | The URL fetcher serves the bundled, checksummed fonts only; network, `file:` and `data:` URLs stop the rendering. HTML size and page limits apply. Templates use the sandboxed engine with autoescaping. |
| **Family view** | Only the student or a related guardian, and only published results; anything else is 404. Family PDFs expire after one day. |
| **Staff scope** | Without a wide permission, a member prints only for students of their assigned units. |
| **Publication** | MFA and a fresh step-up at the API; drafts and stale runs are refused. |
| **Exports** | The marks CSV and the tabulation CSV go through `apps.core.spreadsheets.csv_text`, which neutralises formulas. |
| **Supply chain** | One new dependency (`weasyprint`, ADR-086) with its system libraries; Trivy runs on the images in CI. |

## 3. Residual risks and open items (for the owner)

1. **Sample PDFs are not yet reviewed** (ADR-088 Q3).
2. **The Arabic document wording is not reviewed by a native reader.** The templates and their font checks exist; no screen offers Arabic yet.
3. **Text copied out of a PDF** can reorder Bengali conjuncts and mis-map some Arabic glyphs (plan §18.7). Rendering is correct.
4. **An optional subject chosen per student** is not modelled; check this before using a scheme whose optional-subject rule matters.
5. **Seat plans are computed, not stored** (plan §18.8): the printed PDF is the record of what was used.
6. **The E2E journey has one subject and two students, and the owner moderates.** Separate exam-controller and class-teacher roles are covered by API tests, not in the browser.
