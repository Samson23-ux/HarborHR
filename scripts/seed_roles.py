import asyncio

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import create_async_engine

from app.api.models.role import Role as RoleModel
from app.core.config import get_settings
from app.core.enum import Role


async def seed_roles():
    engine = create_async_engine(get_settings().ASYNC_OWNER_DB_URL)

    # idempotent: runs on every migration container start
    stmt = (
        insert(RoleModel)
        .values([{"name": role} for role in Role])
        .on_conflict_do_nothing(index_elements=["name"])
    )

    async with engine.begin() as conn:
        await conn.execute(stmt)

    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(seed_roles())
