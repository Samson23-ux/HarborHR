# HarborHR: Project Path

The single reference for building HarborHR. It brings together the brief, every business rule as amended by later PM decisions, the final design, and the build plan.

Where a PM decision (D-xx) changed a rule (R-xx), the amended text appears here and the decision ID is shown next to it. The original brief and decisions log are in `harborhr-brief.md`.

---

## 1. Product summary

HarborHR is a payroll engine for Nigerian SMEs. It calculates each employee's monthly pay, takes each month's run through a controlled approval process, and stores payslips that reproduce exactly years later.

- **Backend only.** A separate frontend team consumes the API.
- **Free to run:** Postgres, Redis, Celery, Docker Compose. No AI.
- **Authentication** comes from the FastAPI template and isn't part of this project.

### Glossary

| Term | Meaning |
|---|---|
| Gross pay | All earnings for the month before deductions |
| Pensionable pay | basic + housing + transport (after proration) |
| Employee pension | 8% of pensionable pay, deducted from the employee |
| Employer pension | 10% of pensionable pay, a company cost, not deducted |
| PAYE | Monthly income tax, calculated on an annualized basis |
| Relief | Untaxed portion of income |
| Net pay | What reaches the employee's bank account |
| Proration | Paying only for the days employed in the month |
| Payroll run | One organization's payroll for one calendar month |
| Payslip | One employee's breakdown within one run |
| Adjustment | A correction to a past (approved or paid) run, applied in a later run |
| Segment | Part of a month with constant compensation, split at effective-date changes |

---

## 2. Roles and access

| Role | Can do |
|---|---|
| **Staff** (HarborHR) | Add statutory rule versions through a staff-only endpoint. Not linked to any organization. No access to customer payroll or employee data (D-13, D-15). |
| **Admin** | Everything a Payroll Officer can do. Approve runs (if eligible, see §4.8). Mark runs paid. Add Payroll Officers, Admins and employees. View all of their own organization's data. |
| **Payroll Officer** | Manage employees, employment periods and compensation. Start, recalculate and submit runs. Enter one-off values. Create adjustments. Send runs back to draft. Cancel draft runs. |
| **Employee** | View only their own payslips, only from `approved` or `paid` runs. Doesn't need a login to be paid (D-09). |

**Role is a permission on a login, not employment status** (D-04). Whether someone is paid depends only on employment periods and compensation. An Admin or Officer can also be an employee on the payroll.

### Authorization matrix

| Action | Staff | Admin | Officer | Employee |
|---|---|---|---|---|
| Add statutory rule version | ✅ | ❌ | ❌ | ❌ |
| Read statutory rules | ✅ | ✅ | ✅ | ❌ |
| Create/update employee, employment period, pay | ❌ | ✅ | ✅ | ❌ |
| Invite users / assign roles | ❌ | ✅ | ❌ | ❌ |
| Start run | ❌ | ✅ | ✅ | ❌ |
| Enter/edit one-off values (draft only) | ❌ | ✅ | ✅ | ❌ |
| Recalculate run (draft only) | ❌ | ✅ | ✅ | ❌ |
| Submit for review | ❌ | ✅ | ✅ | ❌ |
| Send back to draft (reason required) | ❌ | ✅ | ✅ | ❌ |
| Cancel run (draft only) | ❌ | ✅ | ✅ | ❌ |
| Approve run | ❌ | ✅ if eligible (§4.8) | ❌ | ❌ |
| Mark paid | ❌ | ✅ any Admin (D-19) | ❌ | ❌ |
| Create adjustment | ❌ | ✅ | ✅ | ❌ |
| View run, payslips, reports (own org) | ❌ | ✅ | ✅ | ❌ |
| View own payslips (approved or paid only) | ❌ | ✅ | ✅ | ✅ |

### Organization isolation
- Data never crosses organizations. A user from org A must not be able to read, change, or even confirm the existence of org B's data.
- A resource from another organization returns **404**, exactly like one that doesn't exist.
- Enforced in the application (scoped queries) **and** by Postgres Row-Level Security as a safety net (§6.5).
- Automated tests must prove isolation on **every** endpoint.

---

## 3. Scope

**In scope (MVP):**
1. Organization and user management (roles above), with invites.
2. Employees, employment periods, effective-dated compensation.
3. Versioned statutory rule tables (platform-wide).
4. Payroll runs: start, calculate, recalculate, submit, send back, approve, mark paid, cancel.
5. One-off values per run (bonus, reimbursement).
6. Payslips (JSON, not PDF), with line items.
7. Adjustments.
8. Reports: run summary, and statutory remittance summary (PAYE and pension totals).
9. Audit log.

**Out of scope:**
- Real bank transfers or payment integrations. "Mark paid" only records a reference string.
- Matching real Nigerian tax law. Use only the rules in this document.
- PDF payslips, email notifications (except invites), leave/attendance, overtime, loans, multi-currency.
- Handling of personal data after an organization departs (D-08). Document it as a known limit.
- No organization size limit is enforced (D-10).

---

## 4. Business rules (final, amendments applied)

Every rule must be covered by at least one test that references its ID.

### 4.1 Money and rounding
- **R-01:** All money is NGN with kobo precision. Never use binary floating point for money.
- **R-02:** Round half-to-even ("banker's rounding") to the nearest kobo.
- **R-03:** Each line is rounded once, at the point its rule specifies. Totals are sums of rounded lines; a total is never rounded separately.

