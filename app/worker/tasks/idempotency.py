import psycopg2
import sentry_sdk.logger as sentry_logger
from celery.exceptions import Reject
from sqlalchemy.orm import Session

from app.api.repo.idempotency import RequestIdempotencyKeyRepository
from app.core.exceptions import MaxRetriesError
from app.worker import BaseTaskWithFailure, celery_app, get_db_session


@celery_app.task(base=BaseTaskWithFailure, bind=True)
def delete_expired_idempotency_keys(self):
    session: Session = get_db_session()
    idempotency_repo = RequestIdempotencyKeyRepository(sync_session=session)

    try:
        deleted_count = idempotency_repo.sync_delete_expired_keys()
        session.commit()

        if deleted_count:
            sentry_logger.info(
                "Expired idempotency keys deleted", details={"count": deleted_count}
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
        session.close()
