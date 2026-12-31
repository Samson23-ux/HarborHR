from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid7

import pytest

from app.api.services.task_run import TaskRunService
from app.core.enum import (
    AdjustmentComponent,
    AdjustmentType,
    ComputationStatus,
    PayrollRunStatus,
)
from test.test_pay_calculation import (
    EMPLOYEE_PENSION_RATE,
    EMPLOYER_PENSION_RATE,
    RELIEF_BASE,
    RELIEF_RATE,
    TAX_BANDS,
)

BASIC = Decimal("300000.00")
HOUSING = Decimal("150000.00")
TRANSPORT = Decimal("50000.00")
OTHER_ALLOWANCE = Decimal("100000.00")


def _statutory_rule() -> SimpleNamespace:
    """Rule version 2026-01 (R-43)"""
    return SimpleNamespace(
        id=uuid7(),
        relief=RELIEF_BASE,
        relief_percentage=RELIEF_RATE,
        employee_pension_rate=EMPLOYEE_PENSION_RATE,
        employer_pension_rate=EMPLOYER_PENSION_RATE,
        tax_bands=TAX_BANDS,
    )


def _pay(effective_from: date, version: int = 1, **overrides) -> SimpleNamespace:
    pay = {
        "id": uuid7(),
        "basic": BASIC,
        "housing": HOUSING,
        "transport": TRANSPORT,
        "other_allowance": OTHER_ALLOWANCE,
        "other_deduction": None,
        "version": version,
        "effective_from": effective_from,
    }
    pay.update(overrides)
    return SimpleNamespace(**pay)


def _period(start_date: date, end_date: date | None = None) -> SimpleNamespace:
    return SimpleNamespace(id=uuid7(), start_date=start_date, end_date=end_date)


def _employee(pay: list, periods: list) -> SimpleNamespace:
    """pay and periods are ordered latest first"""
    return SimpleNamespace(id=uuid7(), employee_pay=pay, employment_periods=periods)


def _adjustment(
    employee_id,
    amount: str,
    component_type: AdjustmentComponent,
    adjustment_type: AdjustmentType = AdjustmentType.INCREMENT,
) -> dict:
    return {
        "id": uuid7(),
        "employee_id": employee_id,
        "amount": Decimal(amount),
        "component_type": component_type,
        "adjustment_type": adjustment_type,
    }


def _one_off(employee_id, bonus: str | None = None, reimbursement: str | None = None):
    return {
        "employee_id": employee_id,
        "bonus": Decimal(bonus) if bonus else None,
        "reimbursement": Decimal(reimbursement) if reimbursement else None,
    }


def _money_str(value) -> str | None:
    return None if value is None else str(value)


def _one_off_map(one_offs: list[dict]) -> dict:
    """jsonb_object_agg shape: keyed by employee id as text, amounts as text"""
    return {
        str(o["employee_id"]): {
            "bonus": _money_str(o["bonus"]),
            "reimbursement": _money_str(o["reimbursement"]),
        }
        for o in one_offs
    }


def _adjustment_map(adjustments: list[dict]) -> dict:
    """jsonb shape: employee id as text -> that employee's adjustments"""
    grouped: dict[str, list[dict]] = {}
    for a in adjustments:
        grouped.setdefault(str(a["employee_id"]), []).append(
            {
                "adjustment_id": str(a["id"]),
                "amount": str(a["amount"]),
                "component_type": str(a["component_type"]),
                "adjustment_type": str(a["adjustment_type"]),
                "corrects_run_id": str(uuid7()),
            }
        )
    return grouped


def _set_one_offs(service: TaskRunService, one_offs: list[dict]):
    service._per_employee_one_off_values = _one_off_map(one_offs)


def _set_adjustments(service: TaskRunService, adjustments: list[dict]):
    service._per_employee_adjustments = _adjustment_map(adjustments)


def _full_month(service: TaskRunService, employee_id) -> dict:
    """Example 1 employee, period 2026-05 (31 of 31 days)"""
    pay = _pay(date(2025, 1, 1))
    return service.calculate_run(
        employee_id,
        {pay.version: {"pay": pay, "days_paid": 31}},
        _statutory_rule(),
        31,
    )


def _one_slip(service: TaskRunService) -> dict:
    assert len(service._payslips) == 1
    return {k: v for k, v in service._payslips[0].items()}


def _money(value) -> Decimal:
    return Decimal(str(value))


@pytest.fixture
def run_repo() -> MagicMock:
    return MagicMock()


@pytest.fixture
def redis_repo() -> MagicMock:
    return MagicMock()


@pytest.fixture
def service(
    run_repo: MagicMock,
    redis_repo: MagicMock,
) -> TaskRunService:
    return TaskRunService(
        org_id=uuid7(), run_id=uuid7(), run_repo=run_repo, redis_repo=redis_repo
    )


