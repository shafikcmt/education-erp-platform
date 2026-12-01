# Database Design

> PostgreSQL 17 is the only primary datastore (ADR-004). Diagrams: `ERD.md`. Tenancy: `MULTI_TENANT_ARCHITECTURE.md`.
> This is the **target design**. Tables are created phase by phase; field lists are indicative and finalized in each phase's plan.

## 1. Conventions

| Topic | Convention |
|---|---|
| Naming | `snake_case`; table names `<app>_<model>` (Django default) |
| Primary keys | UUIDv7 (ADR-012, accepted), native `uuid` type, generated only by `core.ids.new_id()` |
| Tenant column | `tenant_id UUID NOT NULL` + index on every tenant-owned table; usually leading column of composite indexes |
| Timestamps | `created_at`, `updated_at` (`timestamptz`, UTC) |
| Actors | `created_by_id`, `updated_by_id` (nullable FK to user) |
| Soft archive | Master data: `is_active` / `archived_at`; **no hard delete** of records referenced by finance, exams or audit |
| Financial records | Immutable after posting; corrections by reversal entries; no `UPDATE` of amounts |
| Money | `NUMERIC(18,2)` + `currency CHAR(3)`; never float |
| Percentages/rates | `NUMERIC(7,4)` |
| Dates | Academic/business dates `date`; events `timestamptz`; display in tenant/campus timezone |
| Enums | Text choices (Django `TextChoices`) + `CHECK` constraint; avoid PostgreSQL enum types (painful migrations) |
| Custom data | `extra JSONB NOT NULL DEFAULT '{}'` validated against `customization.CustomFieldDefinition`; GIN index only where filtered |
| Translations | Translatable master names stored as `name` + `name_i18n JSONB` (`{"bn": "...", "ar": "..."}`) |
| Optimistic locking | `version INTEGER` on records edited concurrently (marks, timetable, config drafts) |
| Uniqueness | Business keys unique per tenant: `UNIQUE (tenant_id, code)` |
| Large append-only tables | Range-partitioned by month when volume requires (audit, attendance, notifications). `attendance_record` was evaluated in Phase 8 M7 (5 M rows: every report query under 40 ms, no gain from partitioning) and stays a plain table until the ADR-080 trigger; see the decision log |

### Base abstract models (Phase 1/3)

```python
class BaseModel(models.Model):        # id = UUIDField(primary_key=True, default=core.ids.new_id, editable=False), created_at, updated_at
class TenantScopedModel(BaseModel):   # tenant FK, TenantManager (fail closed), created_by, updated_by
class InstitutionScopedModel(TenantScopedModel):  # + institution FK
class CampusScopedModel(InstitutionScopedModel):  # + campus FK (nullable where "all campuses" is valid)
```

## 2. Schema by domain

### 2.1 Platform: tenancy

| Table | Key columns |
|---|---|
| `tenancy_tenant` | id, slug (unique), name, status, default_locale, timezone, currency, country, data_region, settings JSONB, branding JSONB |
| `tenancy_tenantdomain` | id, tenant_id, domain (unique), is_primary, verified_at, verification_token |
| `tenancy_institution` | id, tenant_id, institution_type, name, name_i18n, code, preset_code, preset_version, settings JSONB |
| `tenancy_campus` | id, tenant_id, institution_id, name, code, address JSONB, timezone (nullable override), is_main |
| `tenancy_supportsession` | id, tenant_id, staff_user_id, reason, ticket_ref, approved_by_id, starts_at, ends_at, revoked_at |

### 2.2 Identity & RBAC

