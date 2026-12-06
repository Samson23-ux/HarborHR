from app.api.repo.adjustment import AdjustmentRepository


class AdjustmentService:
    def __init__(self, adjustment_repo: AdjustmentRepository):
        self._adjustment_repo = adjustment_repo
