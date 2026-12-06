import psycopg2
import sentry_sdk.logger as sentry_logger
from celery.exceptions import Reject

from app.api.repo.invite import InviteRepository
from app.core.exceptions import MaxRetriesError
from app.worker import BaseTaskWithFailure, celery_app, get_db_session


@celery_app.task(base=BaseTaskWithFailure, bind=True)
def expire_invites(self):
    session = None

    try:
        session = next(get_db_session())
        invite_repo = InviteRepository(sync_session=session)

        expired_count = invite_repo.sync_expire_invites()
        invite_repo.sync_commit()

        if expired_count:
            sentry_logger.info(
                "Expired invites updated", details={"count": expired_count}
            )
    except (
        psycopg2.OperationalError,
        psycopg2.InterfaceError,
        psycopg2.extensions.TransactionRollbackError,
    ) as exc:
        """retry for transient errors"""
        try:
            raise self.retry(
                exc=MaxRetriesError(str(exc)), countdown=self._backoff_countdown()
            )
        except MaxRetriesError as exc:
            raise Reject(exc, requeue=False)
    except Exception as exc:  # noqa: BLE001
        raise Reject(exc, requeue=False)
    finally:
        if session is not None:
            session.close()