### 4.2 Pay components
- **R-10:** Recurring monthly components: `basic`, `housing`, `transport` (pensionable and taxable); `other_allowance` (taxable, not pensionable).
- **R-11:** One-off components for a specific run: `bonus` (taxable, not pensionable); `reimbursement` (not taxable, not pensionable, added to net).
  - **D-03:** entered per employee against a specific **draft** run by an Officer or Admin. Many can be saved in one request. They freeze when the run is submitted.
- **R-12:** `other_deduction` is a fixed monthly amount, part of effective-dated compensation. It comes out of net pay and doesn't affect tax.
  - **D-02:** it is **not prorated**.
  - **D-17:** in a split month, the latest segment's pay version supplies it, applied once for the month.

### 4.3 Proration and employment
- **R-20:** Paid days are the days in the period inside an employment period, with start and end dates **both inclusive**.
- **D-05:** a rehired employee is the same person with a **new employment period**. Gaps between periods are unpaid. Two employment periods can fall in the same month. Past payslips never change.
- **R-21:** Each recurring component is prorated as monthly amount × (days paid in segment ÷ calendar days in month), rounded per R-02.
- **R-22:** Compensation changing mid-month splits the month into segments at the effective date. Each segment is prorated separately with its own amounts, and the rounded segment lines are summed.
- **R-23:** Period boundaries use the **Africa/Lagos** timezone.
- **R-24:** Employees with no employment days inside the period are not included in the run.
- **D-24:** a segment is one pay version within the month. Its days paid are all employed days under that version, even across two employment periods. Each pay version is prorated and taxed once.
- **D-25:** a new pay version's `effective_from` cannot fall in or before a period with an approved or paid run. Correct those periods with adjustments (R-80).
- **D-26:** a pay version with a wrong amount or `effective_from` can be **voided** (Officer or Admin, reason required) only while its `effective_from` is after the latest approved or paid period. Voided rows stay in the table (`voided_at`, `voided_by`, `void_reason`), are ignored when matching pay to days, and the void is logged in `employee_log`. After approval, corrections use adjustments.
- **Pay coverage:** the earliest pay version's `effective_from` must be ≤ the first employment period's start, so every employed day has a rate. On any day, the pay in force is the version with the latest `effective_from` ≤ that day.

### 4.4 Pension
- **R-30:** Employee pension = 8% × the period's pensionable pay (the sum of the rounded, prorated basic + housing + transport lines across **all** segments, plus pensionable adjustments, see D-20). Rounded once.
- **R-31:** Employer pension = 10% × the same pensionable pay. Rounded once. Not deducted from the employee, but it appears on the payslip and in reports.

### 4.5 PAYE
Calculated per segment from **full-month (unprorated)** amounts, then prorated at the end.

- **R-40:** Annual gross (AG) = (full-month basic + housing + transport + other_allowance) × 12.
- **R-41:** Annual relief = ₦200,000 + 20% × AG.
- **R-42:** Annual taxable = AG − (full-month employee pension × 12) − annual relief. If negative, use 0.
- **R-43:** Progressive bands (rule version 2026-01):

  | Band | Annual taxable income | Rate |
  |---|---|---|
  | 1 | first ₦300,000 | 7% |
  | 2 | next ₦300,000 | 11% |
  | 3 | next ₦500,000 | 15% |
  | 4 | next ₦500,000 | 19% |
  | 5 | next ₦1,600,000 | 21% |
  | 6 | above ₦3,200,000 | 24% |

- **R-44:** Monthly PAYE = annual tax × days paid ÷ (12 × calendar days in month). Round **only once**, at the end. Multiply before dividing (see §7.2).
- **R-45:** With multiple segments, apply R-40 to R-44 per segment, using that segment's full-month amounts and day count. PAYE is the sum of the rounded segment amounts.
- **R-46:** Bonus tax: recalculate annual tax with the bonus added to AG (which also raises relief under R-41). Bonus tax = annual tax with the bonus − annual tax without it. The whole difference is charged in that month, rounded once, and added to PAYE.
  - **D-16:** in a split month, the bonus belongs to the **latest** segment.

### 4.6 Net pay
- **R-50:** Net = gross − employee pension − PAYE − other_deduction + reimbursement (including non-taxable adjustments, see D-20).
- **R-51:** If any employee's net is negative, the run **can't be submitted**. The error lists every such employee with the reason.

### 4.7 Run lifecycle
- **R-60:** States: `draft` → `in_review` → `approved` → `paid`; `draft` → `cancelled`. `in_review` → `draft` (send back).
- **D-18:** `cancelled` is **terminal**. Re-running the period creates a **new** run; a cancelled run is never reopened.
- **R-61:** At most one non-cancelled run per organization per period (calendar month).
- **R-62:** A new run can be created only if every earlier run for the organization is `approved`, `paid` or `cancelled`. At most one run can be open (`draft` or `in_review`) at a time.
- **R-63:** A draft run can be recalculated at any time, and picks up the latest employees, compensation, one-off values and pending adjustments.
- **R-64:** Submit (`draft` → `in_review`) is done by an Officer or Admin and freezes the results. A run in review can be sent back to `draft` with a **required reason**.
- **R-66:** `approved` and `paid` runs and their payslips can never be changed or deleted, through any endpoint.
- **R-67:** Mark paid (`approved` → `paid`) is done by an Admin with a required payment reference (free-text ledger note; payment happens outside the system).
- **R-68:** Concurrent actions on the same run: exactly one succeeds. No duplicate or skipped transitions.