class TestRunValueMaps:
    """The run's one-offs and adjustments arrive from jsonb aggregates: keyed by
    employee id as text, with amounts as text so no float touches money"""

    def test_one_off_values_are_read_by_string_employee_id(
        self, service: TaskRunService
    ):
        employee_id = uuid7()
        service._per_employee_one_off_values = {
            str(employee_id): {"bonus": "500000.00", "reimbursement": "20000.00"}
        }

        _full_month(service, employee_id)
        slip = _one_slip(service)

        assert _money(slip["bonus"]) == Decimal("500000.00")
        assert _money(slip["reimbursement"]) == Decimal("20000.00")

    def test_adjustments_are_read_by_string_employee_id(
        self, service: TaskRunService
    ):
        employee_id = uuid7()
        service._per_employee_adjustments = {
            str(employee_id): [
                {
                    "adjustment_id": str(uuid7()),
                    "amount": "10000.00",
                    "component_type": "basic",
                    "adjustment_type": "increment",
                    "corrects_run_id": str(uuid7()),
                }
            ]
        }

        _full_month(service, employee_id)
        slip = _one_slip(service)

        assert _money(slip["adjustments_total"]) == Decimal("10000.00")
        assert _money(slip["gross"]) == Decimal("610000.00")


def _start_run_with(
    service: TaskRunService, run_repo: MagicMock, period: date, employees: list
) -> MagicMock:
    """Runs start_run for one period and returns the segment service mock"""
    run = SimpleNamespace(
        period=period,
        run_status=PayrollRunStatus.DRAFT,
        computation_status=ComputationStatus.CALCULATING,
        started_at=None,
        ended_at=None,
        updated_at=None,
    )
    run_repo.sync_get_run_with_details.return_value = [
        (run, _statutory_rule(), {}, {})
    ]
    employee_service = MagicMock()
    employee_service.get_organization_employees.return_value = employees
    payslip_service, segment_service = MagicMock(), MagicMock()

    service.start_run(payslip_service, employee_service, segment_service)
    return segment_service


def _days(segment_service: MagicMock) -> list[int]:
    segments = segment_service.create_payslip_segments.call_args.args[0]
    return [s["days_paid"] for s in segments]


class TestEmploymentPeriodDays:
    """R-20: paid for days between hire and exit date, both inclusive. Days come
    from the segment loop in start_run, against the run's month"""

    def test_employee_in_place_all_month(self, service, run_repo):
        employee = _employee([_pay(date(2025, 1, 1))], [_period(date(2025, 1, 6))])

        segments = _start_run_with(service, run_repo, date(2026, 5, 1), [employee])

        assert _days(segments) == [31]

    def test_mid_month_joiner(self, service, run_repo):
        """Example 2: hired 2026-06-11, paid days 11-30"""
        employee = _employee([_pay(date(2026, 6, 11))], [_period(date(2026, 6, 11))])

        segments = _start_run_with(service, run_repo, date(2026, 6, 1), [employee])

        assert _days(segments) == [20]

    def test_mid_month_leaver(self, service, run_repo):
        employee = _employee(
            [_pay(date(2025, 1, 1))],
            [_period(date(2025, 1, 6), end_date=date(2026, 6, 10))],
        )

        segments = _start_run_with(service, run_repo, date(2026, 6, 1), [employee])

        assert _days(segments) == [10]

    def test_joiner_and_leaver_in_same_month(self, service, run_repo):
        employee = _employee(
            [_pay(date(2026, 6, 5))],
            [_period(date(2026, 6, 5), end_date=date(2026, 6, 14))],
        )

        segments = _start_run_with(service, run_repo, date(2026, 6, 1), [employee])

        assert _days(segments) == [10]

    def test_rehire_with_two_periods_in_same_month(self, service, run_repo):
        """D-05: both periods on the same pay become one segment of 10 + 10"""
        employee = _employee(
            [_pay(date(2026, 6, 1))],
            [
                _period(date(2026, 6, 21)),
                _period(date(2026, 6, 1), end_date=date(2026, 6, 10)),
            ],
        )

        segments = _start_run_with(service, run_repo, date(2026, 6, 1), [employee])

        assert _days(segments) == [20]

    def test_period_ending_after_the_month_is_clamped(self, service, run_repo):
        """a planned exit next month: paid from the start date to month end"""
        employee = _employee(
            [_pay(date(2026, 12, 10))],
            [_period(date(2026, 12, 10), end_date=date(2027, 1, 5))],
        )

        segments = _start_run_with(service, run_repo, date(2026, 12, 1), [employee])

        assert _days(segments) == [22]

    def test_mid_month_raise_splits_the_month(self, service, run_repo):
        """each pay covers the days it was in force: v1 days 1-14, raise 15-31"""
        raised = _pay(date(2026, 12, 15), version=2, basic=Decimal("360000.00"))
        original = _pay(date(2026, 1, 1), version=1)
        employee = _employee([raised, original], [_period(date(2026, 1, 1))])

        segments = _start_run_with(service, run_repo, date(2026, 12, 1), [employee])
        created = segments.create_payslip_segments.call_args.args[0]

        assert _days(segments) == [17, 14]
        assert [s["employee_pay_id"] for s in created] == [
            str(raised.id),
            str(original.id),
        ]

    def test_cross_year_period_is_paid_in_full(self, service, run_repo):
        """month numbers alone would compare 6 < 1 as false and pay nothing"""
        employee = _employee([_pay(date(2025, 6, 1))], [_period(date(2025, 6, 1))])

        segments = _start_run_with(service, run_repo, date(2026, 1, 1), [employee])

        assert _days(segments) == [31]

    def test_employee_without_pay_is_skipped(self, service, run_repo):
        employee = _employee([], [_period(date(2026, 1, 1))])

        segments = _start_run_with(service, run_repo, date(2026, 12, 1), [employee])

        assert segments.create_payslip_segments.call_args.args[0] == []
        assert service._skipped_employees == [
            {
                "employee_id": employee.id,
                "reason": "No pay record effective by the end of the period",
            }
        ]