| Table | Key columns |
|---|---|
| `identity_user` | id (UUIDv7), email (unique + case-insensitive unique index), password (Argon2, Django), is_active, is_staff, email_verified_at, activated_at, last_password_change_at, deactivated_at, locale, display_name, last_login (phone: Phase 14) |
| `tenancy_membership` (Phase 3, RLS) | id, tenant_id, user_id, status (invited/active/suspended/left), invited_by, joined_at, last_seen_at — `UNIQUE (tenant_id, user_id)` (ADR-032) |
| `identity_mfadevice`, `identity_recoverycode`, `identity_accounttoken`, `identity_sessionrecord`, `identity_seendevice` | Phase 2: encrypted TOTP secret (ADR-031); hashed recovery codes; hashed single-use tokens (ADR-034); per-user session index with encrypted IP (ADR-036); new sign-in detection. Login history = audit events |
| `rbac_permission` | code (`module.resource.action`, PK or unique), module_code, description — seeded from manifests |
| `rbac_role` | id, tenant_id (NULL = platform role/system template; dual-scope RLS in Phase 3), code, name, name_i18n, kind (platform/template/tenant), institution_types[], is_system |
| `rbac_rolepermission` | role_id, permission_code |
| `rbac_roleassignment` | id, tenant_id, membership_id, role_id, scope_type (tenant/institution/campus), institution_id, campus_id, valid_from, valid_until |
| `rbac_platformroleassignment` | user_id, role_id (kind = platform), granted_by, granted_at, reason |

Object-level scopes (e.g. teacher → own sections; guardian → own children) are computed by selectors from domain relations, not stored as role assignments.

### 2.3 Module registry & billing

| Table | Key columns |
|---|---|
| `module_registry_module` | code (unique), name, category (platform/standard/extension), current_version, is_sellable, dependencies JSONB |
| `module_registry_featureflag` | key, default_enabled, rules JSONB |
| `module_registry_tenantmodule` | tenant_id, module_code, source (plan/addon/override/trial), enabled, valid_from, valid_until, settings JSONB |
| `billing_plan` | code, name, is_public, limits JSONB (incl. `max_institutions`, `max_campuses`, `max_active_students`, …; ADR-010), included_modules (M2M via `billing_planmodule`) |
| `billing_price` | plan_or_addon, currency, interval (month/year), amount NUMERIC, metric (flat/per_student_tier), tiers JSONB, active_from/to |
| `billing_addon` | code, module_code, name |
| `billing_subscription` | tenant_id, plan_code, status, current_period_start/end, trial_ends_at, gateway, gateway_ref |
| `billing_subscriptionitem` | subscription_id, addon_code, quantity |
| `billing_usagerecord` | tenant_id, metric (active_students/sms/storage_gb/ai_tokens), period, quantity |
| `billing_saasinvoice`, `billing_saaspayment` | Platform ↔ tenant invoices and payments (immutable) |

### 2.4 Customization

| Table | Key columns |
|---|---|
| `customization_configset` | tenant_id (nullable for presets), scope_type, scope_id, namespace, status (draft/published/archived), version, data JSONB, published_by, published_at |
| `customization_preset` | code (e.g. `madrasa.qawmi.v1`), institution_type, version, data JSONB (platform-managed) |
| `customization_customfielddefinition` | tenant_id, entity_type, key, label_i18n, field_type, validation JSONB (JSON Schema), required, visibility, permission_code, order, version, is_active |
| `customization_formdefinition` | tenant_id, code, entity_type, layout JSONB, version, status |
| `customization_workflowdefinition` | tenant_id, code, entity_type, states JSONB, transitions JSONB, version, status |
| `customization_workflowinstance` | tenant_id, definition_id, definition_version, entity_type, entity_id, state, history JSONB |
| `customization_rule` | tenant_id, code, namespace, expression JSONB (ADR-016), version, status |
| `customization_template` | tenant_id, code, kind (report_card/id_card/certificate/receipt/sms/email), engine, body, version, status |
| `customization_numbersequence` | tenant_id, scope, code, pattern (e.g. `{INST}-{YYYY}-{SEQ:5}`), next_value, gap_free |
| `customization_terminology` | tenant_id, scope, locale, key, value |

### 2.5 Academics & admissions

