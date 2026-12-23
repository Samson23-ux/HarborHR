from collections.abc import Sequence
from uuid import UUID

import sentry_sdk
import sentry_sdk.logger as sentry_logger

from app.api.models.run_log import RunStateLog
from app.api.repo.adjustment import AdjustmentLogRepository
from app.api.repo.employee import EmployeeLogRepository
from app.api.repo.run_log import RunStateLogRepository, RunValueLogRepository
from app.api.schemas.log import (
    AdjustmentLogInDb,
    EmployeeLogInDb,
    RunStateLogInDb,
    RunValueLogInDb,
)
from app.core.exceptions import ServerError


class EmployeeLogService:
    def __init__(self, repo: EmployeeLogRepository):
        self._repo = repo

    def employee_log(self, data: dict):
        try:
            log: EmployeeLogInDb = EmployeeLogInDb.model_validate(data)

            self._repo.set_org_id_sync(log.organization_id)
            self._repo.sync_add(entity=log)
            self._repo.sync_session.commit()
        except Exception as exc:
            self._repo.sync_session.rollback()

            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while saving employee log to db",
                details={"org_id": data["organization_id"], "reason": data["reason"]},
            )
            raise ServerError() from exc


class AdjustmentLogService:
    def __init__(self, repo: AdjustmentLogRepository):
        self._repo = repo

    def adjustment_log(self, data: dict):
        try:
            log: AdjustmentLogInDb = AdjustmentLogInDb.model_validate(data)

            self._repo.set_org_id_sync(log.organization_id)
            self._repo.sync_add(entity=log)
            self._repo.sync_session.commit()
        except Exception as exc:
            self._repo.sync_session.rollback()

            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while saving adjustment log to db",
                details={"org_id": data["organization_id"], "reason": data["reason"]},
            )
            raise ServerError() from exc


class RunValueLogService:
    def __init__(self, repo: RunValueLogRepository):
        self._repo = repo

    @staticmethod
    def _prepare(data: list[dict] | dict) -> list[dict]:
        if isinstance(data, list):
            return [
                RunValueLogInDb.model_validate(item).model_dump() for item in data
            ]

        if "values" not in data:
            return [RunValueLogInDb.model_validate(data).model_dump()]

        reason = data["reason"]
        return [
            RunValueLogInDb(
                reason=f"{reason} for employee {value['employee_id']}",
                organization_id=value["organization_id"],
                created_by=value["created_by"],
                payroll_run_id=value["payroll_run_id"],
                employee_id=value.get("employee_id"),
                current_values={
                    "bonus": value["bonus"],
                    "reimbursement": value["reimbursement"],
                },
            ).model_dump()
            for value in data["values"]
        ]

    def run_value_log(self, data: list[dict] | dict):
        logs: list[dict] = []

        try:
            logs = self._prepare(data)

            if not logs:
                return

            self._repo.set_org_id_sync(logs[0]["organization_id"])
            self._repo.insert_value_log(logs)
            self._repo.sync_session.commit()
        except Exception as exc:
            self._repo.sync_session.rollback()

            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while saving run value logs to db",
                details={
                    "org_id": logs[0]["organization_id"] if logs else None,
                    "reason": logs[0]["reason"] if logs else None,
                    "count": len(logs),
                },
            )
            raise ServerError() from exc


class RunStateLogService:
    def __init__(self, repo: RunStateLogRepository):
        self._repo = repo

    def run_state_log(self, data: dict):
        try:
            log: RunStateLogInDb = RunStateLogInDb.model_validate(data)

            self._repo.set_org_id_sync(log.organization_id)
            self._repo.sync_add(entity=log)
            self._repo.sync_session.commit()
        except Exception as exc:
            self._repo.sync_session.rollback()

            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while saving run state log to db",
                details={"org_id": data["organization_id"], "reason": data["reason"]},
            )
            raise ServerError() from exc

    async def get_state_logs(self, last_event_id: UUID, **filters) -> Sequence[RunStateLog]:
        await self._repo.set_org_id_async(filters.get("organization_id"))
        return await self._repo.get_run_state_logs(last_event_id, **filters)
