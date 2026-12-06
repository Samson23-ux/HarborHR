from collections.abc import Sequence
from uuid import UUID

from app.api.repo.payslip import PayslipRepository
from app.api.schemas.payslip import PayslipListQuery


class PayslipService:
    def __init__(self, payslip_repo: PayslipRepository):
        self._payslip_repo = payslip_repo

    async def get_negative_net_pay(self, **filters) -> Sequence[UUID]:
        return await self._payslip_repo.get_negative_net_pay(**filters)

    async def get_payslips(self, list_query: PayslipListQuery, **filters) -> dict:
        return await self._payslip_repo.get_payslips(list_query, **filters)
