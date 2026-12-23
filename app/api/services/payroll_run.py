from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid7
from zoneinfo import ZoneInfo

import sentry_sdk
import sentry_sdk.logger as sentry_logger
from asyncpg.exceptions import ForeignKeyViolationError, LockNotAvailableError
from fastapi import Request
from sqlalchemy.exc import IntegrityError, OperationalError

from app.api.models.idempotency import RequestIdempotencyKey
from app.api.models.payroll_run import PayrollRun
from app.api.models.user import User
from app.api.repo.adjustment import AdjustmentRepository
from app.api.repo.idempotency import (
    RequestIdempotencyKeyRepository as IdempotencyRepository,
)
from app.api.repo.payroll_run import PayrollRunRepository, RunOneOffValueRepository
from app.api.repo.payslip import PayslipRepository
from app.api.repo.redis import RedisRepository
from app.api.repo.run_participant import RunParticipantRepository
from app.api.repo.statutory_rules import StatutoryRuleRepository
from app.api.repo.uow import UnitOfWorkRepository
from app.api.schemas.adjustment import AdjustmentResponse
from app.api.schemas.idempotency import IdempotencyKeyInDb
from app.api.schemas.log import RunStateLogInDb
from app.api.schemas.payroll_run import (
    PayrollRunCreate,
    PayrollRunInDb,
    PayrollRunListQuery,
    PayrollRunRemittance,
    PayrollRunResponse,
    PayrollRunSummary,
    PayrollRunSummaryItem,
    PayrollRunWithDetails,
    RunOneOffValueCreate,
    RunOneOffValueInDb,
    RunOneOffValueResponse,
    RunParticipantInDb,
)
from app.api.schemas.payslip import (
    PayslipListQuery,
    PayslipResponse,
    PayslipResponseWithSegment,
    PayslipSegmentResponse,
)
from app.api.schemas.statutory_rules import StatutoryRuleResponse
from app.api.schemas.user import CachedUser
from app.api.services.adjustment import AdjustmentService
from app.api.services.idempotency import (
    RequestIdempotencyKeyService as IdempotencyService,
)
from app.api.services.payslip import PayslipService
from app.api.services.run_participant import RunParticipantService
from app.api.services.statutory_rules import StatutoryRuleService
from app.core.config import get_settings
from app.core.enum import (
    AppLog,
    ComputationStatus,
    ParticipantAction,
    PayrollRunStatus,
)
from app.core.exceptions import (
    ApproverNotEligibleError,
    IdempotencyKeyReusedError,
    InvalidCursorError,
    NegativeNetPayError,
    NotFoundError,
    PayrollRunLockedError,
    PayrollRunNotCalculatedError,
    PayrollRunPeriodConflictError,
    PayrollRunStatusError,
    PreviousRunOpenError,
    ServerError,
)
from app.core.security import Security
from app.worker.tasks.log import log_event
from app.worker.tasks.run import calculate_run

SECURITY = Security()
SETTINGS = get_settings()
# postgres omits key values from fk errors when the referenced table has rls,
# so the constraint name is the only reliable way to tell which fk failed
EMPLOYEE_FK_CONSTRAINTS = {"one_off_employee_org_fk"}