| Table | Key columns |
|---|---|
| `academics_academicyear` | tenant_id, institution_id, name, start_date, end_date, is_current |
| `academics_term` | academic_year_id, name, kind (term/semester/trimester), start/end |
| `academics_structurelevel` | institution_id, level_index, code (e.g. faculty/department/program/class/section/marhala/jamaat/batch), label_i18n — defines the configurable hierarchy |
| `academics_unit` | tenant_id, institution_id, campus_id, level_id, parent_id (self FK), name, code, capacity — generic tree node (class, section, department, program, batch…) |
| `academics_subject` | tenant_id, institution_id, code, name, credit NUMERIC (nullable), subject_type |
| `academics_curriculum` / `academics_offering` | which subjects/courses are offered for a unit in a year/term, teacher assignments |
| `timetable_period`, `timetable_room`, `timetable_slot` | timetable data |
| `admissions_inquiry` | tenant_id, institution_id, contact info, source, status |
| `admissions_admissioncycle` | institution_id, academic_year_id, target unit(s), open/close dates, form_definition_id, fee |
| `admissions_application` | tenant_id, cycle_id, applicant data, extra JSONB, status, workflow_instance_id, score, merit_rank |

> The generic `academics_unit` tree with configurable `structurelevel`s is how one schema supports School (Class→Section), University (Faculty→Department→Program) and Madrasa (Marhala→Jamaat). Decision to confirm in Phase 6 plan.

### 2.6 People

| Table | Key columns |
|---|---|
| `students_student` | tenant_id, institution_id, student_code (unique per tenant), user_id (nullable), names (incl. i18n), dob, gender, extra JSONB, status |
| `students_guardian` | tenant_id, user_id (nullable), name, phone, email, relation defaults |
| `students_studentguardian` | student_id, guardian_id, relation, is_primary, can_pickup, receives_notifications |
| `students_enrollment` | tenant_id, student_id, academic_year_id, unit_id (class/section/program), roll_no, status, start/end |
| `students_document` | student_id, file_id, doc_type |
| `staff_staff` | tenant_id, user_id, employee_code, designation, department_unit_id, employment_type, extra JSONB |
| `staff_teachingassignment` | staff_id, offering_id / unit_id, role (subject teacher/class teacher) |

### 2.7 Attendance, exams

