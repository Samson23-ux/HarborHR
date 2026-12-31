from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid7

import psycopg2
from celery.exceptions import Reject
from sqlalchemy.orm import Session

from app.api.repo.employee import EmployeeRepository
from app.api.repo.payroll_run import PayrollRunRepository
from app.api.repo.payslip import PayslipRepository, PayslipSegmentRepository
from app.api.repo.redis import RedisRepository
from app.api.schemas.log import RunStateLogInDb, RunValueLogInDb
from app.api.schemas.payroll_run import PayrollRunResponse
from app.api.services.employee import EmployeeService
from app.api.services.event_bus import EventBus
from app.api.services.payslip import PayslipSegmentService, PayslipService
from app.api.services.task_run import TaskRunService
from app.core.config import get_settings
from app.core.enum import AppLog, EventType
from app.core.exceptions import MaxRetriesError
from app.worker import BaseTaskWithFailure, celery_app, get_db_session, get_redis_client
from app.worker.tasks.log import log_event

SETTINGS = get_settings()


@celery_app.task(base=BaseTaskWithFailure, bind=True, time_limit=120)
def calculate_run(self, run_id: str, org_id: str):
    redis = get_redis_client()
    redis_repo = RedisRepository(sync_redis=redis)

    session: Session = get_db_session()
    session.connection(execution_options={"isolation_level": "REPEATABLE READ"})

    event = EventBus(sync_redis=redis)

    try:
        if not redis_repo.get_key_sync(f"idempotency:run:{self.request.id}"):
            employee_service = EmployeeService(
                EmployeeRepository(sync_session=session), redis_repo
            )
            payslip_service = PayslipService(PayslipRepository(sync_session=session))
            segment_service = PayslipSegmentService(
                PayslipSegmentRepository(sync_session=session)
            )

            run_service = TaskRunService(
                UUID(org_id),
                UUID(run_id),
                redis_repo,
                PayrollRunRepository(sync_session=session),
            )

            result = run_service.start_run(
                payslip_service, employee_service, segment_service
            )

            if result is None:
                return

            run, previous_state, previous_run_values = result
            current_state = run.computation_status

            session.commit()

            redis_repo.set_key_sync(
                f"idempotency:run:{self.request.id}", "1", SETTINGS.IDEMPOTENCY_KEY_TTL
            )

            log_id = uuid7()

            state_log = RunStateLogInDb(
                id=log_id,
                reason="Run calculated",
                organization_id=org_id,
                payroll_run_id=run_id,
                current_value=current_state,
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
                reason="Run calculated",
                organization_id=org_id,
                payroll_run_id=run_id,
                previous_values=previous_run_values,
                current_values={
                    "computation_status": current_state.value,
                    "run_summary": run.run_summary,
                    "prorated_pay": run.prorated_pay,
                    "started_at": run.started_at.isoformat()
                    if run.started_at
                    else None,
                    "ended_at": run.ended_at.isoformat() if run.ended_at else None,
                    "updated_at": run.updated_at.isoformat()
                    if run.updated_at
                    else None,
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
                UUID(org_id),
                log_id,
                EventType.RUN_COMPLETED,
                PayrollRunResponse.model_validate(run).model_dump(mode="json"),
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
                exc=MaxRetriesError(str(exc)), countdown=self.backoff_countdown()
            )
        except MaxRetriesError as exc:
            self.mark_run_as_failed(self.request.kwargs)
            raise Reject(exc, requeue=False)
    except Exception as exc:  # noqa: BLE001
        session.rollback()

        self.mark_run_as_failed(self.request.kwargs)
        raise Reject(exc, requeue=False)
    finally:
        redis.close()
        session.close()


@celery_app.task(base=BaseTaskWithFailure, bind=True)
def recover_run(self):
    redis = get_redis_client()
    session: Session = get_db_session()

    run_repo = PayrollRunRepository(sync_session=session)
    redis_repo = RedisRepository(sync_redis=redis)

    try:
        candidates = run_repo.get_calculating_runs()

        for candidate in candidates:
            now = datetime.now(UTC)
            max_wait = candidate.last_enqueued_at + timedelta(
                hours=SETTINGS.RUN_MAX_QUEUE_WAIT
            )

            if redis_repo.get_key_sync(f"ping:{candidate.id}") or now <= max_wait:
                continue

            # each run is locked and updated under its own org, one transaction
            # per run so a commit never releases another run's lock
            run_repo.set_org_id_sync(candidate.organization_id)
            run = run_repo.lock_calculating_run(
                candidate.id, candidate.organization_id
            )

            if run:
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
                exc=MaxRetriesError(str(exc)), countdown=self.backoff_countdown()
            )
        except MaxRetriesError as exc:
            raise Reject(exc, requeue=False)
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        raise Reject(exc, requeue=False)
    finally:
        redis.close()
        session.close()
