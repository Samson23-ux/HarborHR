from decimal import Decimal

from app.core.config import get_settings
from app.core.enum import AdjustmentComponent, AdjustmentType

SETTINGS = get_settings()

TAXABLE_ADJUSTMENT = (
    AdjustmentComponent.BASIC,
    AdjustmentComponent.HOUSING,
    AdjustmentComponent.TRANSPORT,
    AdjustmentComponent.OTHER_ALLOWANCE,
    AdjustmentComponent.BONUS,
)

GROSS_ADJUSTMENT = (
    AdjustmentComponent.BASIC,
    AdjustmentComponent.HOUSING,
    AdjustmentComponent.TRANSPORT,
    AdjustmentComponent.OTHER_ALLOWANCE,
)

PENSIONABLE_ADJUSTMENT = (
    AdjustmentComponent.BASIC,
    AdjustmentComponent.HOUSING,
    AdjustmentComponent.TRANSPORT,
)


class PayCalculation:
    def __init__(
        self,
        basic: Decimal,
        housing: Decimal,
        transport: Decimal,
        other_allowance: Decimal | None,
    ):
        self.basic = basic
        self.housing = housing
        self.transport = transport
        self.other_allowance = other_allowance if other_allowance else Decimal("0.00")

    def _prorate(self, days_paid: int, calendar_days: int):
        pay_days = Decimal(str(days_paid / calendar_days))

        return {
            "basic": (self.basic * pay_days).quantize(
                Decimal(SETTINGS.ROUNDING_PLACES), rounding=SETTINGS.ROUNDING
            ),
            "housing": (self.housing * pay_days).quantize(
                Decimal(SETTINGS.ROUNDING_PLACES), rounding=SETTINGS.ROUNDING
            ),
            "transport": (self.transport * pay_days).quantize(
                Decimal(SETTINGS.ROUNDING_PLACES), rounding=SETTINGS.ROUNDING
            ),
            "other_allowance": (self.other_allowance * pay_days).quantize(
                Decimal(SETTINGS.ROUNDING_PLACES), rounding=SETTINGS.ROUNDING
            ),
        }

    @staticmethod
    def _apply_adjustment(
        base_value: Decimal,
        adjustment_value: Decimal | str,
        adjustment_type: AdjustmentType,
    ):
        # amounts from the run's jsonb aggregate arrive as strings
        adjustment_value = Decimal(adjustment_value)

        if adjustment_type == AdjustmentType.INCREMENT:
            base_value += adjustment_value
        else:
            base_value -= adjustment_value

        return base_value

    def calculate_gross(
        self,
        days_paid: int,
        calendar_days: int,
        bonus: Decimal | None = None,
        adjustments: list[dict] | None = None,
    ) -> tuple[Decimal]:
        prorated_pay: dict = self._prorate(days_paid, calendar_days)

        bonus_adjustment, adjustments_total = {}, Decimal("0.00")

        if adjustments:
            for adjustment in adjustments:
                adjustments_total = self._apply_adjustment(
                    adjustments_total,
                    adjustment["amount"],
                    adjustment["adjustment_type"],
                )

                if adjustment["component_type"] in GROSS_ADJUSTMENT:
                    base_value = prorated_pay.get(adjustment["component_type"])
                    adjusted_value = self._apply_adjustment(
                        base_value, adjustment["amount"], adjustment["adjustment_type"]
                    )

                    prorated_pay[adjustment["component_type"]] = adjusted_value

                if adjustment["component_type"] == AdjustmentComponent.BONUS:
                    bonus_adjustment = adjustment

        gross: Decimal = (
            prorated_pay["basic"]
            + prorated_pay["housing"]
            + prorated_pay["transport"]
            + prorated_pay["other_allowance"]
        )

        if bonus:
            gross += bonus

        if bonus_adjustment:
            gross = self._apply_adjustment(
                gross, bonus_adjustment["amount"], bonus_adjustment["adjustment_type"]
            )

        return gross.quantize(
            Decimal(SETTINGS.ROUNDING_PLACES), rounding=SETTINGS.ROUNDING
        ), adjustments_total

    def calculate_pensionable_pay(
        self,
        days_paid: int,
        calendar_days: int,
        adjustments: list[dict] | None = None,
    ) -> Decimal:
        prorated_pay: dict = self._prorate(days_paid, calendar_days)

        if adjustments:
            for adjustment in adjustments:
                if adjustment["component_type"] in PENSIONABLE_ADJUSTMENT:
                    base_value = prorated_pay.get(adjustment["component_type"])
                    adjusted_value = self._apply_adjustment(
                        base_value, adjustment["amount"], adjustment["adjustment_type"]
                    )

                    prorated_pay[adjustment["component_type"]] = adjusted_value

        pensionable: Decimal = max(
            (
                prorated_pay["basic"]
                + prorated_pay["housing"]
                + prorated_pay["transport"]
            ),
            Decimal("0.00"),
        )
        return pensionable.quantize(
            Decimal(SETTINGS.ROUNDING_PLACES), rounding=SETTINGS.ROUNDING
        )

    def calculate_pension(
        self, pensionable_pay: Decimal, pension_rate: Decimal
    ) -> Decimal:
        pension: Decimal = (pension_rate / 100) * pensionable_pay
        return pension.quantize(
            Decimal(SETTINGS.ROUNDING_PLACES), rounding=SETTINGS.ROUNDING
        )

    def calculate_annual_gross(
        self,
        bonus: Decimal | None = None,
        adjustments: list[dict] | None = None,
    ) -> Decimal:
        month_gross = self.basic + self.housing + self.transport + self.other_allowance
        annual_gross: Decimal = month_gross * 12

        if adjustments:
            for adjustment in adjustments:
                if adjustment["component_type"] in TAXABLE_ADJUSTMENT:
                    annual_gross = self._apply_adjustment(
                        annual_gross,
                        adjustment["amount"],
                        adjustment["adjustment_type"],
                    )

        if bonus:
            # if adjustment["component_type"] == AdjustmentComponent.BONUS:
            #     bonus = self._apply_adjustment(
            #         bonus, adjustment["amount"], adjustment["adjustment_type"]
            #     )

            annual_gross += bonus

        return annual_gross.quantize(
            Decimal(SETTINGS.ROUNDING_PLACES), rounding=SETTINGS.ROUNDING
        )

    def calculate_relief(
        self, base: Decimal, rate: Decimal, annual_gross: Decimal
    ) -> Decimal:
        relief: Decimal = ((rate / 100) * annual_gross) + base
        return relief.quantize(
            Decimal(SETTINGS.ROUNDING_PLACES), rounding=SETTINGS.ROUNDING
        )

    def calculate_annual_taxable(
        self,
        annual_gross: Decimal,
        employee_pension: Decimal,
        relief: Decimal,
    ) -> Decimal:
        taxable: Decimal = max(
            annual_gross - (employee_pension * 12) - relief, Decimal("0.00")
        )
        return taxable.quantize(
            Decimal(SETTINGS.ROUNDING_PLACES), rounding=SETTINGS.ROUNDING
        )

    def calculate_annual_tax(self, tax_bands: dict, annual_taxable: Decimal):
        tax: Decimal = Decimal("0.00")

        # {rate: band amount}; jsonb returns strings in its own key order, so
        # convert and apply bands from the lowest rate up
        bands = sorted(
            (Decimal(rate), Decimal(value)) for rate, value in tax_bands.items()
        )

        for rate, value in bands:
            if (annual_taxable - value) < Decimal("0.00"):
                tax += (rate / 100) * annual_taxable
                break

            tax += (rate / 100) * value
            annual_taxable -= value

        return tax.quantize(
            Decimal(SETTINGS.ROUNDING_PLACES), rounding=SETTINGS.ROUNDING
        )

    def calculate_paye(self, annual_tax: Decimal, days_paid: int, calendar_days: int):
        paye: Decimal = max(
            (annual_tax * days_paid) / (12 * calendar_days), Decimal("0.00")
        )
        return paye.quantize(
            Decimal(SETTINGS.ROUNDING_PLACES), rounding=SETTINGS.ROUNDING
        )

    def calculate_net(
        self,
        gross: Decimal,
        employee_pension: Decimal,
        paye: Decimal,
        adjustments: list[dict] | None = None,
        reimbursement: Decimal | None = None,
        other_deduction: Decimal | None = None,
    ):
        net: Decimal = gross - employee_pension - paye

        if other_deduction:
            net -= other_deduction

        if reimbursement:
            net += reimbursement

        if adjustments:
            for adjustment in adjustments:
                if adjustment["component_type"] == AdjustmentComponent.REIMBURSEMENT:
                    net = self._apply_adjustment(
                        net, adjustment["amount"], adjustment["adjustment_type"]
                    )

        return net.quantize(
            Decimal(SETTINGS.ROUNDING_PLACES), rounding=SETTINGS.ROUNDING
        )