| Table | Key columns |
|---|---|
| `attendance_register` (built, Phase 8 M1; the planned `attendance_session`) | tenant_id, institution_id, campus_id, year_id, term_id, unit_id, date, kind (daily/period; `hostel_rollcall` reserved for Phase 12), offering_id + sequence (period), slot_ref, taken_by, state (open/submitted/locked), submitted_at, locked_at, version |
| `attendance_record` (built) | institution_id, register_id, student_id, date (copied; kept equal by a composite key), status (present/absent/late/excused/leave), late_minutes, remark — partition-ready (ADR-080) |
| `attendance_staffrecord` (built) | institution_id, campus_id, staff_id, date (unique per staff), status, check_in, check_out, remark, marked_by |
| `attendance_leaverequest` (built) | institution_id, student_id **or** staff_id, start/end date, half_day, reason, state (pending/approved/rejected/cancelled), requested_by, decided_by, decided_at, workflow_instance_id |
| `examinations_gradingscheme` (built, Phase 9 M1) | tenant_id, institution_id, code (unique), name, name_i18n, kind (gpa/percentage/division/pass_fail), current_version, archived_at |
| `examinations_gradingschemeversion` (built) | institution_id, scheme_id, number (unique per scheme), definition JSONB (bands, pass rules, rounding, divisions; validated by the service), frozen_at — **a frozen version can be neither updated nor deleted (trigger)** |
| `examinations_exam` (built) | institution_id, year_id, term_id, code (unique per year), name, kind (term/final/class_test/model_test/composite), scheme_version_id (required outside draft), start/end date, status (draft → scheduled → marks_open → marks_closed → processed → published) |
| `examinations_examunit` (built) | exam_id, unit_id (units covered) |
| `examinations_examcomponent` (built) | exam_id, subject_id (null = exam-wide; a subject row overrides the same code), code, name, full_marks > 0, pass_marks ≤ full_marks, weight > 0, order |
| `examinations_paper` (built) | exam_id, offering_id (unique per exam), date, start_time, duration_minutes, room_ref, state (open/submitted/moderated/locked), version (optimistic), entered_by, submitted_at, locked_at, locked_by, workflow_instance_id (Phase 9 M4: the moderation workflow, when one is configured) |
| `examinations_mark` (built; the planned `markentry`) | exam_id, paper_id (same exam: composite key), student_id, component_id + full_marks (composite key to the component's full marks), marks NUMERIC(6,2) (present: 0–full marks; otherwise null), status (present/absent/exempt/malpractice), remark |
| `examinations_compositepart` (built) | exam_id (composite), source_id, weight (0–100; the sum is checked by the service) |
| `examinations_resultrun` (built) | exam_id, number, status (running/done/failed), draft, scheme_version_id, settings JSONB, input_hash (SHA-256), started_by, finished_at, published_at/by, unpublished_at, unpublish_reason — at most one live publication per exam; only finished, non-draft runs publish |
| `examinations_result` (built) | exam_id, run_id (same exam: composite key), student_id, total, percentage, gpa, grade, passed, eligible, subjects JSONB (per subject: marks, percentage, letter, point, passed, credits, reasons), messages JSONB, positions JSONB (`section`, `class`, `institution`) — derived; **never updated (trigger)** |
| `examinations_cumulative` (built) | student_id, year_id (null = overall), credits, points, cgpa, terms, computed_at — derived |

### 2.8 Fees & accounting (financial integrity critical)

| Table | Key columns |
|---|---|
| `fees_feehead` | tenant_id, institution_id, code, name, income_account_id |
| `fees_feestructure` / `fees_feestructureitem` | applicability (unit/year/category), heads, amounts, installments |
| `fees_invoice` | tenant_id, institution_id, student_id, number (sequence), issue_date, due_date, currency, total, status (draft/issued/partially_paid/paid/void) |
| `fees_invoiceline` | invoice_id, fee_head_id, amount, discount, net |
| `fees_concession` | student/invoice, kind (discount/scholarship/waiver), amount/percent, approved_by, workflow_instance_id |
| `fees_payment` | tenant_id, number, payer, method, gateway, gateway_ref, amount, currency, received_at, status, idempotency_key (unique per tenant) |
| `fees_paymentallocation` | payment_id, invoice_id, amount |
| `fees_refund` | payment_id, amount, reason, approved_by |
| `accounting_account` | tenant_id, institution_id, code, name, type (asset/liability/equity/income/expense), parent_id |
| `accounting_journalentry` | tenant_id, institution_id, number, date, source_type, source_id, memo, posted_at, reversal_of_id |
| `accounting_journalline` | entry_id, account_id, debit NUMERIC, credit NUMERIC, currency — constraint: sum(debit) = sum(credit) per entry (enforced in service + deferred constraint trigger) |
| `accounting_fiscalperiod` | institution_id, start, end, status (open/closed) — no postings into closed periods |

**Financial rules:**
1. Every payment, refund, concession and payroll posting creates journal entries in the **same transaction** as the source record.
2. Balance-changing operations lock affected rows (`SELECT ... FOR UPDATE`) in a consistent order to avoid deadlocks.
3. Payment endpoints require `Idempotency-Key`; webhook processing is idempotent by gateway event ID.
4. No deletes; voids and reversals only. Each posted entry is immutable (enforced by service + DB trigger rejecting UPDATE/DELETE of posted rows).
5. Gap-free receipt/invoice numbering uses a locked sequence row per scope (not PostgreSQL sequences, which can gap).

### 2.9 HR & payroll, hostel, transport, library, LMS, online exams, communication, AI

Outlined in `MODULE_CATALOG.md`; detailed schemas are defined in the plan of their phase (11–16). Fixed requirements now:
- Payroll runs are immutable once approved; posting to accounting is atomic.
- Hostel: `hostel_hostel → hostel_block → hostel_floor → hostel_room → hostel_bed`; `hostel_allocation` (student, bed, from, to, status) with exclusion constraint preventing overlapping active allocations per bed (`btree_gist`).
- Communication: `communication_message`, `communication_delivery` (partitioned), provider responses stored for audit.
- AI: `ai_conversation`, `ai_message`, `ai_toolcall` (audit), `ai_document`, `ai_chunk` (with `embedding vector(N)`, tenant_id, access metadata; HNSW index).

### 2.10 Audit & files

| Table | Key columns |
|---|---|
| `audit_auditevent` | id, occurred_at, tenant_id (nullable; dual-scope RLS in Phase 3), actor_user_id, actor_type (user/system/support/ai), support_session_id, action, outcome, target_type, target_id, metadata JSONB (allow-listed + redacted), user_agent_summary, request_id. Append-only, DB-enforced (grants + trigger); partitioning in Phase 18 |
| `audit_auditeventip` | event_id, ip_encrypted, ip_index (HMAC), ip_prefix, created_at. Deletable for retention/anonymization (ADR-036) |
| `files_file` | tenant_id, storage_key, original_name, content_type, size, checksum, uploaded_by, scan_status, retention_class |

## 3. Indexing guidelines

- Composite indexes start with `tenant_id` for tenant-filtered queries (`(tenant_id, institution_id, status)`).
- Index every FK used in joins; avoid speculative indexes.
- Partial indexes for hot subsets (`WHERE status = 'issued'`).
- GIN on JSONB only where queried by key; trigram (`pg_trgm`) for name search; FTS `tsvector` for global search.
- Review `EXPLAIN ANALYZE` for list endpoints with seeded realistic volumes (Phase 18).

## 4. Migration policy

1. One migration set per PR; reviewed for locking impact (avoid long `ACCESS EXCLUSIVE` locks on big tables — add columns nullable, backfill in batches, then constrain).
2. Expand → migrate → contract for renames/removals across releases.
3. RLS policies created by migrations for every new tenant table (helper operation `EnableTenantRLS("app_model")`: ENABLE + FORCE + `NULLIF(current_setting('app.tenant_id', true), '')::uuid` policy with `WITH CHECK`), verified by a CI test that lists tenant tables without policies (ADR-009). Migrations run as `erp_owner`; grants to `erp_app` are applied by the same helper.
4. Data migrations must be idempotent and tenant-aware.
5. No destructive migration without explicit owner approval noted in the PR.

## 5. Extensions required

`pgvector` (`vector`), `pg_trgm`, `btree_gist`, `citext`, `pgcrypto` (if DB-side UUID/crypto needed).

## Phase 3 implementation (as built)

Implemented in Phase 3 (migrations `tenancy.0001`–`0005`, `rbac.0005`–`0007`, `audit.0004`; plan §4, §5, §7, §24):

| Table | As built | RLS class |
|---|---|---|
| `tenancy_tenant` | Registry: slug (immutable, tombstoned, reserved list), status (`provisioning → active ⇄ suspended → offboarding → deleted`, enforced by a trigger), locales, timezone, currency, country, `limits` + override fields (ADR-010), `settings` (support-approval flag), branding. Runtime role has no `DELETE` | Self-scoped: a tenant context sees only its own row; no context sees all |
| `tenancy_tenantdomain` | domain (unique), kind, is_primary (one per tenant), verified_at | Standard tenant |
| `tenancy_institution`, `tenancy_campus` | code unique per tenant / institution, `archived_at` (no hard delete), one main campus per institution | Standard tenant |
| `tenancy_membership` | status invited/active/suspended/left, `UNIQUE (tenant_id, user_id)` | Standard tenant |
| `tenancy_invitation` | email (lower-case), role, scope, SHA-256 token hash (unique), expiry, accepted/revoked; one open invitation per (email, role, scope) | Standard tenant |
| `tenancy_supportsession` | read-only access level (CHECK), requested length 15–120 min, window from approval, one open session per staff member and tenant | Standard tenant |
| `tenancy_signuprequest` | Phase 5 M8: email, organisation, slug, institution type and name, locale, time zone, currency, country, status (pending/verified/provisioning/approved/rejected/expired), SHA-256 token hash (unique), 48-hour expiry, decision (by, at, reason), `provisioned_tenant` | Registry (allow-listed; no tenant exists yet) |
| `rbac_roleassignment` | scope type tenant/institution/campus with a consistency CHECK, validity window, revocation fields | Standard tenant |
| `rbac_role`, `rbac_rolepermission` | tenant system copies of templates and clones (`template_id`) | Dual: platform rows visible everywhere, tenant rows only in their tenant |
| `audit_auditevent`, `audit_auditeventip` | `tenant_id` set from the tenant context; IP side table follows by trigger | Private dual: platform and tenant scopes can't see each other |

- **Composite foreign keys** `(tenant_id, …)` join every tenant table to another (`MATCH SIMPLE`, `ON DELETE RESTRICT`); Django FKs between tenant tables have `db_constraint=False` (plan §4.4).
- **`SECURITY DEFINER` functions** (owner-only `SELECT` policies, fixed `search_path`): `tenancy_resolve_host` (F1), `tenancy_memberships_of` (F2), `tenancy_support_sessions_of` (F3). Only `apps.tenancy.selectors.platform` calls them.
- `CONN_MAX_AGE = 0` in every runtime setting (D4); the tenant is set per transaction with `set_config('app.tenant_id', …, true)`.

### Change notes
- 2026-11-05 — Initial version (Phase 0).
- 2026-11-05 — Updated for owner-approved ADR-009/010/011/012/013/014 (session auth, transaction-scoped RLS context, DB roles, UUIDv7 abstraction, tenant-level subscription with campus limits, uv/pnpm, layout).
- 2026-11-05 — Aligned with Phase 2 approvals (ADR-031 to ADR-037); see `plans/PHASE_02_PLAN.md` rev. 2.
- 2026-11-06 — Phase 2 implemented the identity/RBAC/audit tables exactly as designed in `plans/PHASE_02_PLAN.md` §7, plus `identity_sessionrecord.session_key_encrypted` (plan §18 D4). Dual-scope `tenant_id` columns exist on `rbac_role`, `rbac_rolepermission` and `audit_auditevent`; their RLS policies arrive in Phase 3.
- 2026-11-06 — ADR-040: `audit_auditevent.recorded_tx_at` (set by trigger to the writing transaction's start) and an `audit_auditeventip` guard trigger (runtime role: add IP rows only with their event; clear but never rewrite). **Never reverse the audit migrations in production**: `audit.0003` refuses reversal unless `ERP_ALLOW_AUDIT_ROLLBACK=true` outside production/staging, and reversing `audit.0001`/`0002` would remove the protection and the audit data.
- 2026-11-21 — Phase 3 M11: "Phase 3 implementation (as built)" added (tables, RLS classes, composite keys, definer functions).
- 2026-11-21 — Phase 4 M2: billing tables (plans, plan modules, add-ons, prices, subscriptions, items), module overrides and feature flags built as in `plans/PHASE_04_PLAN.md` §2 and §13.2; subscriptions, items and overrides are self-scoped and tenant-read-only.
- 2026-11-21 — Phase 4 M3: `module_registry_tenantmodule` is implemented as the resolved snapshot (tenant_id, module, source `platform`/`plan`/`addon`/`override`, enabled, disabled_reason) with standard tenant RLS. `valid_from`/`valid_until` and `settings` from the table above are not built (validity lives on subscription items and overrides). `billing_plan.trial_days` added (nullable).
- 2026-11-21 — Phase 4 M7: `billing_usagerecord` (tenant_id, metric `institutions`/`campuses`, value, period; unique per tenant, metric and day) with standard tenant RLS.
- 2026-11-22 — Phase 5 M1: `customization_configversion` (tenant_id, scope_type, institution, campus, number, status draft/published/archived, data JSONB of declared keys, note, published_at/by, based_on) with standard RLS, composite tenant keys and one draft / one published version per scope.
- 2026-11-22 — Phase 5 M2: `customization_preset` (code unique, institution_type, version, is_default, name, content JSONB with suggested modules and settings, checksum, deprecated_at; one active default per type), registry allow-list, SELECT only for the runtime role. `tenancy_institution.preset_code`/`preset_version` (existing columns) are now set at creation.
- 2026-11-22 — Phase 5 M3: `customization_ruledefinition` (namespace, key, name, rule JSONB AST, test_cases, number, status, published_at/by; one draft and one published per key) and `customization_fielddefinition` (entity, key, field_type, labels, required, options, validation, visibility, view/edit permission, pii, order, deprecated_at; key unique per entity), both standard tenant RLS.
- 2026-11-22 — Phase 5 M4: `customization_formdefinition`, `customization_workflowdefinition`, `customization_workflowinstance` (pinned definition, subject, state, context, SLA, one open per subject), `customization_workflowstep` (append-only) and `notifications_core_notification` (membership, kind, title, body, relative link, read_at, email_sent_at), all standard tenant RLS with composite tenant keys.
- 2026-11-22 — Phase 5 M5: `customization_templatedefinition` (kind, content per locale, versioned), `customization_numberingsequence` (key, pattern, scope, reset) and `customization_numbercounter` (sequence, institution, campus, period, value; unique per scope and period), standard tenant RLS with a composite key counter → sequence.
- 2026-11-22 — Phase 5 M6: `tenancy_institution.extra` and `tenancy_campus.extra` (JSONB, default `{}` in Django and in the database) hold validated custom field values.
- 2026-11-22 — Phase 5 M8: `tenancy_signuprequest` (platform registry, allow-listed; the FK is `provisioned_tenant_id`, not `tenant_id`, because the row is not tenant data). Closed rows are deleted after 30 days (P25).
- 2026-11-23 — `tenancy_invitation.recheck_inviter` (boolean, default false in Django and in the database): member-created invitations are re-authorised at acceptance (ADR-062).
- 2026-11-23 — Phase 6 M1 (ADR-063): `academics_academicyear` (institution, code, dates, status; one active per institution), `academics_term` (year, kind, order, dates), `academics_unit` (institution, campus, parent, `level_key` from the effective structure levels, code, capacity, archive), `academics_subject` (code, type, credits `NUMERIC(5,2)` when credit-based), `academics_offering` (year, term, unit, subject, credits) and `academics_offeringteacher` (offering, membership, role); all standard tenant RLS with composite `(tenant_id, institution_id, …)` keys.
- 2026-11-23 — Phase 6 M3 (ADR-064): `files_storedfile` (purpose, server-chosen key unique per tenant, owner type/id, original name, content type, declared and verified size, status, scan state, uploader, upload expiry, verified/deleted timestamps); standard tenant RLS.
- 2026-11-23 — Phase 6 M4 (ADR-065): `admissions_inquiry` (contact, interest, source, status, assignee, follow-up), `admissions_cycle` (institution, year, dates, status, bound form/workflow/merit rule/numbering keys, optional fee `NUMERIC(18,2)` + currency), `admissions_cycletarget` (unit, capacity) and `admissions_application` (cycle, target, number, promoted applicant columns, `core` and `extra` JSONB, status, source, workflow instance, score, merit rank, decision and response timestamps); standard tenant RLS with composite keys.
- 2026-11-23 — Phase 6 M5: `admissions_application` gains `verify_token_hash`, `verify_expires_at` and `status_token_hash` (SHA-256 hashes only; partial unique constraints where non-empty) for the public flow.
- 2026-11-26 — Phase 7 M1 (ADR-068): `students_student` (institution, number unique per institution, name and `name_i18n`, date of birth, gender, contact, photo file id, status, optional membership, source application, `extra` JSONB), `students_guardian` (tenant-wide; name, phone or email required, optional membership, `extra`), `students_studentguardian` (relation, one primary per student, pickup and notice flags) and `students_enrollment` (student, year, leaf unit, roll number unique per unit among active, status, dates; one active per student and year); standard tenant RLS with composite tenant/institution keys.
- 2026-11-26 — Phase 7 M3 (ADR-070): `staff_department` (institution, optional parent, code unique per institution, name and `name_i18n`, kind, archive), `staff_designation` (institution, code, name, archive), `staff_profile` (institution, optional home campus, number unique per institution, names, gender, contact, joining date, status, employment type, department, designation, optional membership — one profile per membership and institution — and `extra` JSONB) and `staff_unitadvisor` (year, unit, staff profile; unique per year, unit and staff; one primary per unit and year); standard tenant RLS with composite tenant/institution keys. These replace the planned `staff_staff` and `staff_teachingassignment` rows above: subject teaching stays in `academics_offeringteacher` (ADR-063).
- 2026-11-26 — Phase 7 M5: `students_transfercertificate` (institution, student, number unique per institution, reason, destination, issue date); standard tenant RLS with composite tenant/institution keys. Enrollment statuses `transferred`, `promoted`, `repeated`, `completed` and `withdrawn` and student statuses `withdrawn`, `transferred` and `alumni` are now written by the lifecycle services.
- 2026-11-26 — Phase 7 M6: `students_importjob` (institution, kind, file id, column mapping and options JSONB, status, row counts, row report JSONB, error, finished time); standard tenant RLS with the composite institution key; deleted after 30 days by P28.
- 2026-11-26 — Phase 7 M7 (ADR-071): `timetable_bellschedule` (institution, code, name, archive), `timetable_period` (schedule, order unique per schedule, name, start and end time with end after start, break flag), `timetable_room` (institution, optional campus, code, name, capacity, archive) and `timetable_slot` (year, term, unit, weekday 1–7, period, offering, teacher membership, room; unique per unit, per teacher and per room for the same year, term, weekday and period); standard tenant RLS with composite tenant/institution keys.
- 2026-11-26 — Phase 7 M8: `students_portalinvite` (invitation id unique per tenant, kind guardian or student, record id, linked time); standard tenant RLS.
- 2026-11-23 — Phase 6 M6: `admissions_test` (cycle, start, venue, capacity, maximum score `NUMERIC(8,2)`), `admissions_testassignment` (test, application, seat, score, absent; one seat per application and test) and `admissions_meritlist` (target, version, frozen ranking JSONB, rule key); `admissions_application` gains the composite key `(tenant_id, cycle_id, id)`; standard tenant RLS with composite keys.
- 2026-11-28 — Phase 8 M1 (ADR-076): `attendance_register` (one daily register per unit and date, one period register per offering, date and sequence; optimistic version), `attendance_record` (unique per register and student; date and institution kept equal to the register's by the composite key `(tenant_id, institution_id, register_id, date)`), `attendance_staffrecord` (unique per staff and date) and `attendance_leaverequest` (one person, valid dates); standard tenant RLS with composite tenant/institution keys.
- 2026-11-28 — Phase 8 M5 (ADR-078): `attendance_absencealert` (student, date unique; recipients count) and `attendance_studentflag` (student, year unique; percent, by rule, flagged on); standard tenant RLS with composite tenant/institution keys.
- 2026-11-28 — Phase 8 M7: the `attendance_record` partition evaluation is referenced in the conventions table (ADR-080); no schema change.
- 2026-12-01 — Phase 9 M1 (ADR-083): the examinations tables as built (schemes and frozen versions, exams, units, components, papers, marks tied to their component's full marks, composite parts, result runs, results, cumulative), with standard tenant RLS, composite tenant/institution keys and two immutability triggers.
- 2026-12-01 — Phase 9 M4: `examinations_paper.workflow_instance_id` (additive, nullable) for the optional moderation workflow.
- 2026-12-01 — Phase 9 M5: result rows record each subject's credits (CGPA reads them) and the positions per scope.