class TestEmployeePay:
    def test_pay_effective_before_period_uses_latest_version(
        self, service: TaskRunService
    ):
        latest = _pay(date(2026, 1, 1), version=2)
        older = _pay(date(2025, 1, 1), version=1)

        res = service.get_employee_pay(date(2026, 5, 1), [latest, older])

        assert res == [latest]

    def test_mid_month_change_returns_versions_in_period(self, service: TaskRunService):
        """Example 4: basic rises effective 2026-07-16"""
        raised = _pay(date(2026, 7, 16), version=2, basic=Decimal("360000.00"))
        joined = _pay(date(2026, 7, 1), version=1)

        res = service.get_employee_pay(date(2026, 7, 1), [raised, joined])

        assert res == [raised, joined]

    def test_mid_month_change_keeps_the_pay_in_force_on_day_one(
        self, service: TaskRunService
    ):
        """the earlier pay still covers the days before the raise"""
        raised = _pay(date(2026, 7, 16), version=3, basic=Decimal("360000.00"))
        in_force = _pay(date(2026, 1, 1), version=2)
        older = _pay(date(2025, 1, 1), version=1)

        res = service.get_employee_pay(date(2026, 7, 1), [raised, in_force, older])

        assert res == [raised, in_force]


class TestSummaryCounter:
    def test_totals_accumulate_across_employees(self, service: TaskRunService):
        service.update_summary_counter(
            Decimal("600000.00"),
            Decimal("40000.00"),
            Decimal("50000.00"),
            Decimal("84266.67"),
            Decimal("0.00"),
            Decimal("475733.33"),
        )
        service.update_summary_counter(
            Decimal("400000.00"),
            Decimal("26666.67"),
            Decimal("33333.33"),
            Decimal("56177.78"),
            Decimal("1000.00"),
            Decimal("316155.55"),
        )

        assert service._total_gross == Decimal("1000000.00")
        assert service._total_employee_pension == Decimal("66666.67")
        assert service._total_employer_pension == Decimal("83333.33")
        assert service._total_paye == Decimal("140444.45")
        assert service._total_deductions == Decimal("1000.00")
        assert service._total_net == Decimal("791888.88")


