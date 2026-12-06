from app.api.models.idempotency import RequestIdempotencyKey
from app.api.repo.idempotency import RequestIdempotencyKeyRepository
from app.api.schemas.idempotency import IdempotencyKeyInDb


class RequestIdempotencyKeyService:
    def __init__(self, idempotency_key_repo: RequestIdempotencyKeyRepository):
        self._idempotency_key_repo = idempotency_key_repo

    async def create_request_idempotency(
        self, key: IdempotencyKeyInDb
    ) -> RequestIdempotencyKey | None:
        return await self._idempotency_key_repo.create_idempotency(key)

    async def get_idempotency_key(self, **filters) -> RequestIdempotencyKey | None:
        return await self._idempotency_key_repo.get_record(**filters)

    async def update_idempotency_key(self, key: RequestIdempotencyKey):
        self._idempotency_key_repo.add(model=key)
