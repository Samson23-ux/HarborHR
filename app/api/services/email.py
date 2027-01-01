from uuid import UUID, uuid7

import resend
import sentry_sdk
import sentry_sdk.logger as sentry_logger

from app.api.models.email import Email
from app.api.repo.email import EmailRepository
from app.api.schemas.email import EmailInDB
from app.core.exceptions import ServerError


class EmailService:
    def __init__(self, email_repo: EmailRepository):
        self._api_key = None
        self._email_repo = email_repo

    async def create_email(self, recipient_email: str, commit: bool) -> UUID:
        try:
            email_id = uuid7()
            self._email_repo.add(
                entity=EmailInDB(id=email_id, processed_email=recipient_email)
            )

            if commit:
                await self._email_repo.commit()
            return email_id
        except Exception as exc:
            if commit:
                await self._email_repo.rollback()

            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while creating email record",
            )
            raise ServerError() from exc

    async def send_email(self, payload: dict):
        # the task module imports this service; importing it here avoids the cycle
        from app.worker.tasks.email import send_email as send_email_task

        send_email_task.apply_async(priority=5, kwargs=payload)

    def get_processed_email(self, email_id: UUID) -> Email | None:
        email: Email | None = self._email_repo.get_sync_record(id=email_id)
        return email

    def update_processed_email(self, email: Email):
        try:
            self._email_repo.sync_add(model=email)
            self._email_repo.sync_commit()
        except Exception as exc:
            self._email_repo.sync_rollback()
            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while updating email record",
            )
            raise ServerError() from exc

    @property
    def api_key(self):
        return self._api_key

    @api_key.setter
    def api_key(self, api_key: str):
        self._api_key = api_key
        resend.api_key = self._api_key

    def send(
        self, sender: str, recipient: str, subject: str, body: str, idempotency_key: str
    ):
        resend.Emails.send(
            {
                "from": sender,
                "to": recipient,
                "subject": subject,
                "html": body,
            },
            options={"idempotency_key": idempotency_key},
        )