class TestCalculateRun:
    def test_example_1_full_month(self, service: TaskRunService):
        """Example 1 — R-10, R-30, R-31, R-40 to R-44, R-50"""
        employee_id, pay = uuid7(), _pay(date(2025, 1, 1))

        res = service.calculate_run(
            employee_id,
            {pay.version: {"pay": pay, "days_paid": 31}},
            _statutory_rule(),
            31,
        )

        slip = _one_slip(service)
        segment = service._segments[0]

        assert _money(slip["gross"]) == Decimal("600000.00")
        assert _money(slip["pensionable_pay"]) == Decimal("500000.00")
        assert _money(slip["employee_pension"]) == Decimal("40000.00")
        assert _money(slip["employer_pension"]) == Decimal("50000.00")
        assert _money(slip["monthly_paye"]) == Decimal("84266.67")
        assert _money(slip["net_pay"]) == Decimal("475733.33")
        assert slip["employee_id"] == str(employee_id)
        assert slip["payroll_run_id"] == str(service._run_id)
        assert slip["organization_id"] == str(service._org_id)

        assert segment["segment_num"] == 1
        assert segment["days_paid"] == 31
        assert segment["payslip_id"] == slip["id"]
        assert segment["employee_pay_id"] == str(pay.id)
        assert _money(segment["annual_gross"]) == Decimal("7200000.00")
        assert _money(segment["relief"]) == Decimal("1640000.00")
        assert _money(segment["annual_taxable_without_one_off"]) == Decimal(
            "5080000.00"
        )
        assert _money(segment["annual_tax"]) == Decimal("1011200.00")

        assert res["gross"] == Decimal("600000.00")
        assert res["monthly_paye"] == Decimal("84266.67")
        assert res["other_deduction"] == Decimal("0.00")
        assert service._total_payslips == 1

    def test_example_2_mid_month_joiner(self, service: TaskRunService):
        """Example 2 — R-20, R-21, R-30, R-31, R-44, R-50"""
        pay = _pay(date(2026, 6, 11))

        service.calculate_run(
            uuid7(),
            {pay.version: {"pay": pay, "days_paid": 20}},
            _statutory_rule(),
            30,
        )

        slip = _one_slip(service)

        assert _money(slip["gross"]) == Decimal("400000.00")
        assert _money(slip["pensionable_pay"]) == Decimal("333333.33")
        assert _money(slip["employee_pension"]) == Decimal("26666.67")
        assert _money(slip["employer_pension"]) == Decimal("33333.33")
        assert _money(slip["monthly_paye"]) == Decimal("56177.78")
        assert _money(slip["net_pay"]) == Decimal("317155.55")
        assert service._segments[0]["days_paid"] == 20

    def test_example_3_one_off_bonus(self, service: TaskRunService):
        """Example 3 — R-11, R-30, R-41, R-46, R-50"""
        employee_id, pay = uuid7(), _pay(date(2025, 1, 1))
        _set_one_offs(service, 
            [
                {
                    "employee_id": employee_id,
                    "bonus": Decimal("500000.00"),
                    "reimbursement": None,
                }
            ]
        )

        service.calculate_run(
            employee_id,
            {pay.version: {"pay": pay, "days_paid": 31}},
            _statutory_rule(),
            31,
        )

        slip = _one_slip(service)
        segment = service._segments[0]

        assert _money(slip["gross"]) == Decimal("1100000.00")
        assert _money(slip["bonus"]) == Decimal("500000.00")
        assert _money(slip["employee_pension"]) == Decimal("40000.00")
        assert _money(slip["monthly_paye"]) == Decimal("180266.67")
        assert _money(slip["net_pay"]) == Decimal("879733.33")

        assert _money(segment["annual_gross"]) == Decimal("7700000.00")
        assert _money(segment["relief"]) == Decimal("1740000.00")
        assert _money(segment["annual_taxable_with_one_off"]) == Decimal("5480000.00")
        assert _money(segment["one_off_tax"]) == Decimal("96000.00")

    def test_example_4_mid_month_salary_change(self, service: TaskRunService):
        """Example 4 (signed off 2026-11-12) — R-22, R-45"""
        joined = _pay(date(2026, 7, 1), version=1)
        raised = _pay(date(2026, 7, 16), version=2, basic=Decimal("360000.00"))

        service.calculate_run(
            uuid7(),
            {
                joined.version: {"pay": joined, "days_paid": 15},
                raised.version: {"pay": raised, "days_paid": 16},
            },
            _statutory_rule(),
            31,
        )

        slip = _one_slip(service)

        assert _money(slip["employee_pension"]) == Decimal("42477.42")
        assert _money(slip["employer_pension"]) == Decimal("53096.77")
        assert _money(slip["monthly_paye"]) == Decimal("89617.89")
        assert _money(slip["net_pay"]) == Decimal("498872.43")

        assert [s["segment_num"] for s in service._segments] == [1, 2]
        assert [s["days_paid"] for s in service._segments] == [15, 16]
        assert {s["payslip_id"] for s in service._segments} == {slip["id"]}
        assert [s["employee_pay_id"] for s in service._segments] == [
            str(joined.id),
            str(raised.id),
        ]

    def test_run_prorated_pay_sums_every_segment(self, service: TaskRunService):
        """The run's prorated pay is its segments' summed per component, so an
        employee split by a mid-month raise counts with both segments"""
        joined = _pay(date(2026, 7, 1), version=1)
        raised = _pay(date(2026, 7, 16), version=2, basic=Decimal("360000.00"))
        service.calculate_run(
            uuid7(),
            {
                joined.version: {"pay": joined, "days_paid": 15},
                raised.version: {"pay": raised, "days_paid": 16},
            },
            _statutory_rule(),
            31,
        )
        other = _pay(date(2025, 1, 1))
        service.calculate_run(
            uuid7(), {other.version: {"pay": other, "days_paid": 31}}, _statutory_rule(), 31
        )

        assert len(service._segments) == 3
        for component, total in service._total_prorated_pay.items():
            assert total == sum(
                _money(s["prorated_pay"][component]) for s in service._segments
            )
        # and the components add up to the payslips' gross
        assert sum(service._total_prorated_pay.values()) == sum(
            _money(s["gross"]) for s in service._segments
        )

    def test_reimbursement_and_other_deduction_affect_net_only(
        self, service: TaskRunService
    ):
        """R-11, R-12, R-50"""
        employee_id = uuid7()
        pay = _pay(date(2025, 1, 1), other_deduction=Decimal("5000.00"))
        _set_one_offs(service, 
            [
                {
                    "employee_id": employee_id,
                    "bonus": None,
                    "reimbursement": Decimal("20000.00"),
                }
            ]
        )

        res = service.calculate_run(
            employee_id,
            {pay.version: {"pay": pay, "days_paid": 31}},
            _statutory_rule(),
            31,
        )

        slip = _one_slip(service)

        assert _money(slip["gross"]) == Decimal("600000.00")
        assert _money(slip["monthly_paye"]) == Decimal("84266.67")
        assert _money(slip["reimbursement"]) == Decimal("20000.00")
        assert _money(slip["other_deduction"]) == Decimal("5000.00")
        assert _money(slip["net_pay"]) == Decimal("490733.33")
        assert res["other_deduction"] == Decimal("5000.00")


