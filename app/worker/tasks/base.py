import random
from datetime import UTC, datetime
from uuid import UUID, uuid7

import sentry_sdk
import sentry_sdk.logger as sentry_logger
from sqlalchemy.orm import Session

from app.api.models.email import Email
from app.api.repo.email import EmailRepository
from app.api.repo.invite import InviteRepository
from app.api.repo.payroll_run import PayrollRunRepository
from app.api.repo.redis import RedisRepository
from app.api.schemas.log import RunStateLogInDb, RunValueLogInDb
from app.api.schemas.payroll_run import PayrollRunResponse
from app.api.services.email import EmailService
from app.api.services.event_bus import EventBus
from app.api.services.task_run import TaskRunService
from app.core.enum import AppLog, ComputationStatus, EmailStatus, EventType
from app.worker.celery_app import celery_app
from app.worker.db import get_db_session, get_redis_client


class BaseTaskWithFailure(celery_app.Task):
    # maximum retry value
    max_retries = 5

    # retry jitter set to True to ensure randomness in retry_backoff value
    # this prevents overwhelming when multiple tasks fails simultaneously,
    # retrying each task at different time

    retry_jitter = True

    # increment retry delay value exponentially
    retry_backoff = 2

    # maximum retry backoff - ten minute
    retry_backoff_max = 600

    def backoff_countdown(self):
        retries = self.request.retries
        countdown = min(self.retry_backoff * (2**retries), self.retry_backoff_max)

        if self.retry_jitter:
            countdown = random.randrange(int(countdown * 0.5), int(countdown * 1.5))
        return countdown

    def handle_failure(self, kwargs):
        session: Session = get_db_session()
        email_service = EmailService(email_repo=EmailRepository(sync_session=session))

        try:
            email_id: UUID = kwargs.get("email_id")
            email: Email | None = email_service.get_processed_email(email_id)

            if email:
                email.status = EmailStatus.FAILED
                email.failed_at = datetime.now(UTC)
                email_service.update_processed_email(email)

            # an invite whose email never arrived cannot be accepted; expiring it
            # frees the employee to be invited again
            invite_id = kwargs.get("invite_id")
            if invite_id:
                InviteRepository(sync_session=session).sync_expire_invite(
                    UUID(invite_id)
                )
                session.commit()
        except Exception as exc:  # noqa: BLE001
            sentry_sdk.capture_exception(exc)
            sentry_logger.error("Error occurred while saving email delievery status")
        finally:
            session.close()

    def mark_run_as_failed(self, kwargs):
        # tasks.log imports this base class; importing it here avoids the cycle
        from app.worker.tasks.log import log_event

        redis = get_redis_client()
        session: Session = get_db_session()

        event = EventBus(sync_redis=redis)

        try:
            run_id = kwargs.get("run_id")
            org_id = kwargs.get("org_id")

            if not run_id or not org_id:
                return

            run_uuid, org_uuid = UUID(run_id), UUID(org_id)

            run_service = TaskRunService(
                org_id=org_uuid,
                run_id=run_uuid,
                redis_repo=RedisRepository(sync_redis=redis),
                run_repo=PayrollRunRepository(sync_session=session),
            )

            run = run_service.get_run()

            if run:
                previous_state = run.computation_status
                previous_updated_at = run.updated_at

                run.updated_at = datetime.now(UTC)
                run.computation_status = ComputationStatus.FAILED

                session.commit()

                log_id = uuid7()
                state_log = RunStateLogInDb(
                    id=log_id,
                    reason="Run failed",
                    organization_id=org_uuid,
                    payroll_run_id=run_uuid,
                    current_value=run.computation_status,
                    previous_value=previous_state,
                )

                log_event.apply_async(
                    priority=1,
                    kwargs={
                        "payload": {
                            "event": AppLog.RUN_STATE_LOG,
                            "data": state_log.model_dump(mode="json"),
                        }
                    },
                )

                value_log = RunValueLogInDb(
                    reason="Run calculation failed",
                    organization_id=org_uuid,
                    payroll_run_id=run_uuid,
                    previous_values={
                        "computation_status": previous_state.value,
                        "updated_at": previous_updated_at.isoformat()
                        if previous_updated_at
                        else None,
                    },
                    current_values={
                        "computation_status": run.computation_status.value,
                        "updated_at": run.updated_at.isoformat(),
                    },
                )

                log_event.apply_async(
                    priority=1,
                    kwargs={
                        "payload": {
                            "event": AppLog.RUN_VALUE_LOG,
                            "data": value_log.model_dump(mode="json"),
                        }
                    },
                )

                event.publish(
                    org_uuid,
                    log_id,
                    EventType.RUN_FAILED,
                    PayrollRunResponse.model_validate(run).model_dump(mode="json"),
                )
        except Exception as exc:  # noqa: BLE001
            session.rollback()

            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while updating payroll run {run_id} status",
                run_id=kwargs.get("run_id"),
                details={"org_id": kwargs.get("org_id")},
            )
        finally:
            redis.close()
            session.close()
