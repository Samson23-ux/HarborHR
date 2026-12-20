from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator

from app.api.schemas.pagination import ListQuery

SORT_FIELDS = Literal["created_at", "-created_at", "effective_from", "-effective_from"]

TaxRate = Annotated[Decimal, Field(ge=0, le=100, decimal_places=2)]
BandAmount = Annotated[Decimal, Field(gt=0, max_digits=14, decimal_places=2)]

# {rate_percent: band_amount}, e.g. {"7": "300000.00", "11": "300000.00"}
TaxBands = Annotated[dict[TaxRate, BandAmount], Field(min_length=1)]


class StatutoryRuleBase(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, from_attributes=True)

    relief: Decimal = Field(..., gt=0, max_digits=14, decimal_places=2)
    relief_percentage: Decimal = Field(..., gt=0, max_digits=3, decimal_places=1)
    employee_pension_rate: Decimal = Field(..., max_digits=3, decimal_places=1)
    employer_pension_rate: Decimal = Field(..., max_digits=3, decimal_places=1)
    tax_bands: TaxBands

    @field_serializer("tax_bands")
    def serialize_tax_bands(self, v: dict[Decimal, Decimal]) -> dict[str, str]:
        # jsonb needs string keys; string values keep exact decimals
        return {str(rate): str(amount) for rate, amount in v.items()}

class StatutoryRuleEffectiveFrom(StatutoryRuleBase):
    effective_from: date

    @field_validator("effective_from", mode="after")
    @classmethod
    def validate_effective_from(cls, v: date):
        if v < date.today():
            raise ValueError("effective_from cannot be before today")
        return v


class StatutoryRuleListQuery(ListQuery):
    sort: SORT_FIELDS = "-created_at"


class StatutoryRuleCreate(StatutoryRuleEffectiveFrom):
    pass


class StatutoryRuleInDB(StatutoryRuleCreate):
    created_by: UUID


class StatutoryRuleResponse(StatutoryRuleBase):
    id: UUID
    version: int
    created_by: UUID
    effective_from: date
    created_at: datetime
