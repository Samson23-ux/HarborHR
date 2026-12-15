import random
from datetime import UTC, datetime
from uuid import UUID

import sentry_sdk
import sentry_sdk.logger as sentry_logger
from sqlalchemy.orm import Session

from app.api.models.email import Email
from app.api.repo.email import EmailRepository
from app.api.repo.payroll_run import PayrollRunRepository
from app.api.schemas.payroll_run import PayrollRunResponse
from app.api.services.email import EmailService
from app.api.services.event_bus import EventBus
from app.api.services.task_run import TaskRunService
from app.core.enum import ComputationStatus, EmailStatus, EventType
from app.worker import celery_app, get_db_session, get_redis_client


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

    def _backoff_countdown(self):
        retries = self.request.retries
        countdown = min(self.retry_backoff * (2**retries), self.retry_backoff_max)

        if self.retry_jitter:
            countdown = random.randrange(int(countdown * 0.5), int(countdown * 1.5))
        return countdown

    def _handle_failure(self, kwargs):
        session: Session = get_db_session()
        email_service = EmailService(email_repo=EmailRepository(sync_session=session))

        try:
            email_id: UUID = kwargs.get("email_id")
            email: Email | None = email_service.get_processed_email(email_id)

            if email:
                email.status = EmailStatus.FAILED
                email.failed_at = datetime.now(UTC)
                email_service.update_processed_email(email)
        except Exception as exc:  # noqa: BLE001
            sentry_sdk.capture_exception(exc)
            sentry_logger.error("Error occurred while saving email delievery status")
        finally:
            session.close()

    def _mark_run_as_failed(self, kwargs):
        redis = get_redis_client()
        session: Session = get_db_session()

        event = EventBus(sync_redis=redis)
        run_service = TaskRunService(
            run_repo=PayrollRunRepository(sync_session=session)
        )

        try:
            run_id = kwargs.get("run_id")
            org_id = kwargs.get("org_id")

            run = run_service.update_run_status(
                org_id, run_id, ComputationStatus.FAILED
            )
            session.commit()

            if run:
                event.publish(
                    UUID(run_id),
                    EventType.RUN_FAILED,
                    PayrollRunResponse.model_validate(run).model_dump(mode="json"),
                )
        except Exception as exc:  # noqa: BLE001
            session.rollback()

            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while updating payroll run {run_id} status",
                run_id=run_id,
                details={"org_id": org_id},
            )
        finally:
            redis.close()
            session.close()
