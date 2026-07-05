from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase
from ..config import settings

_client: AsyncIOMotorClient | None = None
_db: AsyncIOMotorDatabase | None = None

def get_db() -> AsyncIOMotorDatabase:
    global _client, _db
    if _db is None:
        _client = AsyncIOMotorClient(settings.mongo_uri)
        _db = _client[settings.mongo_db]
    return _db

async def ensure_indexes() -> None:
    db = get_db()
    await db.users.create_index("user_id", unique=True)
    await db.accounts.create_index([("user_id", 1), ("idx", 1)], unique=True)
    await db.sessions.create_index("status")
    await db.deposits.create_index("amount_exact")
    await db.deposits.create_index("status")
    await db.tokens.create_index("symbol_mexc", unique=True)
    await db.servers.create_index("host")
    await db.settings.create_index("key", unique=True)
