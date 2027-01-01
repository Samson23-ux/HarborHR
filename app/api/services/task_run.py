from calendar import monthrange
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING
from uuid import UUID, uuid7

import sentry_sdk
import sentry_sdk.logger as sentry_logger

from app.api.models.employee import Employee, EmployeePay, EmploymentPeriod
from app.api.models.payroll_run import PayrollRun
from app.api.models.statutory_rules import StatutoryRule
from app.api.repo.payroll_run import PayrollRunRepository
from app.api.repo.redis import RedisRepository
from app.api.schemas.employee import EmploymentPeriodRange
from app.api.schemas.payroll_run import PayrollRunSummary
from app.api.schemas.payslip import PayslipInDb, PayslipSegmentInDb
from app.api.services.pay_calculation import PayCalculation
from app.api.services.payslip import PayslipSegmentService, PayslipService
from app.core.config import get_settings
from app.core.enum import ComputationStatus, PayrollRunStatus

if TYPE_CHECKING:
    # only in annotations; a runtime import would be circular
    from app.api.services.employee import EmployeeService

SETTINGS = get_settings()


class TaskRunService:
    def __init__(
        self,
        org_id: UUID,
        run_id: UUID,
        redis_repo: RedisRepository,
        run_repo: PayrollRunRepository,
    ):
        self._org_id = org_id
        self._run_id = run_id

        self._run_repo = run_repo
        self._redis_repo = redis_repo

        self._per_employee_adjustments = {}
        self._per_employee_one_off_values = {}

        self._payslips = []
        self._skipped_employees = []
        self._segments = []
        self._payslips_per_id = {}

        self._total_payslips = 0
        self._total_gross = Decimal("0.00")
        self._total_employee_pension = Decimal("0.00")
        self._total_employer_pension = Decimal("0.00")
        self._total_paye = Decimal("0.00")
        self._total_deductions = Decimal("0.00")
        self._total_net = Decimal("0.00")
        # every segment's prorated pay, summed per component for the run
        self._total_prorated_pay = {
            "basic": Decimal("0.00"),
            "housing": Decimal("0.00"),
            "transport": Decimal("0.00"),
            "other_allowance": Decimal("0.00"),
        }

    def get_employment_periods(
        self, run_period: date, periods: list[EmploymentPeriod]
    ) -> list[tuple[EmploymentPeriod, int]]:
        latest_period = periods[0]
        if latest_period.start_date < run_period.replace(day=1):
            return [periods[0]]

        return periods

    def _skip_employee(self, employee_id: UUID, reason: str):
        sentry_logger.warning(
            "Employee {employee_id} skipped in run {run_id}: {reason}",
            employee_id=employee_id,
            run_id=self._run_id,
            reason=reason,
            details={"org_id": self._org_id},
        )
        self._skipped_employees.append({"employee_id": employee_id, "reason": reason})

    def get_employee_pay(self, run_period: date, pay: list[EmployeePay]):
        if pay[0].effective_from < run_period.replace(day=1):
            return [pay[0]]

        res, pay_count = [], 0
        for p in pay:
            # keep the first pay that falls before the period to allow
            # for overlaps into the first n days of the period
            if p.effective_from < run_period.replace(day=1):
                if pay_count <= 0:
                    res.append(p)
                    pay_count += 1
                else:
                    break

            if (p.effective_from.year, p.effective_from.month) == (
                run_period.year,
                run_period.month,
            ):
                res.append(p)

        return res

    def _send_heartbeat(self):
        self._redis_repo.set_key_sync(
            f"ping:{self._run_id}", "1", SETTINGS.RUN_HEARTBEAT_INTERVAL * 2
        )

    def _payslip_payload(
        self,
        slip_id: UUID,
        gross: Decimal,
        bonus: Decimal,
        net_pay: Decimal,
        employee_id: UUID,
        monthly_paye: Decimal,
        reimbursement: Decimal,
        adjustments_total: int,
        other_deduction: Decimal,
        pensionable_pay: Decimal,
        employee_pension: Decimal,
        employer_pension: Decimal,
        adjustments: list[dict] | None = None,
    ) -> PayslipInDb:
        return PayslipInDb(
            id=slip_id,
            organization_id=self._org_id,
            payroll_run_id=self._run_id,
            employee_id=employee_id,
            gross=gross,
            pensionable_pay=pensionable_pay,
            employee_pension=employee_pension,
            employer_pension=employer_pension,
            bonus=bonus,
            reimbursement=reimbursement,
            adjustments_total=adjustments_total,
            other_deduction=other_deduction,
            monthly_paye=monthly_paye,
            net_pay=net_pay,
            adjustments=adjustments,
        )

    def _payslip_segment_payload(
        self,
        pay_id: UUID,
        slip_id: UUID,
        days_paid: int,
        gross: Decimal,
        segment_num: int,
        with_bonus: dict,
        monthly_paye: Decimal,
        pensionable_pay: Decimal,
        relief_without_one_off: Decimal,
        pay_calculation: PayCalculation,
        prorated_pay: dict,
        annual_tax_without_one_off: Decimal,
        annual_gross_without_one_off: Decimal,
        annual_taxable_without_one_off: Decimal,
    ) -> PayslipSegmentInDb:
        return PayslipSegmentInDb(
            organization_id=self._org_id,
            payslip_id=slip_id,
            employee_pay_id=pay_id,
            segment_num=segment_num,
            days_paid=days_paid,
            basic=pay_calculation.basic,
            housing=pay_calculation.housing,
            transport=pay_calculation.transport,
            other_allowance=pay_calculation.other_allowance,
            prorated_pay=prorated_pay,
            gross=gross,
            pensionable_pay=pensionable_pay,
            annual_gross=with_bonus.get("annual_gross_with_one_off")
            or annual_gross_without_one_off,
            relief=with_bonus.get("relief_with_one_off") or relief_without_one_off,
            annual_taxable_without_one_off=annual_taxable_without_one_off,
            annual_taxable_with_one_off=with_bonus.get("annual_taxable_with_one_off"),
            annual_tax=with_bonus.get("annual_tax_with_one_off")
            or annual_tax_without_one_off,
            one_off_tax=with_bonus.get("one_off_tax"),
            monthly_paye=monthly_paye,
        )

    def update_summary_counter(
        self,
        gross: Decimal,
        employee_pension: Decimal,
        employer_pension: Decimal,
        paye: Decimal,
        deductions: Decimal,
        net: Decimal,
    ):
        self._total_net += net
        self._total_paye += paye
        self._total_gross += gross
        self._total_deductions += deductions
        self._total_employee_pension += employee_pension
        self._total_employer_pension += employer_pension

    @staticmethod
    def _tax_with_one_off(
        bonus: Decimal | None,
        adjustments: list[dict] | None,
        employee_pension: Decimal,
        pay_calculation: PayCalculation,
        statutory_rule: StatutoryRule,
        annual_tax_without_one_off: Decimal,
    ):
        annual_gross_with_one_off = pay_calculation.calculate_annual_gross(
            bonus, adjustments
        )
        relief_with_one_off = pay_calculation.calculate_relief(
            statutory_rule.relief,
            statutory_rule.relief_percentage,
            annual_gross_with_one_off,
        )

        annual_taxable_with_one_off = pay_calculation.calculate_annual_taxable(
            annual_gross_with_one_off, employee_pension, relief_with_one_off
        )
        annual_tax_with_one_off = pay_calculation.calculate_annual_tax(
            statutory_rule.tax_bands, annual_taxable_with_one_off
        )

        one_off_tax = annual_tax_with_one_off - annual_tax_without_one_off

        return {
            "one_off_tax": one_off_tax,
            "relief_with_one_off": relief_with_one_off,
            "annual_tax_with_one_off": annual_tax_with_one_off,
            "annual_gross_with_one_off": annual_gross_with_one_off,
            "annual_taxable_with_one_off": annual_taxable_with_one_off,
        }

    def _compute_components(
        self,
        days_paid: int,
        calendar_days: int,
        statutory_rule: StatutoryRule,
        pay_calculation: PayCalculation,
        *,
        bonus: Decimal | None = None,
        adjustments: list[dict] | None = None,
        reimbursement: Decimal | None = None,
        other_deduction: Decimal | None = None,
    ):
        gross, adjustments_total = pay_calculation.calculate_gross(
            days_paid, calendar_days, bonus, adjustments
        )
        pensionable_pay = pay_calculation.calculate_pensionable_pay(
            days_paid, calendar_days, adjustments
        )

        employee_pension = pay_calculation.calculate_pension(
            pensionable_pay, statutory_rule.employee_pension_rate
        )
        employer_pension = pay_calculation.calculate_pension(
            pensionable_pay, statutory_rule.employer_pension_rate
        )

        annual_gross_without_one_off = pay_calculation.calculate_annual_gross()
        relief_without_one_off = pay_calculation.calculate_relief(
            statutory_rule.relief,
            statutory_rule.relief_percentage,
            annual_gross_without_one_off,
        )

        employee_pension_tax = pay_calculation.calculate_pension(
            pay_calculation.calculate_pensionable_pay(calendar_days, calendar_days),
            statutory_rule.employee_pension_rate,
        )

        annual_taxable_without_one_off = pay_calculation.calculate_annual_taxable(
            annual_gross_without_one_off, employee_pension_tax, relief_without_one_off
        )
        annual_tax_without_one_off = pay_calculation.calculate_annual_tax(
            statutory_rule.tax_bands, annual_taxable_without_one_off
        )

        monthly_paye = pay_calculation.calculate_paye(
            annual_tax_without_one_off, days_paid, calendar_days
        )

        with_one_off = {}
        if bonus or adjustments:
            with_one_off = self._tax_with_one_off(
                bonus,
                adjustments,
                employee_pension_tax,
                pay_calculation,
                statutory_rule,
                annual_tax_without_one_off,
            )

            monthly_paye += with_one_off.get("one_off_tax")
            monthly_paye = max(
                monthly_paye,
                Decimal("0.00"),
            )

        net_pay = pay_calculation.calculate_net(
            gross,
            employee_pension,
            monthly_paye,
            adjustments,
            reimbursement,
            other_deduction,
        )

        return {
            "gross": gross,
            "net_pay": net_pay,
            "with_one_off": with_one_off,
            "monthly_paye": monthly_paye,
            "pensionable_pay": pensionable_pay,
            "employee_pension": employee_pension,
            "employer_pension": employer_pension,
            "adjustments_total": adjustments_total,
            "relief_without_one_off": relief_without_one_off,
            "annual_tax_without_one_off": annual_tax_without_one_off,
            "annual_gross_without_one_off": annual_gross_without_one_off,
            "annual_taxable_without_one_off": annual_taxable_without_one_off,
        }

    def _compute_segment(
        self,
        pay_id: UUID,
        slip_id: UUID,
        segment_num: int,
        days_paid: int,
        adjustments: list | None,
        calendar_days: int,
        statutory_rule: StatutoryRule,
        pay_calculation: PayCalculation,
        *,
        bonus: Decimal | None = None,
        reimbursement: Decimal | None = None,
        other_deduction: Decimal | None = None,
    ) -> PayslipSegmentInDb:
        components = {}
        components = self._compute_components(
            days_paid,
            calendar_days,
            statutory_rule,
            pay_calculation,
            bonus=bonus,
            adjustments=adjustments,
            reimbursement=reimbursement,
            other_deduction=other_deduction,
        )

        if slip_id in self._payslips_per_id:
            self._payslips_per_id[slip_id]["gross"] += components["gross"]
            self._payslips_per_id[slip_id]["net_pay"] += components["net_pay"]
            self._payslips_per_id[slip_id]["other_deduction"] += (
                other_deduction or Decimal("0.00")
            )
            self._payslips_per_id[slip_id]["monthly_paye"] += components["monthly_paye"]
            self._payslips_per_id[slip_id]["pensionable_pay"] += components[
                "pensionable_pay"
            ]
            self._payslips_per_id[slip_id]["employee_pension"] += components[
                "employee_pension"
            ]
            self._payslips_per_id[slip_id]["employer_pension"] += components[
                "employer_pension"
            ]
            self._payslips_per_id[slip_id]["adjustments_total"] += components.get(
                "adjustments_total", Decimal("0.00")
            )
        else:
            self._payslips_per_id[slip_id] = {
                "gross": components["gross"],
                "net_pay": components["net_pay"],
                "other_deduction": other_deduction or Decimal("0.00"),
                "monthly_paye": components["monthly_paye"],
                "pensionable_pay": components["pensionable_pay"],
                "employee_pension": components["employee_pension"],
                "employer_pension": components["employer_pension"],
                "adjustments_total": components.get(
                    "adjustments_total", Decimal("0.00")
                ),
            }

        # the same prorated values the segment's gross is built from
        prorated_pay = pay_calculation._prorate(days_paid, calendar_days)
        for component, value in prorated_pay.items():
            self._total_prorated_pay[component] += value

        segment = self._payslip_segment_payload(
            pay_id,
            slip_id,
            days_paid,
            components["gross"],
            segment_num,
            components["with_one_off"],
            components["monthly_paye"],
            components["pensionable_pay"],
            components["relief_without_one_off"],
            pay_calculation,
            prorated_pay,
            components["annual_tax_without_one_off"],
            components["annual_gross_without_one_off"],
            components["annual_taxable_without_one_off"],
        )

        return segment

    def start_run(
        self,
        payslip_service: PayslipService,
        employee_service: EmployeeService,
        segment_service: PayslipSegmentService,
    ) -> tuple[PayrollRun, ComputationStatus, dict] | None:
        self._run_repo.set_org_id_sync(self._org_id)
        run_started_at = datetime.now(UTC)

        try:
            run_with_details = self._run_repo.sync_get_run_with_details(
                id=self._run_id,
                organization_id=self._org_id,
                run_status=PayrollRunStatus.DRAFT,
                computation_status=ComputationStatus.CALCULATING,
            )

            if run_with_details:
                row = run_with_details[0]

                run, statutory_rule = row[0], row[1]

                self._per_employee_adjustments = row[2]
                self._per_employee_one_off_values = row[3]

                previous_state = run.computation_status
                previous_run_values = {
                    "computation_status": previous_state.value,
                    "run_summary": getattr(run, "run_summary", None),
                    "prorated_pay": getattr(run, "prorated_pay", None),
                    "started_at": run.started_at.isoformat()
                    if run.started_at
                    else None,
                    "ended_at": run.ended_at.isoformat() if run.ended_at else None,
                    "updated_at": run.updated_at.isoformat()
                    if run.updated_at
                    else None,
                }

                employees: Sequence[Employee] = (
                    employee_service.get_organization_employees(
                        run_period=run.period,
                        organization_id=self._org_id,
                        is_active=True,
                    )
                )

                self._send_heartbeat()
                last_heartbeat_at = datetime.now(UTC)

                for e in employees:
                    if not e.employee_pay:
                        self._skip_employee(
                            e.id, "No pay record effective by the end of the period"
                        )
                        continue

                    employee_pay = self.get_employee_pay(run.period, e.employee_pay)
                    employment_periods = self.get_employment_periods(
                        run.period, e.employment_periods
                    )

                    # pay changes create segments in a run's period for an employee
                    # and a pay is only valid until the next pay so we create a split
                    # for an employment period when a pay changes and maintain a boundary
                    # which changes when we move from a pay to another
                    # (boundary = current pay - 1 day) days paid = boundary - seg_start
                    # seg_start: the clamped pay effective_from
                    # period_start: the clamped period start

                    segments = {}
                    month_end = run.period.replace(
                        day=monthrange(run.period.year, run.period.month)[1]
                    )
                    for period in employment_periods:
                        employment_range = EmploymentPeriodRange(
                            start=max(period.start_date, run.period.replace(day=1)),
                            end=min(period.end_date or month_end, month_end),
                        )
                        boundary = employment_range.end  # period's end

                        for pay in employee_pay:
                            if pay.effective_from > boundary:
                                continue

                            seg_start = max(pay.effective_from, employment_range.start)
                            days_paid = (boundary - seg_start).days + 1

                            if pay.version in segments:
                                segments[pay.version]["days_paid"] += days_paid
                            else:
                                segments[pay.version] = {
                                    "pay": pay,
                                    "days_paid": days_paid,
                                }

                            if pay.effective_from <= employment_range.start:
                                break

                            boundary = pay.effective_from - timedelta(days=1)

                    if not segments:
                        self._skip_employee(
                            e.id,
                            "No pay record covers the employment dates in the period",
                        )
                        continue

                    employee_numbers = self.calculate_run(
                        e.id,
                        segments,
                        statutory_rule,
                        monthrange(run.period.year, run.period.month)[1],
                    )

                    employee_deductions = (
                        employee_numbers["employee_pension"]
                        + employee_numbers["monthly_paye"]
                        + employee_numbers["other_deduction"]
                    )

                    self.update_summary_counter(
                        employee_numbers["gross"],
                        employee_numbers["employee_pension"],
                        employee_numbers["employer_pension"],
                        employee_numbers["monthly_paye"],
                        employee_deductions,
                        employee_numbers["net_pay"],
                    )

                    if datetime.now(UTC) >= last_heartbeat_at + timedelta(
                        seconds=SETTINGS.RUN_HEARTBEAT_INTERVAL
                    ):
                        self._send_heartbeat()

                run.started_at = run_started_at
                run.ended_at = datetime.now(UTC)
                run.computation_status = ComputationStatus.CALCULATED
                run.updated_at = datetime.now(UTC)

                run.run_summary = PayrollRunSummary(
                    total_payslips=self._total_payslips,
                    total_gross=self._total_gross,
                    total_employee_pension=self._total_employee_pension,
                    total_employer_pension=self._total_employer_pension,
                    total_paye=self._total_paye,
                    total_deductions=self._total_deductions,
                    total_net=self._total_net,
                    skipped_employees=self._skipped_employees,
                ).model_dump(mode="json")
                # replaced, never added to, so a recalculation matches its segments;
                # strings like run_summary so jsonb never turns them into floats
                run.prorated_pay = {
                    component: str(total)
                    for component, total in self._total_prorated_pay.items()
                }

                # a recalculation replaces the previous results in this transaction
                payslip_service.delete_run_payslips(self._run_id, self._org_id)
                payslip_service.create_payslips(self._payslips)
                segment_service.create_payslip_segments(self._segments)

                return run, previous_state, previous_run_values
        except Exception as exc:
            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while starting payroll run {run_id}",
                run_id=self._run_id,
                details={"org_id": self._org_id},
            )

            raise

    def calculate_run(
        self,
        employee_id: UUID,
        segments: dict,
        statutory_rule: StatutoryRule,
        calendar_days: int,
    ):
        # both maps come from jsonb_object_agg: keys are strings and amounts are
        # strings (cast in sql so no float conversion touches money)
        bonus, reimbursement = None, None
        employee_one_off = self._per_employee_one_off_values.get(str(employee_id))

        if employee_one_off:
            bonus = employee_one_off.get("bonus")
            reimbursement = employee_one_off.get("reimbursement")

            bonus = Decimal(bonus) if bonus is not None else None
            reimbursement = (
                Decimal(reimbursement) if reimbursement is not None else None
            )

        adjustments = self._per_employee_adjustments.get(str(employee_id))

        slip_id = uuid7()
        for i, s in enumerate(segments.values()):
            seg_num = i + 1
            pay: EmployeePay = s["pay"]
            days_paid: int = s["days_paid"]

            pay_calculation = PayCalculation(
                pay.basic, pay.housing, pay.transport, pay.other_allowance
            )

            sent_bonus = bonus if seg_num == 1 else None
            sent_adjustments = adjustments if seg_num == 1 else None
            sent_reimbursement = reimbursement if seg_num == 1 else None

            segment = self._compute_segment(
                pay.id,
                slip_id,
                seg_num,
                days_paid,
                sent_adjustments,
                calendar_days,
                statutory_rule,
                pay_calculation,
                bonus=sent_bonus,
                reimbursement=sent_reimbursement,
                other_deduction=pay.other_deduction,
            )

            self._segments.append(segment.model_dump(mode="json"))

        slip = self._payslip_payload(
            slip_id,
            self._payslips_per_id[slip_id]["gross"],
            bonus,
            self._payslips_per_id[slip_id]["net_pay"],
            employee_id,
            self._payslips_per_id[slip_id]["monthly_paye"],
            reimbursement,
            self._payslips_per_id[slip_id]["adjustments_total"],
            pay.other_deduction,
            self._payslips_per_id[slip_id]["pensionable_pay"],
            self._payslips_per_id[slip_id]["employee_pension"],
            self._payslips_per_id[slip_id]["employer_pension"],
            adjustments,
        )

        self._payslips.append(slip.model_dump(mode="json"))
        self._total_payslips += 1

        return {
            "gross": slip.gross,
            "net_pay": slip.net_pay,
            "employee_pension": slip.employee_pension,
            "employer_pension": slip.employer_pension,
            "monthly_paye": slip.monthly_paye,
            "other_deduction": slip.other_deduction or Decimal("0.00"),
        }

    def get_run(self) -> PayrollRun | None:
        # callers such as mark_run_as_failed open a fresh session; without the org
        # set, rls hides the run and the failure is silently never recorded
        self._run_repo.set_org_id_sync(self._org_id)
        return self._run_repo.get_run(id=self._run_id, organization_id=self._org_id)