class TestAdjustments:
    """R-80 to R-82, D-20, D-21. Base: Example 1 employee, period 2026-05.

    Adjustments are never prorated or annualized. Taxable ones use the R-46
    difference method against the full-month annual taxable (5,080,000, so 24%
    at the margin); pensionable ones change only that month's pensionable pay.
    """

    def test_pensionable_basic_increment(self, service: TaskRunService):
        employee_id = uuid7()
        _set_adjustments(service, 
            [_adjustment(employee_id, "100000.00", AdjustmentComponent.BASIC)]
        )

        _full_month(service, employee_id)
        slip = _one_slip(service)
        segment = service._segments[0]

        assert _money(slip["gross"]) == Decimal("700000.00")
        assert _money(slip["pensionable_pay"]) == Decimal("600000.00")
        assert _money(slip["employee_pension"]) == Decimal("48000.00")
        assert _money(slip["employer_pension"]) == Decimal("60000.00")
        assert _money(slip["monthly_paye"]) == Decimal("103466.67")
        assert _money(slip["net_pay"]) == Decimal("548533.33")
        assert _money(slip["adjustments_total"]) == Decimal("100000.00")

        assert _money(segment["annual_gross"]) == Decimal("7300000.00")
        assert _money(segment["relief"]) == Decimal("1660000.00")
        assert _money(segment["annual_taxable_without_one_off"]) == Decimal(
            "5080000.00"
        )
        assert _money(segment["annual_taxable_with_one_off"]) == Decimal("5160000.00")
        assert _money(segment["one_off_tax"]) == Decimal("19200.00")

    def test_pensionable_housing_decrement(self, service: TaskRunService):
        """D-21: a negative taxable adjustment reduces that month's PAYE"""
        employee_id = uuid7()
        _set_adjustments(service, 
            [
                _adjustment(
                    employee_id,
                    "50000.00",
                    AdjustmentComponent.HOUSING,
                    AdjustmentType.DECREMENT,
                )
            ]
        )

        _full_month(service, employee_id)
        slip = _one_slip(service)

        assert _money(slip["gross"]) == Decimal("550000.00")
        assert _money(slip["pensionable_pay"]) == Decimal("450000.00")
        assert _money(slip["employee_pension"]) == Decimal("36000.00")
        assert _money(slip["employer_pension"]) == Decimal("45000.00")
        assert _money(slip["monthly_paye"]) == Decimal("74666.67")
        assert _money(slip["net_pay"]) == Decimal("439333.33")
        assert _money(service._segments[0]["one_off_tax"]) == Decimal("-9600.00")

    def test_taxable_other_allowance_is_not_pensionable(self, service: TaskRunService):
        employee_id = uuid7()
        _set_adjustments(service, 
            [_adjustment(employee_id, "60000.00", AdjustmentComponent.OTHER_ALLOWANCE)]
        )

        _full_month(service, employee_id)
        slip = _one_slip(service)

        assert _money(slip["gross"]) == Decimal("660000.00")
        assert _money(slip["pensionable_pay"]) == Decimal("500000.00")
        assert _money(slip["employee_pension"]) == Decimal("40000.00")
        assert _money(slip["employer_pension"]) == Decimal("50000.00")
        assert _money(slip["monthly_paye"]) == Decimal("95786.67")
        assert _money(slip["net_pay"]) == Decimal("524213.33")

    def test_bonus_adjustment_is_taxed_like_a_bonus(self, service: TaskRunService):
        employee_id = uuid7()
        _set_adjustments(service, 
            [_adjustment(employee_id, "200000.00", AdjustmentComponent.BONUS)]
        )

        _full_month(service, employee_id)
        slip = _one_slip(service)

        assert _money(slip["gross"]) == Decimal("800000.00")
        assert _money(slip["pensionable_pay"]) == Decimal("500000.00")
        assert _money(slip["employee_pension"]) == Decimal("40000.00")
        assert _money(slip["monthly_paye"]) == Decimal("122666.67")
        assert _money(slip["net_pay"]) == Decimal("637333.33")

    def test_reimbursement_adjustment_only_changes_net(self, service: TaskRunService):
        """R-50: non-taxable adjustments are added to net"""
        employee_id = uuid7()
        _set_adjustments(service, 
            [_adjustment(employee_id, "30000.00", AdjustmentComponent.REIMBURSEMENT)]
        )

        _full_month(service, employee_id)
        slip = _one_slip(service)

        assert _money(slip["gross"]) == Decimal("600000.00")
        assert _money(slip["pensionable_pay"]) == Decimal("500000.00")
        assert _money(slip["employee_pension"]) == Decimal("40000.00")
        assert _money(slip["monthly_paye"]) == Decimal("84266.67")
        assert _money(slip["net_pay"]) == Decimal("505733.33")

    def test_multiple_adjustments_are_combined(self, service: TaskRunService):
        employee_id = uuid7()
        _set_adjustments(service, 
            [
                _adjustment(employee_id, "100000.00", AdjustmentComponent.BASIC),
                _adjustment(
                    employee_id,
                    "50000.00",
                    AdjustmentComponent.HOUSING,
                    AdjustmentType.DECREMENT,
                ),
            ]
        )

        _full_month(service, employee_id)
        slip = _one_slip(service)

        assert _money(slip["gross"]) == Decimal("650000.00")
        assert _money(slip["pensionable_pay"]) == Decimal("550000.00")
        assert _money(slip["employee_pension"]) == Decimal("44000.00")
        assert _money(slip["employer_pension"]) == Decimal("55000.00")
        assert _money(slip["monthly_paye"]) == Decimal("93866.67")
        assert _money(slip["net_pay"]) == Decimal("512133.33")
        assert _money(slip["adjustments_total"]) == Decimal("50000.00")

    def test_negative_taxable_adjustment_floors_paye_at_zero(
        self, service: TaskRunService
    ):
        """D-21: monthly PAYE is floored at 0; R-51 net can go negative"""
        employee_id = uuid7()
        _set_adjustments(service, 
            [
                _adjustment(
                    employee_id,
                    "600000.00",
                    AdjustmentComponent.OTHER_ALLOWANCE,
                    AdjustmentType.DECREMENT,
                )
            ]
        )

        _full_month(service, employee_id)
        slip = _one_slip(service)

        assert _money(slip["gross"]) == Decimal("0.00")
        assert _money(slip["employee_pension"]) == Decimal("40000.00")
        assert _money(slip["monthly_paye"]) == Decimal("0.00")
        assert _money(slip["net_pay"]) == Decimal("-40000.00")

    def test_negative_pensionable_adjustment_floors_pensionable_at_zero(
        self, service: TaskRunService
    ):
        """D-21: pensionable pay is floored at 0"""
        employee_id = uuid7()
        _set_adjustments(service, 
            [
                _adjustment(
                    employee_id,
                    "600000.00",
                    AdjustmentComponent.BASIC,
                    AdjustmentType.DECREMENT,
                )
            ]
        )

        _full_month(service, employee_id)
        slip = _one_slip(service)

        assert _money(slip["pensionable_pay"]) == Decimal("0.00")
        assert _money(slip["employee_pension"]) == Decimal("0.00")
        assert _money(slip["employer_pension"]) == Decimal("0.00")
        assert _money(slip["monthly_paye"]) == Decimal("0.00")

    def test_adjustments_apply_only_to_their_employee(self, service: TaskRunService):
        adjusted, other = uuid7(), uuid7()
        _set_adjustments(service, 
            [_adjustment(adjusted, "100000.00", AdjustmentComponent.BASIC)]
        )

        _full_month(service, other)
        slip = _one_slip(service)

        assert _money(slip["gross"]) == Decimal("600000.00")
        assert _money(slip["net_pay"]) == Decimal("475733.33")
        assert _money(slip["adjustments_total"]) == Decimal("0.00")

    def test_split_month_adjustment_attaches_to_latest_segment(
        self, service: TaskRunService
    ):
        """Example 4 pay with a basic adjustment: D-16, D-20"""
        employee_id = uuid7()
        joined = _pay(date(2026, 7, 1), version=1)
        raised = _pay(date(2026, 7, 16), version=2, basic=Decimal("360000.00"))
        _set_adjustments(service, 
            [_adjustment(employee_id, "100000.00", AdjustmentComponent.BASIC)]
        )

        service.calculate_run(
            employee_id,
            {
                raised.version: {"pay": raised, "days_paid": 16},
                joined.version: {"pay": joined, "days_paid": 15},
            },
            _statutory_rule(),
            31,
        )

        slip = _one_slip(service)
        latest, first = service._segments

        assert _money(first["gross"]) == Decimal("290322.59")
        assert _money(latest["gross"]) == Decimal("440645.15")
        assert _money(slip["gross"]) == Decimal("730967.74")
        assert _money(slip["adjustments_total"]) == Decimal("100000.00")
        assert first["one_off_tax"] is None
        assert latest["one_off_tax"] is not None


