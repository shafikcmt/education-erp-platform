# Phase 8 — Security Self-Review (M9)

- **Scope:** everything Phase 8 added (M1–M9; plan `docs/plans/PHASE_08_PLAN.md`; ADR-076–081):
  - `attendance`: registers and records, staff records, leave requests, absence alerts and flags, reports, the portal view;
  - settings and v3 presets, 8 permission codes and role templates;
  - small changes elsewhere: read selectors in `students` and `staff`, the promotion-variable hook, `apps.core.spreadsheets` (shared formula-safe CSV), audit events, platform operation P29;
  - the Phase 8 frontend;
  - the partition evaluation script and the device API design (no device code).
- **Method:**
  - I read every new code path.
  - The automated gates ran: isolation registry and RLS coverage on the six new tables, the URL authorization audit and host-route review for every new route, catalogue completeness (116 codes, P1–P29), import contracts, migration check, OpenAPI drift, and Trivy on both images (in CI).
  - Targeted tests (31 new backend tests) cover:
    - assigned versus manage marking;
    - 404 for hidden registers and leave;
    - 409 for stale saves;
    - the edit window, reasons, lock and unlock with step-up;
    - leave reviewers per permission combination;
    - alerts sent once per day;
    - flags;
    - report scopes and formula-safe CSV;
    - the portal relation;
    - cross-tenant isolation.
  - The real-stack E2E (`frontend/e2e/attendance.spec.ts`) runs on a phone viewport:
    - a class teacher takes and submits a register;
    - the absent student's guardian receives the in-app alert from the worker, sees the day in the portal and requests leave;
    - the class teacher approves the request;
    - the owner reads the report and its CSV.
- **Status:** this is a self-review by the implementer. It is not an independent review and does not replace the owner's approval.
- **Tenant hosts:** they stay disabled in every committed configuration. They are enabled only in the throwaway CI and local E2E stack.

## 1. Defects found and fixed during Phase 8

| # | Defect | How it was found | Fix |
|---|---|---|---|
| G1 | A query-string institution id (a string) never matched the permission engine's UUID targets, so the staff register answered 404 to authorised members | M4 API test | Parse the id as a UUID before the scope check; the report and portal views use the same helper |
| G2 | Audit metadata rejected nested change lists (the audit layer allows only short lists of scalars) | M2 tests | Changes are logged as `"<student>:<old>><new>"` strings, at most 50, plus a count |
| G3 | Two components shared the OpenAPI names `ReasonRequest` and `Document` | OpenAPI `--fail-on-warn` | Renamed (`UnlockSerializer`, `SubmitSerializer`, `RegisterDocumentSerializer`) |
| G4 | The register sheet and staff register copied server data into React state inside effects (stale data after a save, flagged by ESLint) | M8 lint | Keyed remount on a new register version; the staff register keeps only edits over the server rows |
| G5 | A backend image CVE published after the base image was pinned (CVE-2026-124851, libzstd1) | CI Trivy on the plan PR | Fail-closed package upgrade, like linux-pam in Phase 7 |
| G6 | **Pre-existing since Phase 3 M4:** the permission-cache version was bumped inside the revoking transaction, so a request racing the commit could cache the old grants under the new version; a revoked role then kept working for up to the cache TTL (300 s) | GitHub CI on the M9 PR (K5 revocation test, intermittent; all 20 requests after the commit returned 200) | The version is bumped now and again after the commit (`transaction.on_commit`) for both the tenant and the global token; a deterministic regression test |

## 2. Review of the attack surface

| Area | Finding |
|---|---|
| **Tenant isolation** | <ul><li>Six new tables, all with standard RLS (ENABLE + FORCE): registers, records, staff records, leave requests, absence alerts and flags.</li><li>Composite tenant/institution keys keep every row inside its institution. A record's date and institution must equal its register's, through the key on `(register, date)`. These database refusals are tested.</li><li>Isolation migrations refuse reversal. Cross-tenant tests return zero rows.</li><li>No runtime `BYPASSRLS`. P29 iterates per tenant through the platform catalogue.</li></ul> |
| **Authorization** | <ul><li>Every view declares the `attendance` module and permission codes. Services re-check the exact scope, uncached.</li><li>Marking is by relationship (ADR-073, ADR-077): a class teacher for daily registers, the offering teacher for period registers; `record.manage` covers its scope.</li><li>Reviewers and report readers are decided by permission combinations, never by role names: HR sees staff leave and staff reports, not students' attendance; a class teacher reviews only their own units.</li><li>Hidden registers, leave requests and students answer 404.</li></ul> |
| **Integrity of records** | <ul><li>Optimistic version per register: a stale save returns 409 and changes nothing.</li><li>Unique registers per unit and date, or per offering, date and sequence, are enforced by the database.</li><li>Past the edit window, edits need `record.manage` plus a reason, MFA and a fresh step-up.</li><li>Registers lock after 30 days (P29); unlocking needs the same checks and is audited.</li><li>Future dates are refused.</li><li>Approved leave is pre-filled but never overwrites a status a person saved.</li></ul> |
| **Privacy** | <ul><li>Absence alerts go only to the absent student's guardians who receive notices and have a login. They are sent once per day and contain no free text.</li><li>The portal view checks the child/own relation.</li><li>Audit events carry ids, dates and statuses, never names, remarks or reasons.</li><li>No minors' data is stored in browser storage (ADR-081 Q4).</li><li>The device design keeps biometric data off the platform.</li></ul> |
| **Exports** | Every CSV goes through `apps.core.spreadsheets.safe_cell`, which neutralises formulas (CSV injection); this is tested. The printable register uses the sandboxed template engine with autoescaping. |
| **Rules** | The `attendance.flag` namespace runs in the ADR-055 evaluator with declared variables only. A rule that fails evaluation flags nothing and is logged. |
| **Supply chain** | No new dependency in Phase 8. The libzstd1 upgrade is pinned by a version check. |

## 3. Residual risks and open items (for the owner)

1. **Leave attachments are not built.** Guardians have no upload permission; a guardian-facing upload needs its own authorisation (plan §18.3 A20).
2. **Unlock lasts only until the next nightly lock** (P29). This is intended for corrections, but a manager unlocking a month-old register must finish the same day.
3. **A correction from absent to present sends no follow-up alert.** The portal always shows the current status. SMS alerts wait for an SMS provider (Phase 14, the owner's decision).
4. **Concurrent saves** are serialised by a row lock and the version check, and tested at the service and API level. A threaded concurrency test is not written.
5. **Partition and performance figures are local measurements** (4 CPUs). Phase 18 re-measures them with D9.
6. **Device integration is a design only.** It needs ADR-028 (machine credentials) and a security review before any code.
7. **Still open from earlier phases:** no malware scanner; preset content is a draft; the flaky Phase 6 E2E step; the items moved to Phase 18.

### Change notes
- 2026-11-29 — Created (Phase 8 M9).
- 2026-11-29 — G6 added: permission-cache invalidation raced the revoke commit (found by CI on the M9 PR, fixed in the same PR).