### 4.8 Approval eligibility (separation of duties)
- **D-11 (replaces R-65 and D-01):** The approver must be an Admin who did **not** start, recalculate, submit, enter one-off values for, or create an adjustment included in that run.
- **D-14:** Starting and submitting are never blocked by how many approvers exist. If no eligible approver exists, approve fails with a specific error code, and the organization fixes it by adding another Admin. Sending a run back **doesn't** clear anyone's prior involvement. A single-person organization can't complete approval.
- **D-12:** An eligible approver may approve a run that contains their own pay. The audit log must flag that this happened.
- **D-19:** The non-involvement rule applies to approval only. Any Admin may mark paid.

### 4.9 Rule versioning and reproducibility
- **R-70:** Statutory tables (tax bands, relief values, pension rates) are versioned with `effective_from`.
- **D-06 / D-13:** Statutory rules are **platform-wide**. Organizations read them but can't change them. Only HarborHR staff add versions.
- **R-71:** A run uses the version in effect on the **first day of its period**.
- **R-72:** Adding a version never changes approved or paid runs. A draft only switches version when it's recalculated.
- **R-73:** Every payslip must reproduce exactly years later, even after employees, compensation or rules change.

### 4.10 Adjustments
- **R-80:** An adjustment belongs to an employee, references the **approved or paid** run it corrects, and has **one** signed amount, **one** component type, and a required reason.
- **R-81:** Pending adjustments are included automatically in the organization's next draft run when it's calculated. They're marked applied only when **that run is approved**, in the same transaction as the approval.
  - If that run is cancelled, or sent back, the adjustment stays pending.
- **R-82:** Tax and pension treatment follows the component type (R-10, R-11).
- **D-20:** Adjustments are one-off amounts in the run that applies them. They're **never prorated and never annualized ×12**. A taxable adjustment is taxed with the bonus difference method (R-46), and a pensionable one adds to that month's pensionable pay.
- **D-21:** a negative taxable adjustment produces a negative difference, which reduces that month's PAYE. A negative pensionable adjustment reduces that month's pensionable pay. Monthly PAYE and pensionable pay are each floored at ₦0.
- Only Officers and Admins create adjustments.

### 4.11 Visibility and audit
- **R-90:** Employees see only their own payslips, only from `approved` or `paid` runs.
- **R-91:** The audit log records who, when, what, and before/after values for:
  - every run state change
  - every compensation change (any new or corrected pay record, including backdated ones)
  - every adjustment
  - every employee create or update (including employment periods)

  The audit log can't be edited through the API.
- **D-12:** approving a run that contains the approver's own pay is flagged in the audit log.

### 4.12 Organizations and retention
- **D-08:** A departing organization is **deactivated**, never deleted. Payroll records are kept.
- **§8:** Payslips and runs are never hard-deleted. Employees are deactivated, never deleted.
- **D-10:** No organization size limit.

---

## 5. Finance acceptance examples

All use rule version **2026-01**. Tests must reproduce each one **to the kobo**.

### Example 1: full month (period 2026-05)
Monthly: basic 300,000 · housing 150,000 · transport 50,000 · other_allowance 100,000

| Item | Amount |
|---|---|
| Gross | ₦600,000.00 |
| Pensionable | ₦500,000.00 |
| Employee pension | ₦40,000.00 |
| Employer pension | ₦50,000.00 |
| AG | ₦7,200,000.00 |
| Relief | ₦1,640,000.00 |
| Annual taxable | ₦5,080,000.00 |
| Annual tax | ₦1,011,200.00 |
| Monthly PAYE | **₦84,266.67** |
| **Net** | **₦475,733.33** |

### Example 2: joiner on 2026-06-11 (20 of 30 days)
| Item | Amount |
|---|---|
| Basic | ₦200,000.00 |
| Housing | ₦100,000.00 |
| Transport | ₦33,333.33 |
| Other allowance | ₦66,666.67 |
| Gross | ₦400,000.00 |
| Pensionable | ₦333,333.33 |
| Employee pension | ₦26,666.67 |
| Employer pension | ₦33,333.33 |
| PAYE (1,011,200 × 20 ÷ 360) | **₦56,177.78** |
| **Net** | **₦317,155.55** |

### Example 3: bonus ₦500,000 (period 2026-08)
| Item | Amount |
|---|---|
| Gross | ₦1,100,000.00 |
| Employee pension | ₦40,000.00 |
| AG with bonus | ₦7,700,000.00 |
| Relief with bonus | ₦1,740,000.00 |
| Annual taxable with bonus | ₦5,480,000.00 |
| Bonus tax (400,000 × 24%) | ₦96,000.00 |
| Monthly PAYE | **₦180,266.67** |
| **Net** | **₦879,733.33** |

### Example 4: basic rises 300,000 → 360,000 effective 2026-07-16 (signed off)
Segments: days 1–15 (15 days) and days 16–31 (16 days) of 31.

| Item | Seg 1 | Seg 2 |
|---|---|---|
| Basic | ₦145,161.29 | ₦185,806.45 |
| Housing | ₦72,580.65 | ₦77,419.35 |
| Transport | ₦24,193.55 | ₦25,806.45 |
| Other allowance | ₦48,387.10 | ₦51,612.90 |
| Gross | ₦290,322.59 | ₦340,645.15 |
| Pensionable | ₦241,935.49 | ₦289,032.25 |
| AG (full-month × 12) | ₦7,200,000 | ₦7,920,000 |
| Relief | ₦1,640,000 | ₦1,784,000 |
| Annual taxable | ₦5,080,000 | ₦5,598,400 |
| Annual tax | ₦1,011,200 | ₦1,135,616 |
| Monthly PAYE | ₦40,774.19 | ₦48,843.70 |