class TestOneOffValues:
    """R-11, D-03, R-46, R-50. Base: Example 1 employee, period 2026-05."""

    def test_bonus_and_reimbursement_together(self, service: TaskRunService):
        employee_id = uuid7()
        _set_one_offs(service, 
            [_one_off(employee_id, bonus="500000.00", reimbursement="20000.00")]
        )

        _full_month(service, employee_id)
        slip = _one_slip(service)

        assert _money(slip["gross"]) == Decimal("1100000.00")
        assert _money(slip["bonus"]) == Decimal("500000.00")
        assert _money(slip["reimbursement"]) == Decimal("20000.00")
        assert _money(slip["employee_pension"]) == Decimal("40000.00")
        assert _money(slip["monthly_paye"]) == Decimal("180266.67")
        assert _money(slip["net_pay"]) == Decimal("899733.33")

    def test_one_off_values_apply_only_to_their_employee(self, service: TaskRunService):
        with_bonus, without = uuid7(), uuid7()
        _set_one_offs(service, [_one_off(with_bonus, bonus="500000.00")])

        _full_month(service, without)
        slip = _one_slip(service)

        assert _money(slip["gross"]) == Decimal("600000.00")
        assert _money(slip["monthly_paye"]) == Decimal("84266.67")
        assert _money(slip["net_pay"]) == Decimal("475733.33")

    def test_bonus_with_taxable_adjustment_share_difference_method(
        self, service: TaskRunService
    ):
        """Step 3/7 of calculation order: bonus and taxable adjustments join"""
        employee_id = uuid7()
        _set_one_offs(service, [_one_off(employee_id, bonus="500000.00")])
        _set_adjustments(service, 
            [_adjustment(employee_id, "100000.00", AdjustmentComponent.BASIC)]
        )

        _full_month(service, employee_id)
        slip = _one_slip(service)
        segment = service._segments[0]

        assert _money(slip["gross"]) == Decimal("1200000.00")
        assert _money(slip["pensionable_pay"]) == Decimal("600000.00")
        assert _money(slip["employee_pension"]) == Decimal("48000.00")
        assert _money(slip["employer_pension"]) == Decimal("60000.00")
        assert _money(slip["monthly_paye"]) == Decimal("199466.67")
        assert _money(slip["net_pay"]) == Decimal("952533.33")

        assert _money(segment["annual_gross"]) == Decimal("7800000.00")
        assert _money(segment["relief"]) == Decimal("1760000.00")
        assert _money(segment["annual_taxable_with_one_off"]) == Decimal("5560000.00")
        assert _money(segment["one_off_tax"]) == Decimal("115200.00")

    def test_split_month_bonus_applies_once_on_latest_segment(
        self, service: TaskRunService
    ):
        """Example 4 pay with a bonus: D-16, R-46"""
        employee_id = uuid7()
        joined = _pay(date(2026, 7, 1), version=1)
        raised = _pay(date(2026, 7, 16), version=2, basic=Decimal("360000.00"))
        _set_one_offs(service, [_one_off(employee_id, bonus="500000.00")])

        service.calculate_run(
            employee_id,
            {
                raised.version: {"pay": raised, "days_paid": 16},
                joined.version: {"pay": joined, "days_paid": 15},
            },
            _statutory_rule(),
            31,
        )

        slip = _one_slip(service)
        latest, first = service._segments

        assert _money(slip["gross"]) == Decimal("1130967.74")
        assert _money(slip["bonus"]) == Decimal("500000.00")
        assert first["one_off_tax"] is None
        assert _money(latest["one_off_tax"]) > Decimal("0.00")

    def test_start_run_scopes_run_values_per_employee(
        self, service: TaskRunService, run_repo: MagicMock
    ):
        adjusted = _employee([_pay(date(2025, 1, 1))], [_period(date(2025, 1, 6))])
        plain = _employee([_pay(date(2025, 1, 1))], [_period(date(2025, 1, 6))])
        run = SimpleNamespace(
            period=date(2026, 5, 1),
            run_status=PayrollRunStatus.DRAFT,
            computation_status=ComputationStatus.CALCULATING,
            started_at=None,
            ended_at=None,
            updated_at=None,
        )

        run_repo.sync_get_run_with_details.return_value = [
            (
                run,
                _statutory_rule(),
                _adjustment_map(
                    [_adjustment(adjusted.id, "100000.00", AdjustmentComponent.BASIC)]
                ),
                _one_off_map(
                    [_one_off(adjusted.id, bonus="500000.00", reimbursement="20000.00")]
                ),
            )
        ]
        employee_service = MagicMock()
        employee_service.get_organization_employees.return_value = [adjusted, plain]
        payslip_service, segment_service = MagicMock(), MagicMock()

        service.start_run(payslip_service, employee_service, segment_service)

        payslips = {
            p["employee_id"]: p
            for p in payslip_service.create_payslips.call_args.args[0]
        }
        adjusted_slip = payslips[str(adjusted.id)]
        plain_slip = payslips[str(plain.id)]

        assert _money(adjusted_slip["gross"]) == Decimal("1200000.00")
        assert _money(adjusted_slip["net_pay"]) == Decimal("972533.33")
        assert _money(adjusted_slip["adjustments_total"]) == Decimal("100000.00")

        assert _money(plain_slip["gross"]) == Decimal("600000.00")
        assert _money(plain_slip["net_pay"]) == Decimal("475733.33")
        assert plain_slip["bonus"] in (None, "0.00", "0")


