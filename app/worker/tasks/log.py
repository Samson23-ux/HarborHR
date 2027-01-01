import psycopg2
from celery.exceptions import Reject
from sqlalchemy.orm import Session

from app.api.repo.adjustment import AdjustmentLogRepository
from app.api.repo.employee import EmployeeLogRepository
from app.api.repo.redis import RedisRepository
from app.api.repo.run_log import RunStateLogRepository, RunValueLogRepository
from app.core.config import get_settings
from app.core.enum import AppLog
from app.core.exceptions import MaxRetriesError
from app.worker import BaseTaskWithFailure, celery_app, get_db_session, get_redis_client

SETTINGS = get_settings()


def _log_event_handler(event: AppLog) -> tuple:
    """The service, repository and method for a log event; the services import
    this module's task, so they are imported here rather than at the top"""
    from app.api.services.log import (
        AdjustmentLogService,
        EmployeeLogService,
        RunStateLogService,
        RunValueLogService,
    )

    return {
        AppLog.EMPLOYEE_LOG: (EmployeeLogService, EmployeeLogRepository, "employee_log"),
        AppLog.ADJUSTMENT_LOG: (
            AdjustmentLogService,
            AdjustmentLogRepository,
            "adjustment_log",
        ),
        AppLog.RUN_STATE_LOG: (
            RunStateLogService,
            RunStateLogRepository,
            "run_state_log",
        ),
        AppLog.RUN_VALUE_LOG: (
            RunValueLogService,
            RunValueLogRepository,
            "run_value_log",
        ),
    }[event]


@celery_app.task(base=BaseTaskWithFailure, bind=True)
def log_event(self, payload: dict):
    redis = get_redis_client()
    session: Session = get_db_session()

    redis_repo = RedisRepository(sync_redis=redis)

    try:
        key: str = f"idempotency:log:{self.request.id}"

        if not redis_repo.get_key_sync(key):
            service, repo, attr = _log_event_handler(payload["event"])
            func = getattr(service(repo=repo(sync_session=session)), attr)

            func(payload["data"])

            redis_repo.set_key_sync(key, "1", SETTINGS.IDEMPOTENCY_KEY_TTL)
    except (
        psycopg2.OperationalError,
        psycopg2.InterfaceError,
        psycopg2.extensions.TransactionRollbackError,
    ) as exc:
        """retry for transient errors"""
        try:
            raise self.retry(
                exc=MaxRetriesError(str(exc)), countdown=self.backoff_countdown()
            )
        except MaxRetriesError as exc:
            raise Reject(exc, requeue=False)
    except Exception as exc:  # noqa: BLE001
        raise Reject(exc, requeue=False)
    finally:
        redis.close()
        session.close()
