from collections.abc import Sequence
from uuid import UUID

from app.api.repo.payslip import PayslipRepository, PayslipSegmentRepository
from app.api.schemas.payslip import PayslipListQuery


class PayslipService:
    def __init__(self, payslip_repo: PayslipRepository):
        self._payslip_repo = payslip_repo

    async def get_negative_net_pay(self, **filters) -> Sequence[UUID]:
        return await self._payslip_repo.get_negative_net_pay(**filters)

    async def get_payslips(self, list_query: PayslipListQuery, **filters) -> dict:
        return await self._payslip_repo.get_payslips(list_query, **filters)

    def _create_payslips(self, slips: list[dict]):
        self._payslip_repo._create_payslips(slips)


class PayslipSegmentService:
    def __init__(self, segment_repo: PayslipSegmentRepository):
        self._segment_repo = segment_repo

    def _create_payslip_segments(self, segments: list[dict]):
        self._segment_repo._create_payslip_segments(segments)
