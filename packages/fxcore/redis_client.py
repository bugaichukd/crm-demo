"""⚠️ МОДУЛЬ БІЛЬШЕ НЕ ВИКОРИСТОВУЄТЬСЯ — видалити файл.

Redis був потрібен, коли обробка йшла в окремих AI-воркерах: спільне вікно,
розподілені локи, черга задач. Без AI обробка синхронна й в одному процесі,
тому вікно читається з БД, а таймери й локи живуть у services/bot/window.py.

Файл лишено як маркер для чистого видалення в git.
"""

from redis.asyncio import ConnectionPool, Redis

from fxcore.config import settings

_pool = ConnectionPool.from_url(
    settings.redis_url,
    decode_responses=True,
    max_connections=50,
)


def get_redis() -> Redis:
    return Redis(connection_pool=_pool)


async def ping() -> bool:
    client = get_redis()
    return bool(await client.ping())


async def dispose() -> None:
    await _pool.disconnect()


# ── Ключі (єдине місце, де вони формуються) ──────────────────────────────────


def key_window(chat_id: int) -> str:
    """Список останніх повідомлень чату (sliding window)."""
    return f"window:{chat_id}"


def key_debounce(chat_id: int) -> str:
    """Таймер тиші: поки живий — аналіз не запускається."""
    return f"debounce:{chat_id}"


def key_lock(chat_id: int) -> str:
    """Лок на обробку чату: один воркер на чат одночасно."""
    return f"lock:chat:{chat_id}"