| Month totals | Amount |
|---|---|
| Basic | ₦330,967.74 |
| Gross | ₦630,967.74 |
| Pensionable (sum) | ₦530,967.74 |
| Employee pension | ₦42,477.42 |
| Employer pension | ₦53,096.77 |
| PAYE | **₦89,617.89** |
| **Net** | **₦498,872.43** |

### Example 5: negative net blocks review
Basic ₦100,000 only, `other_deduction` ₦150,000. The run calculates; **submit fails**, identifying the employee with a negative-net reason (R-51).

### Example 6: rounding (R-02)
| Raw (kobo) | Rounded |
|---|---|
| 10.5 | 10 |
| 11.5 | 12 |
| 10.4999 | 10 |
| 10.5001 | 11 |

### Regression: R-44 rounding order (joiner on 18 July, 14 of 31 days)
- Correct (round once): 101,120,000 kobo × 14 ÷ 372 = 3,805,591.40 → **₦38,055.91**
- Wrong (round monthly tax first): 8,426,667 × 14 ÷ 31 → ₦38,055.92

### Regression: Decimal operation order
- `Decimal("34.5") / 3` → 11.5 → rounds to **12**
- `Decimal(1) / 3 * Decimal("34.5")` → 11.4999… → rounds to **11**

Always multiply before dividing.

---

## 6. Architecture and design decisions

### 6.1 Data model
Conventions:
- Primary keys are UUIDv7.
- Money columns are `NUMERIC(14,2)`.
- Every FK uses `ON DELETE RESTRICT`. There's no cascade anywhere: records are deactivated, never deleted.

**role**
| Column | Type | Constraints |
|---|---|---|
| id | uuid | pk |
| name | string | not null, unique (staff, admin, payroll_officer, employee) |
| created_at / updated_at | timestamp | |

**organization**
| Column | Type | Constraints |
|---|---|---|
| id | uuid | pk |
| name | string | not null (not globally unique) |
| country | string | not null |
| is_active | bool | not null (deactivation, D-08) |
| created_at / updated_at | timestamp | |

**user** (login identity)
| Column | Type | Constraints |
|---|---|---|
| id | uuid | pk |
| email | string | nullable, unique |
| google_email | string | nullable, unique |
| google_id | string | nullable, unique |
| hashed_password | string | nullable |
| employee_id | uuid | fk → employee, nullable (null for staff and non-paid admins) |
| role_id | uuid | fk → role, not null |
| organization_id | uuid | fk → organization, nullable (null for staff) |
| is_active | bool | not null |
| created_at / updated_at | timestamp | |

**employee** (who the org pays)
| Column | Type | Constraints |
|---|---|---|
| id | uuid | pk |
| first_name | string | not null |
| last_name | string | not null |
| email | string | nullable, globally unique (a person belongs to one organization, D-22) |
| organization_id | uuid | fk → organization, not null |
| is_active | bool | not null (deactivation) |
| created_at / updated_at | timestamp | |

**employment_period**
| Column | Type | Constraints |
|---|---|---|
| id | uuid | pk |
| employee_id | uuid | fk, not null |
| start_date | date | not null |
| end_date | date | nullable (inclusive) |
| created_at | timestamp | |

- Check: `end_date IS NULL OR end_date >= start_date`.
- Exclusion constraint: no overlapping date ranges per employee.

**employee_pay** (insert-only, effective-dated)
| Column | Type | Constraints |
|---|---|---|
| id | uuid | pk |
| employee_id | uuid | fk, not null |
| basic | numeric(14,2) | not null |
| housing | numeric(14,2) | not null |
| transport | numeric(14,2) | not null |
| other_allowance | numeric(14,2) | nullable (treated as 0) |
| other_deduction | numeric(14,2) | nullable (treated as 0) |
| version | int | not null |
| effective_from | date | not null |
| created_by | uuid | fk → user |
| created_at | timestamp | |

- Unique `(employee_id, version)` and `(employee_id, effective_from)`.

**employee_log** (audit for employees, employment periods and compensation)
| Column | Type | Constraints |
|---|---|---|
| id | uuid | pk |
| employee_id | uuid | fk |
| previous_values | jsonb | nullable |
| current_values | jsonb | not null |
| created_by | uuid | fk → user |
| reason | string | not null |
| created_at | timestamp | |

**statutory_rules** (platform-wide, insert-only)
| Column | Type | Constraints |
|---|---|---|
| id | uuid | pk |
| relief | numeric(14,2) | not null (₦200,000) |
| relief_percentage | numeric | not null (20) |
| employee_pension_rate | numeric(3,1) | not null (8.0) |
| employer_pension_rate | numeric(3,1) | not null (10.0) |
| tax_bands | jsonb | not null (ordered band limits and rates) |
| version | int | not null |
| effective_from | date | not null |
| created_by | uuid | fk → user (staff) |
| created_at | timestamp | |

- Unique `version` and `effective_from`.

**invite**
| Column | Type | Constraints |
|---|---|---|
| id | uuid | pk |
| employee_id | uuid | fk, not null |
| organization_id | uuid | fk |
| hashed_token | string | not null, unique (SHA-256; raw token never stored) |
| role_id | uuid | fk |
| created_by | uuid | fk → user |
| status | enum | active, used, expired, revoked |
| expires_at | timestamp | not null |
| used_at | timestamp | nullable |
| created_at | timestamp | |

