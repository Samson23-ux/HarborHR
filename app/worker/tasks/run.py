from datetime import UTC, datetime, timedelta
from uuid import UUID

import psycopg2
from celery.exceptions import Reject
from sqlalchemy.orm import Session

from app.api.repo.employee import EmployeeRepository
from app.api.repo.payroll_run import PayrollRunRepository
from app.api.repo.payslip import PayslipRepository, PayslipSegmentRepository
from app.api.repo.redis import RedisRepository
from app.api.services.employee import EmployeeService
from app.api.services.payslip import PayslipSegmentService, PayslipService
from app.api.services.task_run import TaskRunService
from app.core.config import get_settings
from app.core.exceptions import MaxRetriesError
from app.worker import BaseTaskWithFailure, celery_app, get_db_session, get_redis_client

SETTINGS = get_settings()


@celery_app.task(base=BaseTaskWithFailure, bind=True, time_limit=15)
def calculate_run(self, run_id: str, org_id: str):
    redis = RedisRepository(sync_redis=get_redis_client())

    session: Session = get_db_session()
    session.connection(execution_options={"isolation_level": "REPEATABLE READ"})

    try:
        if not redis.get_key_sync(f"idempotency:run:{self.request.id}"):
            employee_service = EmployeeService(
                EmployeeRepository(sync_session=session), redis
            )
            payslip_service = PayslipService(PayslipRepository(sync_session=session))
            segment_service = PayslipSegmentService(
                PayslipSegmentRepository(sync_session=session)
            )

            run_service = TaskRunService(
                UUID(org_id),
                UUID(run_id),
                redis,
                PayrollRunRepository(sync_session=session),
            )

            run_service.start_run(payslip_service, employee_service, segment_service)
            session.commit()

            redis.set_key_sync(
                f"idempotency:run:{self.request.id}", "1", SETTINGS.IDEMPOTENCY_KEY_TTL
            )
    except (
        psycopg2.OperationalError,
        psycopg2.InterfaceError,
        psycopg2.extensions.TransactionRollbackError,
    ) as exc:
        """retry for transient errors"""
        session.rollback()

        try:
            raise self.retry(
                exc=MaxRetriesError(str(exc)), countdown=self._backoff_countdown()
            )
        except MaxRetriesError as exc:
            self._mark_run_as_failed(self.request.kwargs)
            raise Reject(exc, requeue=False)
    except Exception as exc:  # noqa: BLE001
        session.rollback()

        self._mark_run_as_failed(self.request.kwargs)
        raise Reject(exc, requeue=False)
    finally:
        session.close()


@celery_app.task(base=BaseTaskWithFailure, bind=True)
def recover_run(self):
    session: Session = get_db_session()

    run_repo = PayrollRunRepository(sync_session=session)
    redis = RedisRepository(sync_redis=get_redis_client())

    try:
        runs = run_repo.get_calculating_run()

        for run in runs:
            now = datetime.now(UTC)
            max_wait = run.last_enqueued_at + timedelta(hours=SETTINGS.RUN_MAX_QUEUE_WAIT)

            if not redis.get_key_sync(f"ping:{run.id}") and now > max_wait:
                run.last_enqueued_at = now
                session.commit()

                calculate_run.apply_async(
                    priority=7,
                    kwargs={
                        "run_id": str(run.id),
                        "org_id": str(run.organization_id),
                    },
                )
    except (
        psycopg2.OperationalError,
        psycopg2.InterfaceError,
        psycopg2.extensions.TransactionRollbackError,
    ) as exc:
        """retry for transient errors"""
        session.rollback()

        try:
            raise self.retry(
                exc=MaxRetriesError(str(exc)), countdown=self._backoff_countdown()
            )
        except MaxRetriesError as exc:
            raise Reject(exc, requeue=False)
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        raise Reject(exc, requeue=False)
    finally:
        session.close()