class PayrollRunService:
    def __init__(
        self,
        payroll_run_repo: PayrollRunRepository,
        redis_repo: RedisRepository,
    ):
        self._uow = None
        self._payroll_run_repo = payroll_run_repo
        self._redis_repo = redis_repo

    def _uow_start_run(self, uow: UnitOfWorkRepository):
        self._uow = uow

        one_off_repo = self._uow.repo(RunOneOffValueRepository)
        statutory_repo = self._uow.repo(StatutoryRuleRepository)
        idempotency_repo = self._uow.repo(IdempotencyRepository)
        participant_repo = self._uow.repo(RunParticipantRepository)

        self._one_off_service = RunOneOffValueService(one_off_repo)
        self._statutory_service = StatutoryRuleService(statutory_repo)
        self._idempotency_service = IdempotencyService(idempotency_repo)
        self._participant_service = RunParticipantService(participant_repo)

    def _uow_state_transition(self, uow: UnitOfWorkRepository):
        self._uow = uow

        idempotency_repo = self._uow.repo(IdempotencyRepository)
        participant_repo = self._uow.repo(RunParticipantRepository)
        adjustment_repo = self._uow.repo(AdjustmentRepository)

        self._idempotency_service = IdempotencyService(idempotency_repo)
        self._participant_service = RunParticipantService(participant_repo)
        self._adjustment_service = AdjustmentService(
            adjustment_repo=adjustment_repo,
        )

    def _uow_submit_run(self, uow: UnitOfWorkRepository):
        self._uow = uow

        payslip_repo = self._uow.repo(PayslipRepository)
        idempotency_repo = self._uow.repo(IdempotencyRepository)
        participant_repo = self._uow.repo(RunParticipantRepository)

        self._payslip_service = PayslipService(payslip_repo)
        self._idempotency_service = IdempotencyService(idempotency_repo)
        self._participant_service = RunParticipantService(participant_repo)

    async def run_payload(self, org_id: UUID, run_id: UUID):
        today = datetime.now(ZoneInfo(SETTINGS.DEFAULT_TIMEZONE)).date()
        return PayrollRunInDb(
            id=run_id,
            organization_id=org_id,
            period=today.replace(day=1),
            statutory_rule_id=(
                await self._statutory_service.get_active_statutory_rule(
                    today.replace(day=1)
                )
            ),
            last_enqueued_at=datetime.now(UTC),
        )

    @staticmethod
    def _one_off_in_db(
        org_id: UUID,
        created_by: UUID,
        run_id: UUID,
        one_off_values: list[RunOneOffValueCreate],
    ) -> list[RunOneOffValueInDb]:
        response = []
        for one_off in one_off_values:
            response.append(
                RunOneOffValueInDb(
                    **one_off.model_dump(mode="json"),
                    organization_id=org_id,
                    payroll_run_id=run_id,
                    created_by=created_by,
                )
            )
        return response

    @staticmethod
    def _participant_payload(
        org_id: UUID, user_id: UUID, run_id: UUID, action: ParticipantAction
    ) -> RunParticipantInDb:
        return RunParticipantInDb(
            organization_id=org_id,
            user_id=user_id,
            payroll_run_id=run_id,
            action=action,
        )

    @staticmethod
    def _log_state(
        org_id: UUID,
        run_id: UUID,
        created_by: UUID,
        reason: str,
        current_value: str,
        previous_value: str | None = None,
    ):
        log: RunStateLogInDb = RunStateLogInDb(
            id=uuid7(),
            reason=reason,
            organization_id=org_id,
            created_by=created_by,
            payroll_run_id=run_id,
            current_value=current_value,
            previous_value=previous_value,
        )

        log_event.apply_async(
            priority=1,
            kwargs={
                "payload": {
                    "event": AppLog.RUN_STATE_LOG,
                    "data": log.model_dump(mode="json"),
                }
            },
        )

    @staticmethod
    def _log_values(one_off_values: list[RunOneOffValueInDb], reason: str):
        log_event.apply_async(
            priority=1,
            kwargs={
                "payload": {
                    "event": AppLog.RUN_VALUE_LOG,
                    "data": {
                        "reason": reason,
                        "values": [
                            value.model_dump(mode="json") for value in one_off_values
                        ],
                    },
                }
            },
        )

    @staticmethod
    def _hash_request(method: str, route: str, body: bytes):
        value = method + "." + "." + route + "." + body.decode()
        return SECURITY.hash_value_256(value, SETTINGS.IDEMPOTENCY_REQUEST_SECRET)

    @staticmethod
    def _fk_violation(exc: IntegrityError, org_id: UUID, action: str):
        cause = exc.orig.__cause__

        if (
            isinstance(cause, ForeignKeyViolationError)
            and getattr(cause, "constraint_name", None) in EMPLOYEE_FK_CONSTRAINTS
        ):
            sentry_logger.warning(
                "Employee not found for one-off value",
                details={"org_id": org_id},
            )
            raise NotFoundError(entity="Employee") from exc

        sentry_sdk.capture_exception(exc)
        sentry_logger.error(
            f"Integrity error occurred while {action} payroll run",
            details={"org_id": org_id},
        )
        raise ServerError() from exc

    @staticmethod
    def _run_locked(exc: OperationalError, org_id: UUID, action: str, msg: str):
        if isinstance(exc.orig.__cause__, LockNotAvailableError):
            sentry_logger.warning(
                f"Payroll run locked by another request while {action}",
                details={"org_id": org_id},
            )
            raise PayrollRunLockedError() from exc

        sentry_sdk.capture_exception(exc)
        sentry_logger.error(
            f"Operational error occurred while {msg}",
            details={"org_id": org_id},
        )
        raise ServerError() from exc

    async def get_runs(
        self,
        curr_user: User | CachedUser,
        list_query: PayrollRunListQuery,
    ) -> tuple[list[PayrollRunResponse], str | None]:
        org_id = curr_user.organization_id
        await self._payroll_run_repo.set_org_id_async(org_id)

        try:
            filters: dict = list_query.model_dump(
                exclude={"limit", "sort", "cursor"}, exclude_none=True
            )
            filters["organization_id"] = org_id

            records: dict = await self._payroll_run_repo.get_runs(list_query, **filters)

            cursor, runs = records.get("cursor"), records.get("data")

            if not runs:
                sentry_logger.warning(
                    "Payroll runs not found",
                    details={"org_id": org_id},
                )
                raise NotFoundError(entity="Payroll runs")

            sentry_logger.info(
                "Payroll runs retrieved",
                details={"org_id": org_id},
            )
            return [PayrollRunResponse.model_validate(run) for run in runs], cursor
        except NotFoundError, InvalidCursorError:
            raise
        except Exception as exc:
            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while retrieving payroll runs",
                details={"org_id": org_id},
            )
            raise ServerError() from exc

    async def get_run(
        self,
        curr_user: User | CachedUser,
        run_id: UUID,
        details: bool | None,
    ) -> PayrollRunResponse | PayrollRunWithDetails:
        org_id = curr_user.organization_id
        await self._payroll_run_repo.set_org_id_async(org_id)

        try:
            if details:
                return await self.get_run_with_details(run_id, curr_user)

            run: PayrollRun | None = await self._payroll_run_repo.get_record(
                id=run_id, organization_id=org_id
            )

            if not run:
                sentry_logger.warning(
                    "Payroll run not found with id {run_id}",
                    run_id=run_id,
                    details={"org_id": org_id},
                )
                raise NotFoundError(entity="Payroll run")

            sentry_logger.info(
                "Payroll run {run_id} retrieved",
                run_id=run_id,
                details={"org_id": org_id},
            )
            return PayrollRunResponse.model_validate(run)
        except NotFoundError:
            raise
        except Exception as exc:
            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while retrieving payroll run {run_id}",
                run_id=run_id,
                details={"org_id": org_id},
            )
            raise ServerError() from exc

    async def get_latest_finalized_run(
        self, curr_user: User | CachedUser
    ) -> PayrollRun | None:
        org_id = curr_user.organization_id
        await self._payroll_run_repo.set_org_id_async(org_id)
        return await self._payroll_run_repo.get_latest_finalized_run(org_id)

    async def get_run_with_details(
        self,
        run_id: UUID,
        curr_user: User | CachedUser,
    ) -> PayrollRunWithDetails:
        org_id = curr_user.organization_id
        await self._payroll_run_repo.set_org_id_async(org_id)

        try:
            db_res = await self._payroll_run_repo.get_run_with_details(
                id=run_id, organization_id=org_id
            )

            if not db_res:
                sentry_logger.warning(
                    "Payroll run not found with id {run_id}",
                    run_id=run_id,
                    details={"org_id": org_id},
                )
                raise NotFoundError("Payroll run")

            row = db_res[0]

            adjustments = [AdjustmentResponse.model_validate(dict(a)) for a in row[2]]

            one_off_values = [
                RunOneOffValueResponse.model_validate(dict(o)) for o in row[3]
            ]

            run_summary = (
                PayrollRunSummary.model_validate(row[0].run_summary)
                if row[0].run_summary
                else {}
            )

            run_with_details = PayrollRunWithDetails(
                **(PayrollRunResponse.model_validate(row[0]).model_dump()),
                run_summary=run_summary,
                statutory_rule=StatutoryRuleResponse.model_validate(row[1]),
                adjustments=adjustments,
                one_off_values=one_off_values,
            )

            sentry_logger.info(
                "Payroll run {run_id} retrieved with details",
                run_id=run_id,
                details={"org_id": org_id},
            )
            return run_with_details
        except NotFoundError:
            raise
        except Exception as exc:
            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while retrieving run with details",
                details={"org_id": org_id},
            )
            raise ServerError() from exc

    async def get_run_summary(
        self, curr_user: User | CachedUser, run_id: UUID
    ) -> PayrollRunSummary:
        org_id = curr_user.organization_id
        await self._payroll_run_repo.set_org_id_async(org_id)

        try:
            run: PayrollRun | None = await self._payroll_run_repo.get_record(
                id=run_id, organization_id=org_id
            )

            if not run or not run.run_summary:
                sentry_logger.warning(
                    "Payroll run summary not found for run {run_id}",
                    run_id=run_id,
                    details={"org_id": org_id},
                )
                raise NotFoundError(entity="Payroll run summary")

            sentry_logger.info(
                "Payroll run summary {run_id} retrieved",
                run_id=run_id,
                details={"org_id": org_id},
            )
            return PayrollRunSummary.model_validate(run.run_summary)
        except NotFoundError:
            raise
        except Exception as exc:
            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while retrieving payroll run summary",
                run_id=run_id,
                details={"org_id": org_id},
            )
            raise ServerError() from exc

    async def get_run_summaries(
        self,
        curr_user: User | CachedUser,
        list_query: PayrollRunListQuery,
    ) -> tuple[list[PayrollRunSummaryItem], str | None]:
        org_id = curr_user.organization_id
        await self._payroll_run_repo.set_org_id_async(org_id)

        try:
            filters: dict = list_query.model_dump(
                exclude={"limit", "sort", "cursor"}, exclude_none=True
            )
            filters["organization_id"] = org_id
            filters["has_summary"] = True
            # cancelled runs are excluded unless the client asks for them
            filters.setdefault("exclude_cancelled", "run_status" not in filters)

            records: dict = await self._payroll_run_repo.get_runs(list_query, **filters)

            cursor, runs = records.get("cursor"), records.get("data")

            if not runs:
                sentry_logger.warning(
                    "Payroll run summaries not found",
                    details={"org_id": org_id},
                )
                raise NotFoundError(entity="Payroll run summaries")

            summaries = []
            for run in runs:
                summary = PayrollRunSummary.model_validate(run.run_summary)
                summaries.append(
                    PayrollRunSummaryItem(
                        **summary.model_dump(),
                        run_id=run.id,
                        period=run.period,
                        run_status=run.run_status,
                    )
                )

            sentry_logger.info(
                "Payroll run summaries retrieved",
                details={"org_id": org_id},
            )
            return summaries, cursor
        except NotFoundError, InvalidCursorError:
            raise
        except Exception as exc:
            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while retrieving payroll run summaries",
                details={"org_id": org_id},
            )
            raise ServerError() from exc

    async def get_run_remittance(
        self, curr_user: User | CachedUser, run_id: UUID
    ) -> PayrollRunRemittance:
        org_id = curr_user.organization_id
        await self._payroll_run_repo.set_org_id_async(org_id)

        try:
            run: PayrollRun | None = await self._payroll_run_repo.get_record(
                id=run_id, organization_id=org_id
            )

            if not run or not run.run_summary:
                sentry_logger.warning(
                    "Payroll run remittance not found for run {run_id}",
                    run_id=run_id,
                    details={"org_id": org_id},
                )
                raise NotFoundError(entity="Payroll run remittance")

            sentry_logger.info(
                "Payroll run remittance {run_id} retrieved",
                run_id=run_id,
                details={"org_id": org_id},
            )
            return self._to_remittance(run)
        except NotFoundError:
            raise
        except Exception as exc:
            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while retrieving payroll run remittance",
                run_id=run_id,
                details={"org_id": org_id},
            )
            raise ServerError() from exc

    async def get_run_remittances(
        self,
        curr_user: User | CachedUser,
        list_query: PayrollRunListQuery,
    ) -> tuple[list[PayrollRunRemittance], str | None]:
        org_id = curr_user.organization_id
        await self._payroll_run_repo.set_org_id_async(org_id)

        try:
            filters: dict = list_query.model_dump(
                exclude={"limit", "sort", "cursor"}, exclude_none=True
            )
            filters["organization_id"] = org_id
            filters["has_summary"] = True
            # cancelled runs are excluded unless the client asks for them
            filters.setdefault("exclude_cancelled", "run_status" not in filters)

            records: dict = await self._payroll_run_repo.get_runs(list_query, **filters)

            cursor, runs = records.get("cursor"), records.get("data")

            if not runs:
                sentry_logger.warning(
                    "Payroll run remittances not found",
                    details={"org_id": org_id},
                )
                raise NotFoundError(entity="Payroll run remittances")

            remittances = [self._to_remittance(run) for run in runs]

            sentry_logger.info(
                "Payroll run remittances retrieved",
                details={"org_id": org_id},
            )
            return remittances, cursor
        except NotFoundError, InvalidCursorError:
            raise
        except Exception as exc:
            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while retrieving payroll run remittances",
                details={"org_id": org_id},
            )
            raise ServerError() from exc

    @staticmethod
    def _to_remittance(run: PayrollRun) -> PayrollRunRemittance:
        summary = PayrollRunSummary.model_validate(run.run_summary)
        total_pension = summary.total_employee_pension + summary.total_employer_pension
        return PayrollRunRemittance(
            run_id=run.id,
            period=run.period,
            run_status=run.run_status,
            statutory_rule_id=run.statutory_rule_id,
            payslip_count=summary.total_payslips,
            total_paye=summary.total_paye,
            total_employee_pension=summary.total_employee_pension,
            total_employer_pension=summary.total_employer_pension,
            total_pension=total_pension,
            total_remittance=total_pension + summary.total_paye,
        )

    async def get_run_payslips(
        self,
        run_id: UUID,
        curr_user: User | CachedUser,
        list_query: PayslipListQuery,
        payslip_service: PayslipService,
    ) -> tuple[PayslipResponseWithSegment, str]:
        org_id = curr_user.organization_id
        await self._payroll_run_repo.set_org_id_async(org_id)

        try:
            res = await payslip_service.get_payslips(
                list_query, organization_id=org_id, payroll_run_id=run_id
            )

            payslips, cursor = res["data"], res["cursor"]

            if not payslips:
                sentry_logger.warning(
                    "Payslips not found for payroll run {run_id}",
                    run_id=run_id,
                    details={"org_id": org_id},
                )
                raise NotFoundError("Payslip")

            payslips_with_segments = []
            for payslip in payslips:
                payslips_with_segments.append(
                    PayslipResponseWithSegment(
                        **(
                            PayslipResponse.model_validate(payslip).model_dump(
                                mode="json"
                            )
                        ),
                        segments=[
                            PayslipSegmentResponse.model_validate(s)
                            for s in payslip.segments or []
                        ],
                    )
                )

            sentry_logger.info(
                "Payslips retrieved for payroll run {run_id}",
                run_id=run_id,
                details={"org_id": org_id},
            )
            return payslips_with_segments, cursor
        except NotFoundError, InvalidCursorError:
            raise
        except Exception as exc:
            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while retrieving run payslips",
                details={"org_id": org_id},
            )
            raise ServerError() from exc

    async def _create_idempotency(
        self,
        org_id: UUID,
        user_id: UUID,
        idempotency_key: str,
        request_hash: str,
        run_id: UUID,
    ) -> RequestIdempotencyKey | None:
        key: IdempotencyKeyInDb = IdempotencyKeyInDb(
            organization_id=org_id,
            user_id=user_id,
            key=idempotency_key,
            request_hash=request_hash,
            resource_id=run_id,
            expires_at=datetime.now(UTC)
            + timedelta(hours=SETTINGS.IDEMPOTENCY_EXPIRES_AT),
        )

        return await self._idempotency_service.create_request_idempotency(key)

    async def _handle_idempotency_conflict(
        self, org_id: UUID, idempotency_key: str, request_hash: str
    ):
        key: (
            RequestIdempotencyKey | None
        ) = await self._idempotency_service.get_idempotency_key(
            organization_id=org_id, key=idempotency_key
        )

        if not key:
            sentry_logger.error(
                "Idempotency key conflict without a stored key",
                details={"org_id": org_id},
            )
            raise ServerError()

        if key.request_hash != request_hash:
            sentry_logger.warning(
                "Idempotency key reused with a different payload",
                details={"org_id": org_id},
            )
            raise IdempotencyKeyReusedError()

        return PayrollRunResponse(**key.response_body)

    async def _update_idempotency(
        self, key: RequestIdempotencyKey, created_run: PayrollRun
    ):
        key.response_status = 202
        key.response_body = PayrollRunResponse.model_validate(created_run).model_dump(
            mode="json"
        )

        await self._idempotency_service.update_idempotency_key(key)

    async def run_idempotency(
        self,
        request: Request,
        org_id: UUID,
        user_id: UUID,
        run_id: UUID,
        idempotency_key: str,
    ) -> RequestIdempotencyKey | PayrollRunResponse:
        request_hash: str = self._hash_request(
            request.method,
            request.scope["route"].path,
            await request.body(),
        )

        key: RequestIdempotencyKey | None = await self._create_idempotency(
            org_id, user_id, idempotency_key, request_hash, run_id
        )

        if not key:
            return await self._handle_idempotency_conflict(
                org_id, idempotency_key, request_hash
            )

        return key

    async def start_run(
        self,
        request: Request,
        curr_user: User | CachedUser,
        uow: UnitOfWorkRepository,
        run_create: PayrollRunCreate,
        idempotency_key: str,
    ) -> PayrollRunResponse:
        self._uow_start_run(uow)

        user_id = curr_user.id
        org_id = curr_user.organization_id

        try:
            run_id = uuid7()
            await self._payroll_run_repo.set_org_id_async(org_id)

            idempotency_response: (
                RequestIdempotencyKey | PayrollRunResponse
            ) = await self.run_idempotency(
                request, org_id, user_id, run_id, idempotency_key
            )

            if isinstance(idempotency_response, PayrollRunResponse):
                sentry_logger.info(
                    "Replayed stored response for start payroll run request",
                    details={"org_id": org_id},
                )
                return idempotency_response

            open_run: UUID | None = await self._payroll_run_repo.get_open_run(
                organization_id=org_id
            )

            if open_run:
                sentry_logger.warning(
                    "Previous payroll run is still open",
                    details={"org_id": org_id, "run_id": str(open_run)},
                )
                raise PreviousRunOpenError(open_run)

            run_in_db = await self.run_payload(org_id, run_id)
            created_run: PayrollRun | None = await self._payroll_run_repo.create_run(
                run_in_db
            )

            if not created_run:
                sentry_logger.warning(
                    "Payroll run already exists for the period",
                    details={"org_id": org_id, "period": str(run_in_db.period)},
                )
                raise PayrollRunPeriodConflictError()

            one_off_values = (
                self._one_off_in_db(
                    org_id, user_id, run_id, run_create.employees_one_off_value
                )
                if run_create.employees_one_off_value
                else []
            )

            if one_off_values:
                await self._one_off_service.create_one_off(one_off_values)

            await self._participant_service.create_participant(
                self._participant_payload(
                    org_id, user_id, run_id, ParticipantAction.STARTED
                )
            )

            await self._update_idempotency(idempotency_response, created_run)

            await self._uow.commit()

            self._log_state(
                org_id,
                run_id,
                user_id,
                f"Payroll run started for period {run_in_db.period}",
                current_value=PayrollRunStatus.DRAFT,
            )

            if one_off_values:
                self._log_values(
                    one_off_values,
                    "One-off value entered on run start",
                )

            calculate_run.apply_async(
                priority=7,
                kwargs={
                    "run_id": str(run_id),
                    "org_id": str(org_id),
                },
            )

            sentry_logger.info(
                "Payroll run {run_id} started for period {period}",
                run_id=run_id,
                period=str(run_in_db.period),
                details={"org_id": org_id},
            )
            return PayrollRunResponse.model_validate(created_run)
        except IntegrityError as exc:
            await self._uow.rollback()
            self._fk_violation(exc, org_id, "starting")
        except (
            PreviousRunOpenError,
            PayrollRunPeriodConflictError,
            IdempotencyKeyReusedError,
        ):
            await self._uow.rollback()
            raise
        except Exception as exc:
            await self._uow.rollback()

            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while starting payroll run",
                details={"org_id": org_id},
            )
            raise ServerError() from exc

    async def recalculate_run(
        self,
        request: Request,
        curr_user: User | CachedUser,
        uow: UnitOfWorkRepository,
        run_id: UUID,
        run_create: PayrollRunCreate,
        idempotency_key: str,
    ) -> PayrollRunResponse:
        self._uow_start_run(uow)

        user_id = curr_user.id
        org_id = curr_user.organization_id

        await self._payroll_run_repo.set_org_id_async(org_id)

        try:
            idempotency_response: (
                RequestIdempotencyKey | PayrollRunResponse
            ) = await self.run_idempotency(
                request, org_id, user_id, run_id, idempotency_key
            )

            if isinstance(idempotency_response, PayrollRunResponse):
                sentry_logger.info(
                    "Replayed stored response for recalculate payroll run {run_id}",
                    run_id=run_id,
                    details={"org_id": org_id},
                )
                return idempotency_response

            run: PayrollRun | None = await self._payroll_run_repo.select_run_with_lock(
                id=run_id,
                organization_id=org_id,
            )

            if not run:
                sentry_logger.warning(
                    "Payroll run not found with id {run_id}",
                    run_id=run_id,
                    details={"org_id": org_id},
                )
                raise NotFoundError("Payroll run")

            if run.run_status != PayrollRunStatus.DRAFT:
                sentry_logger.warning(
                    "Payroll run {run_id} cannot be recalculated in status {status}",
                    run_id=run_id,
                    status=run.run_status,
                    details={"org_id": org_id},
                )
                raise PayrollRunStatusError(run.run_status, PayrollRunStatus.DRAFT)

            run.statutory_rule_id = (
                await self._statutory_service.get_active_statutory_rule(
                    datetime(
                        run.period.year,
                        run.period.month,
                        run.period.day,
                        tzinfo=ZoneInfo(SETTINGS.DEFAULT_TIMEZONE),
                    )
                )
            )
            run.computation_status = ComputationStatus.CALCULATING
            run.last_enqueued_at = datetime.now(UTC)
            run.updated_at = datetime.now(UTC)

            run = self._payroll_run_repo.add(model=run)

            one_off_values = (
                self._one_off_in_db(
                    org_id, user_id, run_id, run_create.employees_one_off_value
                )
                if run_create.employees_one_off_value
                else []
            )

            # the recalculation body is the full set of one-offs for the run, so the
            # previous set is replaced, and an empty body clears it
            await self._one_off_service.delete_run_one_off(run_id, org_id)
            if one_off_values:
                await self._one_off_service.create_one_off(one_off_values)

            await self._participant_service.create_participant(
                self._participant_payload(
                    org_id, user_id, run_id, ParticipantAction.RECALCULATED
                )
            )

            await self._update_idempotency(idempotency_response, run)

            await self._uow.commit()

            self._log_state(
                org_id,
                run_id,
                user_id,
                f"Payroll run recalculated for period {run.period}",
                previous_value=PayrollRunStatus.DRAFT,
                current_value=PayrollRunStatus.DRAFT,
            )

            if one_off_values:
                self._log_values(
                    one_off_values,
                    "One-off value entered on recalculation",
                )

            calculate_run.apply_async(
                priority=7,
                kwargs={
                    "run_id": str(run_id),
                    "org_id": str(org_id),
                },
            )

            sentry_logger.info(
                "Payroll run {run_id} recalculation requested for period {period}",
                run_id=run_id,
                period=str(run.period),
                details={"org_id": org_id},
            )
            return PayrollRunResponse.model_validate(run)
        except OperationalError as exc:
            await self._uow.rollback()
            self._run_locked(exc, org_id, "recalculating", "recalculating payroll run")
        except IntegrityError as exc:
            await self._uow.rollback()
            self._fk_violation(exc, org_id, "recalculating")
        except (
            IdempotencyKeyReusedError,
            NotFoundError,
            PayrollRunStatusError,
        ):
            await self._uow.rollback()
            raise
        except Exception as exc:
            await self._uow.rollback()

            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while recalculating payroll run",
                details={"org_id": org_id},
            )
            raise ServerError() from exc

    async def send_back_to_draft(
        self,
        request: Request,
        run_id: UUID,
        curr_user: User | CachedUser,
        reason: str,
        idempotency_key: str,
        uow: UnitOfWorkRepository,
    ) -> PayrollRunResponse:
        self._uow_state_transition(uow)

        user_id = curr_user.id
        org_id = curr_user.organization_id

        await self._payroll_run_repo.set_org_id_async(org_id)

        try:
            idempotency_response: (
                RequestIdempotencyKey | PayrollRunResponse
            ) = await self.run_idempotency(
                request, org_id, user_id, run_id, idempotency_key
            )

            if isinstance(idempotency_response, PayrollRunResponse):
                sentry_logger.info(
                    "Replayed stored response for send back payroll run {run_id}",
                    run_id=run_id,
                    details={"org_id": org_id},
                )
                return idempotency_response

            run: PayrollRun | None = await self._payroll_run_repo.select_run_with_lock(
                id=run_id,
                organization_id=org_id,
            )

            if not run:
                sentry_logger.warning(
                    "Payroll run not found with id {run_id}",
                    run_id=run_id,
                    details={"org_id": org_id},
                )
                raise NotFoundError("Payroll run")

            if run.run_status != PayrollRunStatus.IN_REVIEW:
                sentry_logger.warning(
                    "Payroll run {run_id} cannot be sent back to draft "
                    "in status {status}",
                    run_id=run_id,
                    status=run.run_status,
                    details={"org_id": org_id},
                )
                raise PayrollRunStatusError(run.run_status, PayrollRunStatus.IN_REVIEW)

            run.run_status = PayrollRunStatus.DRAFT
            run.updated_at = datetime.now(UTC)

            run = self._payroll_run_repo.add(model=run)

            await self._participant_service.create_participant(
                self._participant_payload(
                    org_id, user_id, run_id, ParticipantAction.SENT_BACK
                )
            )

            await self._update_idempotency(idempotency_response, run)

            await self._uow.commit()

            self._log_state(
                org_id,
                run_id,
                user_id,
                reason,
                previous_value=PayrollRunStatus.IN_REVIEW,
                current_value=PayrollRunStatus.DRAFT,
            )

            sentry_logger.info(
                "Payroll run {run_id} sent back to draft",
                run_id=run_id,
                details={"org_id": org_id},
            )
            return PayrollRunResponse.model_validate(run)
        except (
            IdempotencyKeyReusedError,
            NotFoundError,
            PayrollRunStatusError,
        ):
            await self._uow.rollback()
            raise
        except OperationalError as exc:
            await self._uow.rollback()
            self._run_locked(
                exc, org_id, "sending back", "sending back payroll run to draft"
            )
        except Exception as exc:
            await self._uow.rollback()

            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while sending back payroll run to draft",
                details={"org_id": org_id},
            )
            raise ServerError() from exc

    async def cancel_run(
        self,
        request: Request,
        run_id: UUID,
        curr_user: User | CachedUser,
        idempotency_key: str,
        uow: UnitOfWorkRepository,
    ) -> PayrollRunResponse:
        self._uow_state_transition(uow)

        user_id = curr_user.id
        org_id = curr_user.organization_id

        await self._payroll_run_repo.set_org_id_async(org_id)

        try:
            idempotency_response: (
                RequestIdempotencyKey | PayrollRunResponse
            ) = await self.run_idempotency(
                request, org_id, user_id, run_id, idempotency_key
            )

            if isinstance(idempotency_response, PayrollRunResponse):
                sentry_logger.info(
                    "Replayed stored response for cancel payroll run {run_id}",
                    run_id=run_id,
                    details={"org_id": org_id},
                )
                return idempotency_response

            run: PayrollRun | None = await self._payroll_run_repo.select_run_with_lock(
                id=run_id,
                organization_id=org_id,
            )

            if not run:
                sentry_logger.warning(
                    "Payroll run not found with id {run_id}",
                    run_id=run_id,
                    details={"org_id": org_id},
                )
                raise NotFoundError("Payroll run")

            if run.run_status != PayrollRunStatus.DRAFT:
                sentry_logger.warning(
                    "Payroll run {run_id} cannot be cancelled in status {status}",
                    run_id=run_id,
                    status=run.run_status,
                    details={"org_id": org_id},
                )
                raise PayrollRunStatusError(run.run_status, PayrollRunStatus.DRAFT)

            run.run_status = PayrollRunStatus.CANCELLED
            run.updated_at = datetime.now(UTC)

            run = self._payroll_run_repo.add(model=run)

            await self._participant_service.create_participant(
                self._participant_payload(
                    org_id, user_id, run_id, ParticipantAction.CANCELLED
                )
            )

            await self._update_idempotency(idempotency_response, run)

            await self._uow.commit()

            self._log_state(
                org_id,
                run_id,
                user_id,
                f"Payroll run cancelled for period {run.period}",
                previous_value=PayrollRunStatus.DRAFT,
                current_value=PayrollRunStatus.CANCELLED,
            )

            sentry_logger.info(
                "Payroll run {run_id} cancelled",
                run_id=run_id,
                details={"org_id": org_id},
            )
            return PayrollRunResponse.model_validate(run)
        except (
            IdempotencyKeyReusedError,
            NotFoundError,
            PayrollRunStatusError,
        ):
            await self._uow.rollback()
            raise
        except OperationalError as exc:
            await self._uow.rollback()
            self._run_locked(exc, org_id, "cancelling", "cancelling payroll run")
        except Exception as exc:
            await self._uow.rollback()

            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while cancelling payroll run",
                details={"org_id": org_id},
            )
            raise ServerError() from exc

    async def submit_run(
        self,
        request: Request,
        run_id: UUID,
        curr_user: User | CachedUser,
        idempotency_key: str,
        uow: UnitOfWorkRepository,
    ) -> PayrollRunResponse:
        self._uow_submit_run(uow)

        user_id = curr_user.id
        org_id = curr_user.organization_id

        await self._payroll_run_repo.set_org_id_async(org_id)

        try:
            idempotency_response: (
                RequestIdempotencyKey | PayrollRunResponse
            ) = await self.run_idempotency(
                request, org_id, user_id, run_id, idempotency_key
            )

            if isinstance(idempotency_response, PayrollRunResponse):
                sentry_logger.info(
                    "Replayed stored response for submit payroll run {run_id}",
                    run_id=run_id,
                    details={"org_id": org_id},
                )
                return idempotency_response

            run: PayrollRun | None = await self._payroll_run_repo.select_run_with_lock(
                id=run_id,
                organization_id=org_id,
            )

            if not run:
                sentry_logger.warning(
                    "Payroll run not found with id {run_id}",
                    run_id=run_id,
                    details={"org_id": org_id},
                )
                raise NotFoundError("Payroll run")

            if run.run_status != PayrollRunStatus.DRAFT:
                sentry_logger.warning(
                    "Payroll run {run_id} cannot be submitted in status {status}",
                    run_id=run_id,
                    status=run.run_status,
                    details={"org_id": org_id},
                )
                raise PayrollRunStatusError(run.run_status, PayrollRunStatus.DRAFT)

            if run.computation_status != ComputationStatus.CALCULATED:
                sentry_logger.warning(
                    "Payroll run {run_id} cannot be submitted while computation "
                    "status is {computation_status}",
                    run_id=run_id,
                    computation_status=run.computation_status,
                    details={"org_id": org_id},
                )
                raise PayrollRunNotCalculatedError(run.computation_status)

            negative_net_pay = await self._payslip_service.get_negative_net_pay(
                organization_id=org_id, payroll_run_id=run_id
            )

            if len(negative_net_pay) > 0:
                sentry_logger.warning(
                    "Payroll run {run_id} has {count} employees with negative net pay",
                    run_id=run_id,
                    count=len(negative_net_pay),
                    details={
                        "org_id": org_id,
                        "employee_ids": [str(e) for e in negative_net_pay],
                    },
                )
                raise NegativeNetPayError(negative_net_pay)

            run.run_status = PayrollRunStatus.IN_REVIEW
            run.updated_at = datetime.now(UTC)

            run = self._payroll_run_repo.add(model=run)

            await self._participant_service.create_participant(
                self._participant_payload(
                    org_id, user_id, run_id, ParticipantAction.SUBMITTED
                )
            )

            await self._update_idempotency(idempotency_response, run)

            await self._uow.commit()

            self._log_state(
                org_id,
                run_id,
                user_id,
                f"Payroll run submitted for review for period {run.period}",
                previous_value=PayrollRunStatus.DRAFT,
                current_value=PayrollRunStatus.IN_REVIEW,
            )

            sentry_logger.info(
                "Payroll run {run_id} submitted",
                run_id=run_id,
                details={"org_id": org_id},
            )
            return PayrollRunResponse.model_validate(run)
        except (
            IdempotencyKeyReusedError,
            NotFoundError,
            PayrollRunStatusError,
            PayrollRunNotCalculatedError,
            NegativeNetPayError,
        ):
            await self._uow.rollback()
            raise
        except OperationalError as exc:
            await self._uow.rollback()
            self._run_locked(exc, org_id, "submitting", "submitting payroll run")
        except Exception as exc:
            await self._uow.rollback()

            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while submitting payroll run",
                details={"org_id": org_id},
            )
            raise ServerError() from exc

    async def approve_run(
        self,
        request: Request,
        run_id: UUID,
        curr_user: User | CachedUser,
        idempotency_key: str,
        uow: UnitOfWorkRepository,
    ) -> PayrollRunResponse:
        self._uow_state_transition(uow)

        user_id = curr_user.id
        org_id = curr_user.organization_id

        await self._payroll_run_repo.set_org_id_async(org_id)

        try:
            idempotency_response: (
                RequestIdempotencyKey | PayrollRunResponse
            ) = await self.run_idempotency(
                request, org_id, user_id, run_id, idempotency_key
            )

            if isinstance(idempotency_response, PayrollRunResponse):
                sentry_logger.info(
                    "Replayed stored response for approve payroll run {run_id}",
                    run_id=run_id,
                    details={"org_id": org_id},
                )
                return idempotency_response

            run: PayrollRun | None = await self._payroll_run_repo.select_run_with_lock(
                id=run_id,
                organization_id=org_id,
            )

            if not run:
                sentry_logger.warning(
                    "Payroll run not found with id {run_id}",
                    run_id=run_id,
                    details={"org_id": org_id},
                )
                raise NotFoundError("Payroll run")

            if run.run_status != PayrollRunStatus.IN_REVIEW:
                sentry_logger.warning(
                    "Payroll run {run_id} cannot be approved in status {status}",
                    run_id=run_id,
                    status=run.run_status,
                    details={"org_id": org_id},
                )
                raise PayrollRunStatusError(run.run_status, PayrollRunStatus.IN_REVIEW)

            if await self._participant_service.get_participant(
                organization_id=org_id, payroll_run_id=run_id, user_id=user_id
            ):
                sentry_logger.warning(
                    "User {user_id} took part in payroll run {run_id} "
                    "and cannot approve it",
                    user_id=user_id,
                    run_id=run_id,
                    details={"org_id": org_id},
                )
                raise ApproverNotEligibleError()

            adjustment_logs = await self._adjustment_service.apply_pending_adjustments(
                organization_id=org_id,
                user_id=user_id,
                run_id=run_id,
            )

            run.run_status = PayrollRunStatus.APPROVED
            run.updated_at = datetime.now(UTC)

            run = self._payroll_run_repo.add(model=run)

            await self._participant_service.create_participant(
                self._participant_payload(
                    org_id, user_id, run_id, ParticipantAction.APPROVED
                )
            )

            await self._update_idempotency(idempotency_response, run)

            await self._uow.commit()

            self._log_state(
                org_id,
                run_id,
                user_id,
                f"Payroll run approved for period {run.period}",
                previous_value=PayrollRunStatus.IN_REVIEW,
                current_value=PayrollRunStatus.APPROVED,
            )

            self._adjustment_service.log_adjustments(adjustment_logs)

            sentry_logger.info(
                "Payroll run {run_id} approved",
                run_id=run_id,
                details={"org_id": org_id},
            )
            return PayrollRunResponse.model_validate(run)
        except (
            IdempotencyKeyReusedError,
            NotFoundError,
            PayrollRunStatusError,
            ApproverNotEligibleError,
        ):
            await self._uow.rollback()
            raise
        except OperationalError as exc:
            await self._uow.rollback()
            self._run_locked(exc, org_id, "approving", "approving payroll run")
        except Exception as exc:
            await self._uow.rollback()

            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while approving payroll run",
                details={"org_id": org_id},
            )
            raise ServerError() from exc

    async def mark_paid(
        self,
        request: Request,
        run_id: UUID,
        curr_user: User | CachedUser,
        payment_reference: str,
        idempotency_key: str,
        uow: UnitOfWorkRepository,
    ) -> PayrollRunResponse:
        self._uow_state_transition(uow)

        user_id = curr_user.id
        org_id = curr_user.organization_id

        await self._payroll_run_repo.set_org_id_async(org_id)

        try:
            idempotency_response: (
                RequestIdempotencyKey | PayrollRunResponse
            ) = await self.run_idempotency(
                request, org_id, user_id, run_id, idempotency_key
            )

            if isinstance(idempotency_response, PayrollRunResponse):
                sentry_logger.info(
                    "Replayed stored response for mark paid payroll run {run_id}",
                    run_id=run_id,
                    details={"org_id": org_id},
                )
                return idempotency_response

            run: PayrollRun | None = await self._payroll_run_repo.select_run_with_lock(
                id=run_id,
                organization_id=org_id,
            )

            if not run:
                sentry_logger.warning(
                    "Payroll run not found with id {run_id}",
                    run_id=run_id,
                    details={"org_id": org_id},
                )
                raise NotFoundError("Payroll run")

            if run.run_status != PayrollRunStatus.APPROVED:
                sentry_logger.warning(
                    "Payroll run {run_id} cannot be mark as paid in status {status}",
                    run_id=run_id,
                    status=run.run_status,
                    details={"org_id": org_id},
                )
                raise PayrollRunStatusError(run.run_status, PayrollRunStatus.APPROVED)

            run.run_status = PayrollRunStatus.PAID
            run.payment_reference = payment_reference
            run.updated_at = datetime.now(UTC)

            run = self._payroll_run_repo.add(model=run)

            await self._participant_service.create_participant(
                self._participant_payload(
                    org_id, user_id, run_id, ParticipantAction.PAID
                )
            )

            await self._update_idempotency(idempotency_response, run)

            await self._uow.commit()

            self._log_state(
                org_id,
                run_id,
                user_id,
                f"Payroll run marked as paid with reference {payment_reference}",
                previous_value=PayrollRunStatus.APPROVED,
                current_value=PayrollRunStatus.PAID,
            )

            sentry_logger.info(
                "Payroll run {run_id} mark as paid",
                run_id=run_id,
                details={"org_id": org_id},
            )
            return PayrollRunResponse.model_validate(run)
        except (
            IdempotencyKeyReusedError,
            NotFoundError,
            PayrollRunStatusError,
        ):
            await self._uow.rollback()
            raise
        except OperationalError as exc:
            await self._uow.rollback()
            self._run_locked(
                exc, org_id, "marking as paid", "marking payroll run as paid"
            )
        except Exception as exc:
            await self._uow.rollback()

            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while marking payroll run as paid",
                details={"org_id": org_id},
            )
            raise ServerError() from exc


class RunOneOffValueService:
    def __init__(self, run_one_off_value_repo: RunOneOffValueRepository):
        self._run_one_off_value_repo = run_one_off_value_repo

    async def create_one_off(self, one_off_values: list[RunOneOffValueInDb]):
        await self._run_one_off_value_repo.create_one_off(one_off_values)

    async def delete_run_one_off(self, payroll_run_id: UUID, organization_id: UUID):
        await self._run_one_off_value_repo.delete_run_one_off(
            payroll_run_id, organization_id
        )