- Partial unique `(employee_id)` where `status = 'active'`.

**payroll_run**
| Column | Type | Constraints |
|---|---|---|
| id | uuid | pk |
| organization_id | uuid | fk, not null |
| period | date | not null (first day of the month) |
| statutory_rule_id | uuid | fk → statutory_rules, not null |
| run_status | enum | draft, in_review, approved, paid, cancelled |
| computation_status | enum | calculating, calculated, failed |
| payment_reference | string | nullable (required to mark paid) |
| started_at | timestamp | not null |
| ended_at | timestamp | nullable |
| last_enqueued_at | timestamp | not null |
| created_at / updated_at | timestamp | |

- Partial unique `(organization_id, period)` where `run_status <> 'cancelled'`.

**run_participant** (who touched a run, used for D-11)
| Column | Type | Constraints |
|---|---|---|
| id | uuid | pk |
| user_id | uuid | fk → **user**, not null |
| payroll_run_id | uuid | fk, not null |
| action | enum | STARTED, RECALCULATED, ONE_OFF_ENTERED, ADJUSTED, SUBMITTED, SENT_BACK, APPROVED, PAID, CANCELLED |
| created_at | timestamp | |

- Index `(payroll_run_id, user_id)` for the approver eligibility check.

**run_one_off_value**
| Column | Type | Constraints |
|---|---|---|
| id | uuid | pk |
| run_id | uuid | fk, not null |
| employee_id | uuid | fk, not null |
| bonus | numeric(14,2) | nullable |
| reimbursement | numeric(14,2) | nullable |
| created_by | uuid | fk → user, not null |
| created_at / updated_at | timestamp | |

- Unique `(run_id, employee_id)`.
- Accepted at run start or entered while the run is a draft. Frozen once submitted.

**payslip** (parent, one per employee per run)
| Column | Type | Constraints |
|---|---|---|
| id | uuid | pk |
| payroll_run_id | uuid | fk, not null |
| employee_id | uuid | fk, not null |
| gross | numeric(14,2) | not null |
| pensionable_pay | numeric(14,2) | not null |
| employee_pension | numeric(14,2) | not null |
| employer_pension | numeric(14,2) | not null |
| bonus | numeric(14,2) | nullable |
| reimbursement | numeric(14,2) | nullable |
| adjustments_total | numeric(14,2) | nullable |
| other_deduction | numeric(14,2) | nullable |
| monthly_paye | numeric(14,2) | not null |
| net_pay | numeric(14,2) | not null |
| created_at / updated_at | timestamp | |

- Unique `(payroll_run_id, employee_id)`.

**payslip_segment** (child, one per segment)
| Column | Type | Constraints |
|---|---|---|
| id | uuid | pk |
| payslip_id | uuid | fk, not null |
| segment_num | int | not null |
| employee_pay_id | uuid | fk → employee_pay, not null |
| days_paid | int | not null |
| basic / housing / transport / other_allowance | numeric(14,2) | not null (rounded prorated lines) |
| gross | numeric(14,2) | not null |
| pensionable_pay | numeric(14,2) | not null |
| annual_gross | numeric(14,2) | not null |
| relief | numeric(14,2) | not null |
| annual_taxable_without_bonus | numeric(14,2) | not null |
| annual_taxable_with_bonus | numeric(14,2) | nullable |
| annual_tax | numeric(14,2) | not null |
| bonus_tax | numeric(14,2) | nullable |
| monthly_paye | numeric(14,2) | not null |
| created_at | timestamp | |

**adjustment**
| Column | Type | Constraints |
|---|---|---|
| id | uuid | pk |
| employee_id | uuid | fk, not null |
| payroll_run_id | uuid | fk → the approved or paid run being corrected, not null |
| applied_in_run_id | uuid | fk → the run that applied it, nullable |
| component_type | enum | basic, housing, transport, other_allowance, bonus, reimbursement |
| amount | numeric(14,2) | not null, signed |
| status | enum | PENDING, APPLIED, CANCELLED |
| created_by | uuid | fk → user, not null |
| reason | string | not null |
| created_at | timestamp | |

**adjustment_log** (audit for adjustments, R-91)
| Column | Type | Constraints |
|---|---|---|
| id | uuid | pk |
| organization_id | uuid | fk → organization |
| adjustment_id | uuid | fk → adjustment |
| employee_id | uuid | fk → employee |
| previous_values | jsonb | nullable |
| current_values | jsonb | not null |
| created_by | uuid | fk → user, not null |
| reason | string | not null |
| created_at | timestamp | |

**run_value_log** (audit for changes to run values, e.g. one-offs)
| Column | Type | Constraints |
|---|---|---|
| id | uuid | pk |
| payroll_run_id | uuid | fk |
| employee_id | uuid | fk, nullable |
| previous_values | jsonb | nullable |
| current_values | jsonb | not null |
| created_by | uuid | fk → user, nullable (null for worker changes) |
| reason | string | not null |
| created_at | timestamp | |

**run_state_log** (audit for run transitions; its ID is also the SSE event ID)
| Column | Type | Constraints |
|---|---|---|
| id | uuid | pk |
| payroll_run_id | uuid | fk |
| previous_value | string | nullable |
| current_value | string | not null |
| created_by | uuid | fk → user, nullable (null for worker transitions) |
| reason | string | not null |
| flags | jsonb | nullable (e.g. `approver_own_pay: true`, D-12) |
| created_at | timestamp | |