class TestStartRun:
    def _run(self) -> SimpleNamespace:
        return SimpleNamespace(
            period=date(2026, 5, 1),
            run_status=PayrollRunStatus.DRAFT,
            computation_status=ComputationStatus.CALCULATING,
            started_at=None,
            ended_at=None,
            updated_at=None,
        )

    def test_start_run_creates_payslips_and_marks_calculated(
        self, service: TaskRunService, run_repo: MagicMock
    ):
        run = self._run()
        employee = _employee([_pay(date(2025, 1, 1))], [_period(date(2025, 1, 6))])

        run_repo.sync_get_run_with_details.return_value = [
            (run, _statutory_rule(), {}, {})
        ]
        employee_service = MagicMock()
        employee_service.get_organization_employees.return_value = [employee]
        payslip_service, segment_service = MagicMock(), MagicMock()

        service.start_run(payslip_service, employee_service, segment_service)

        run_repo.set_org_id_sync.assert_called_once_with(service._org_id)
        run_repo.sync_get_run_with_details.assert_called_once_with(
            id=service._run_id,
            organization_id=service._org_id,
            run_status=PayrollRunStatus.DRAFT,
            computation_status=ComputationStatus.CALCULATING,
        )

        payslips = payslip_service.create_payslips.call_args.args[0]
        segments = segment_service.create_payslip_segments.call_args.args[0]

        assert len(payslips) == 1
        assert len(segments) == 1
        assert payslips[0]["employee_id"] == str(employee.id)
        assert _money(payslips[0]["net_pay"]) == Decimal("475733.33")

        assert run.computation_status == ComputationStatus.CALCULATED
        assert run.started_at is not None
        assert run.ended_at is not None
        assert run.ended_at >= run.started_at

        assert service._total_gross == Decimal("600000.00")
        assert service._total_paye == Decimal("84266.67")
        assert service._total_net == Decimal("475733.33")

    def test_start_run_with_multiple_employees(
        self, service: TaskRunService, run_repo: MagicMock
    ):
        run = self._run()
        employees = [
            _employee([_pay(date(2025, 1, 1))], [_period(date(2025, 1, 6))])
            for _ in range(3)
        ]

        run_repo.sync_get_run_with_details.return_value = [
            (run, _statutory_rule(), {}, {})
        ]
        employee_service = MagicMock()
        employee_service.get_organization_employees.return_value = employees
        payslip_service, segment_service = MagicMock(), MagicMock()

        service.start_run(payslip_service, employee_service, segment_service)

        payslips = payslip_service.create_payslips.call_args.args[0]

        assert {p["employee_id"] for p in payslips} == {str(e.id) for e in employees}
        assert service._total_payslips == 3
        assert service._total_gross == Decimal("1800000.00")

    def test_start_run_skips_when_run_is_not_calculating(
        self, service: TaskRunService, run_repo: MagicMock
    ):
        run_repo.sync_get_run_with_details.return_value = []
        employee_service = MagicMock()
        payslip_service, segment_service = MagicMock(), MagicMock()

        service.start_run(payslip_service, employee_service, segment_service)

        employee_service.get_organization_employees.assert_not_called()
        payslip_service.create_payslips.assert_not_called()
        segment_service.create_payslip_segments.assert_not_called()

    def test_start_run_reraises_errors(
        self, service: TaskRunService, run_repo: MagicMock
    ):
        run_repo.sync_get_run_with_details.side_effect = RuntimeError("db down")
        payslip_service, segment_service = MagicMock(), MagicMock()

        with pytest.raises(RuntimeError):
            service.start_run(payslip_service, MagicMock(), segment_service)

        payslip_service.create_payslips.assert_not_called()


class TestGetRun:
    def test_get_run_delegates_to_repo(
        self, service: TaskRunService, run_repo: MagicMock
    ):
        run_repo.get_run.return_value = sentinel = object()

        result = service.get_run()

        assert result is sentinel
        run_repo.get_run.assert_called_once_with(
            id=service._run_id, organization_id=service._org_id
        )