**request_idempotency_key**
| Column | Type | Constraints |
|---|---|---|
| id | uuid | pk |
| organization_id | uuid | fk, not null |
| user_id | uuid | fk, not null |
| key | string | not null |
| request_hash | text | not null (hash of method + route + canonical body) |
| response_status | int | nullable |
| response_body | jsonb | nullable |
| resource_id | uuid | nullable (debugging only) |
| created_at | timestamp | not null |
| expires_at | timestamp | not null (created_at + 24h) |

- Unique `(organization_id, key)`.

### 6.2 Sign-up and invites
- **First sign-up** creates the organization and the initial Admin user **in one transaction**, with **no employee record** (D-23). There is no separate owner role.
- **A paid Admin** gets an employee record through the normal create-employee endpoint (pay and employment period sent together), which is then linked to their user (`user.employee_id`). The link is recorded in `employee_log`, because it decides whose payslips that login can see (R-90).
- **Linking:** create-employee accepts an optional `user_id`. In the same transaction as creating the employee, validate that the user exists in the same organization (otherwise 404), is active, and isn't already linked (backed by a unique constraint on `user.employee_id`). If any check fails, the whole request is rejected and no employee is created. Error codes: `USER_LINK_INVALID`, `USER_ALREADY_LINKED`.
- **Admins and Officers create employee records directly**, with employment periods and pay. Email is optional, so a cleaner with no email can be paid (D-09).
- **Invites only grant a login.** They're single-use, tied to one employee and email, carry the role, and expire. The raw token appears only in the email; only its SHA-256 hash is stored.
- **Acceptance is a POST** to a dedicated endpoint, never a GET link, because email scanners auto-open links. The endpoint:
  1. validates the hash
  2. checks expiry and that the token is unused
  3. creates the `user` row linked to the employee
  4. marks the invite used
- Admins invite Officers and Admins the same way.

### 6.3 Payroll run flow
1. An Officer or Admin starts a run for a period, optionally with one-off values. The server validates R-61/R-62, creates the run (`draft`, `calculating`), stores one-offs, records a `STARTED` participant, enqueues a calculation task, and returns **202 Accepted**.
2. The worker calculates (§6.6). On success: `calculated`. After retries are exhausted or recovery fails: `failed`.
3. While a run is `calculating`, edits to one-offs, submit and recalculate are rejected.
4. **Recalculate** (draft only) sets `calculating` and enqueues again.
5. **Submit** requires `draft` + `calculated` + no negative net (R-51). It freezes values.
6. **Send back** (in_review → draft) requires a reason.
7. **Approve** requires `in_review` and an eligible Admin (D-11). In **one transaction**: set `approved`, mark included adjustments `APPLIED`, write the audit log (with the D-12 flag if relevant).
8. **Mark paid** requires `approved`, any Admin, and a payment reference.
9. **Cancel** requires `draft`. Terminal.
10. A `failed` computation still occupies the period. It's retried, not replaced.

### 6.4 Concurrency and idempotency
**State transitions:**
- The server owns the transition logic. It never trusts a client-supplied expected state.
- Each action takes `SELECT ... FOR UPDATE NOWAIT` on the run row, re-reads the status, and applies only a valid transition.
- Error codes:
  - `RUN_LOCKED`: another actor holds the lock (retryable)
  - `RUN_STATE_STALE`: the action isn't valid for the current state

**Database invariants as the concurrency net:** a constraint is used wherever concurrent requests could get past an application check. That means the partial unique index on run period, the idempotency key uniqueness, and the employment period exclusion constraint.

**Request-level idempotency** applies to every retryable action: start, save one-off values, recalculate, submit, send back, approve, cancel, mark paid. In one transaction:
1. `INSERT INTO request_idempotency_key ... ON CONFLICT (organization_id, key) DO NOTHING RETURNING id`, inserted **before** doing the work.
2. **If a row comes back:** perform the action, store `response_status` and `response_body`, commit.
3. **If no row comes back,** read the existing row:
   - Expired (checked by `expires_at`): treat it as new.
   - Same hash with a stored response: return the stored response.
   - Different hash: `IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_PAYLOAD`.
   - Same hash with no response yet: retryable conflict (the first request is still in flight).

A nightly batch job deletes expired keys to prevent bloat. Correctness never depends on that job, because `expires_at` is checked on read.

**Resource-level guarantees** remain after keys expire: a late duplicate approve gets `RUN_STATE_STALE`, and a late duplicate start hits the period index.

### 6.5 Multi-tenancy (RLS)
- The app's database role is **not** the table owner, so RLS applies to it.
- Each request sets its organization with `set_config('app.org_id', ..., true)`. That's transaction-local, so it doesn't leak across pooled connections.
- Celery workers set the organization from the task payload.
- Migrations and the sweeper run as the owner role and bypass RLS.
- **RLS enabled on:** organization, employee, employment_period, employee_pay, employee_log, payroll_run, run_participant, run_one_off_value, payslip, payslip_segment, adjustment, adjustment_log, run_value_log, run_state_log, request_idempotency_key.
- **Child tables** without `organization_id` enforce the policy through their parent (employee or payroll_run).
- **RLS not enabled on:** user, invite, role, statutory_rules. These are controlled by authentication, authorization and membership checks. Statutory rules are global reference data.
- The application **also** scopes every query by organization. RLS is the safety net.

### 6.6 Calculation worker
- **One transaction,** with `REPEATABLE READ` so all inputs come from one consistent snapshot:
  1. Lock the run with `FOR UPDATE NOWAIT`. If it's locked, another worker owns it, so exit.
  2. Guard: the run must be `draft` + `calculating`. Otherwise exit. This protects against redelivered or duplicate tasks.
  3. Read the inputs, calculate, write payslips and segments (bulk insert), set `calculated`, write the state log, commit.
- **Crash before commit:** everything rolls back. The run stays `calculating` until recovery.
- **Celery settings:**
  - `acks_late=True`, so unfinished tasks are redelivered
  - prefetch multiplier 1, for long tasks
  - a hard time limit to reclaim hung workers
  - after retries are exhausted, mark the run `failed` and send the task to a DLQ
- **Stuck-run recovery:**
  - While calculating, the worker refreshes a Redis heartbeat key (TTL 2–3× the refresh interval).
  - A periodic sweeper requeues a run only if it's still `calculating`, the heartbeat is missing, **and** `last_enqueued_at` is older than `RUN_MAX_QUEUE_WAIT`.
  - Requeueing updates `last_enqueued_at`.
  - Duplicate messages are safe: the loser exits on the lock or the state guard.
- **Task-level idempotency:** the Celery task ID, plus the run state check.

### 6.7 Calculation order (per employee)
All calculation functions are **pure**: no database access. The service layer gathers inputs, calls them, and persists the results.

1. **Segments and proration.** Find days paid from employment periods (supports multiple periods per month, D-05) within the Africa/Lagos period boundaries. Group the employed days by the pay version in force on each day (latest `effective_from` ≤ that day): one segment per pay version, with days paid = all employed days under it, even across two employment periods (D-24). For each segment, prorate each recurring component (monthly × days ÷ calendar days) and round each line once (R-21, R-22).
2. **Segment earnings.** Segment gross = basic + housing + transport + other_allowance (rounded lines). Segment pensionable = basic + housing + transport.
3. **One-offs and adjustments.** Add bonus (taxable, not pensionable) and reimbursement (not taxable). Add pending adjustments by component type (D-20, R-82): never prorated, never annualized. Taxable adjustments join the bonus in the difference method, and pensionable ones join pensionable pay. In a split month, all of these attach to the **latest** segment (D-16).
4. **Month gross** = sum of rounded segment gross + bonus + taxable earning adjustments.
5. **Pension.** Month pensionable = sum of segment pensionable + pensionable adjustments. Employee pension 8% and employer pension 10%, each rounded once (R-30, R-31).
6. **Annual tax base per segment, from full-month amounts.** AG = full-month (basic + housing + transport + other_allowance) × 12. Relief = 200,000 + 20% × AG. Taxable = max(AG − full-month employee pension × 12 − relief, 0). No rounding.
7. **Annual tax per segment** through the progressive bands, with no intermediate rounding. On the latest segment, if there's a bonus or taxable adjustment, recalculate with it added to AG (and relief). Bonus tax = the difference, rounded once (R-46).
8. **Monthly PAYE per segment** = annual tax × days ÷ (12 × calendar days), multiplying before dividing, rounded once (R-44). Sum the segments and add bonus tax, which may be negative (R-45, D-21). Floor the month's PAYE at ₦0.
9. **Net** = gross − employee pension − PAYE − other_deduction (latest segment, unprorated, D-02/D-17) + reimbursement (+ non-taxable adjustments). If negative, flag for R-51.
10. **Persist** the payslip and segments with all inputs, intermediate values and references.

**Money in code:**
- Python `Decimal`, rounding with `quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)`.
- Never use float. Multiply before dividing (§5 regressions).

### 6.8 Reproducibility (R-73)
- Payslips reference **insert-only** sources: `employee_pay` versions per segment, `statutory_rule_id` on the run, one-off values and adjustments.
- They also store days paid, every rounded line, and every intermediate tax value.
- Corrections are always new rows (new pay versions, new rule versions, adjustments). Approved and paid payslips are never overwritten.
- **Enforcement for the MVP is in the application.** Database-level enforcement (revoking UPDATE/DELETE, or triggers) is deferred (§10).

### 6.9 Async notifications (SSE)
- Calculation is async, and the start/recalculate endpoints return 202.
- Events are pushed on a per-organization SSE stream **after** the database transaction commits. The worker publishes to Redis pub/sub, and the API instance holding the connection forwards it.
- **Event ID** = the `run_state_log` ID. On reconnect, the client sends `Last-Event-ID`, and missed events are replayed from `run_state_log`. The server subscribes **before** querying the replay, and the client tolerates duplicates.
- On load or reconnect, the client also fetches `GET /runs/{id}` for the authoritative current state. New tabs rely on this.

### 6.10 API contract requirements (for the frontend)
1. The OpenAPI spec is generated from the code. Once published, changes are additive only.
2. **Money in JSON:** a string with exactly two decimal places, e.g. `"475733.33"`. Never a float.
3. **One error format everywhere,** with a stable machine-readable `code`. Codes include `RUN_LOCKED`, `RUN_STATE_STALE`, `NO_ELIGIBLE_APPROVER`, `NEGATIVE_NET_PAY`, `IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_PAYLOAD`, `IDEMPOTENCY_REQUEST_IN_PROGRESS`, and `RUN_PERIOD_CONFLICT`.
4. **Whole-run validation** returns every employee's problem in one response, each with a code.
5. **`allowed_actions`** on each run, for the current user. The frontend never duplicates permission or state rules.
6. **Async calculation:** 202 on start/recalculate, status on `GET /runs/{id}`, events over SSE.
7. **`Idempotency-Key` header** on all retryable actions.
8. **Cursor pagination** on every list, in one consistent shape.
9. **Run summary:** headcount, total gross, total employee pension, total employer pension, total PAYE, total deductions, total net.
10. **Payslip line items** with label and category (earning, deduction, employer contribution). Categories:

    | Category | Components | Notes |
    |---|---|---|
    | Earning | Basic, Housing, Transport, Other allowance, Bonus | taxable |
    | Earning | Reimbursement | not taxable, added after tax |
    | Deduction | Employee pension, PAYE, Other deduction | |
    | Employer contribution | Employer pension | not deducted |

11. **Dates in ISO 8601.** Timestamps in UTC. Period boundaries are calculated in Africa/Lagos.
12. A resource from another organization returns **404**.

---

## 7. Non-functional requirements

| Area | Requirement |
|---|---|
| Correctness | Every R-xx and D-xx rule tested by ID. All §5 examples and regressions pass to the kobo. |
| Performance | A 500-employee run in under 10s on your machine (record the hardware). Read p95 under 300ms with a k6 test of 50 VUs. |
| Isolation | Tests prove no cross-organization read or write on any endpoint. |
| Concurrency | A test fires concurrent submit/approve/cancel/recalculate at one run and proves R-68. |
| Immutability | A test tries every write endpoint against an approved run and proves each one fails. |
| Reproducibility | A test changes compensation and adds a new rule version after approval, then proves the payslip still reproduces. |
| Idempotency | Tests for a retried approve, key reuse with a different payload, and an in-flight duplicate. |
| Observability | Structured logs with a request ID, a health endpoint, and calculation duration per run. |
| Engineering | Docker Compose, CI (pytest, mypy, ruff), Alembic migrations, a README with setup, design decisions, trade-offs and known limits. |
| Retention | No hard deletes of runs, payslips, employees or organizations. |

---

## 8. Trade-offs (recorded)

1. **Async vs sync calculation:** async, because a run can take up to 90s and would otherwise hold HTTP connections and pool resources.
2. **SSE vs polling:** SSE, because it pushes on completion with no wasted requests. `GET /runs/{id}` remains the source of truth.
3. **Faster execution vs database write pressure:** 2 workers × 4 concurrency gives 8 concurrent runs, each bulk-writing up to 5,000 rows. That's faster overall, but it loads Postgres. Fewer workers would reduce the load and increase total time.
4. **Long calculation transaction vs consistency:** one `REPEATABLE READ` transaction per run gives a consistent snapshot and atomic results. The cost is a connection and an open transaction for up to 90s, which holds back vacuum and reduces pool capacity at peak.
5. **Business rules in services vs database invariants:** flows and rules live in the service layer, while the database enforces only invariants that concurrent requests could break.

---

## 9. Risks and limits

- **Scale assumption (D-07):** 1,000 organizations, the largest with 5,000 employees, and 80% of runs in the last 3 working days of the month.
- **Worst case** (every organization with 5,000 employees, 90s per run, 8 concurrent): 1000 × 90 ÷ 8 ≈ **3.1 hours**. That fits comfortably in the 3-day window.
- **First bottleneck: Postgres.** Concurrent 5,000-row bulk writes, long-held connections and transactions, and vacuum held back.
- **Second:** the connection pool, since each calculation holds a connection for up to 90s.
- **RLS policies through parent joins** add per-row cost on large child tables such as `payslip_segment`.
- Personal data after an organization departs is unhandled (D-08).

---

## 10. Deferred and open items

| Item | Status |
|---|---|
| Database-level immutability (revoke UPDATE/DELETE, triggers) | Deferred. The app enforces it for now. Note it in README known limits, and bring it back as a hardening ticket. |
| OpenAPI contract review | Skipped up front. The spec is generated from code, and the endpoint list goes for review after ticket 1. |
| Redis idempotency key in the worker | Possibly redundant given the run state guard. Review during ticket 3. |
| SSE replay when log IDs commit out of order | Known edge case. The client refetch covers it. |

---

## 11. Build plan

Each ticket goes through a PR review. Change requests will arrive during the build; handle them without breaking published endpoints.

### Ticket 1: Foundation
- Organizations, users, roles, employees, employment periods, versioned pay
- First sign-up transaction; invite flow (create, email, POST accept)
- `employee_log` audit for employee, employment period and pay changes
- RLS for these tables, plus application-level org scoping
- **Tests:** organization isolation, overlapping employment periods rejected, pay version uniqueness, invite single-use and expiry

### Ticket 2: Rules and calculation engine
- `statutory_rules` versioning plus the staff endpoint; seed version 2026-01
- Pure calculation functions per §6.7
- **Tests:** every §5 example and regression, every R-xx rule in §4.1 to §4.6, D-02, D-16, D-17, D-20

### Ticket 3: Run lifecycle
- Start, recalculate, submit, send back, approve, mark paid, cancel
- Celery worker, recovery sweeper, heartbeat, DLQ
- Locking, `allowed_actions`, request idempotency, `run_participant` and D-11/D-12/D-14
- SSE stream
- **Tests:** R-60 to R-68, concurrency, idempotency, eligibility, the immutability write-endpoint test

### Ticket 4: Payslips, one-offs, adjustments
- One-off value endpoints (bulk), adjustments, payslip endpoints with line items, employee self-view (R-90)
- **Tests:** R-80 to R-82, R-90, D-03, reproducibility

### Ticket 5: Reports, audit, hardening
- Run summary, statutory remittance summary
- k6 load test, calculation duration metrics, README (decisions, trade-offs, limits)
- **Tests:** NFRs in §7
