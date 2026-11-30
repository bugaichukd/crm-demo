"""Ковзаюче вікно та debounce — без Redis, усередині процесу.

Раніше вікно лежало в Redis, бо AI-воркери були окремими процесами й мали
бачити спільний стан. Тепер обробка синхронна й в одному процесі, тому:

  • вікно НЕ дублюється в пам'яті — читається з БД, вона й є джерелом правди
  • у пам'яті живуть тільки таймери тиші та локи на чат

Наслідок: перезапуск бота нічого не губить. Найгірше, що станеться —
незапущений таймер, і аналіз відкладеться до наступного повідомлення.
"""

import asyncio
from collections.abc import Awaitable, Callable

from fxcore.logging import get_logger

log = get_logger("bot.window")

# скільки значущих повідомлень накопичилось — аналізуємо, не чекаючи тиші
FORCE_FLUSH_AT = 8


class Debouncer:
    """Відкладає обробку чату, поки в ньому не настане тиша.

    Кожне нове повідомлення скасовує попередній таймер і ставить новий.
    Так пачка з десяти реплік дає один аналіз, а не десять.
    """

    def __init__(self, callback: Callable[[int], Awaitable[None]]) -> None:
        self._callback = callback
        self._timers: dict[int, asyncio.Task] = {}
        self._locks: dict[int, asyncio.Lock] = {}
        self._pending: dict[int, int] = {}   # chat_id -> скільки накопичилось

    def _lock(self, chat_id: int) -> asyncio.Lock:
        lock = self._locks.get(chat_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[chat_id] = lock
        return lock

    def bump(self, chat_id: int, delay: int) -> int:
        """Нове значуще повідомлення. Повертає розмір накопиченої пачки."""
        count = self._pending.get(chat_id, 0) + 1
        self._pending[chat_id] = count

        old = self._timers.get(chat_id)
        if old is not None and not old.done():
            old.cancel()

        # пачка вже велика — не чекаємо тиші
        effective = 0 if count >= FORCE_FLUSH_AT else delay
        self._timers[chat_id] = asyncio.create_task(self._fire(chat_id, effective))
        return count

    async def _fire(self, chat_id: int, delay: int) -> None:
        try:
            if delay:
                await asyncio.sleep(delay)
        except asyncio.CancelledError:
            return   # прийшло нове повідомлення, таймер перезапустили

        # один аналіз на чат одночасно
        async with self._lock(chat_id):
            self._pending.pop(chat_id, None)
            try:
                await self._callback(chat_id)
            except Exception as exc:  # noqa: BLE001
                log.error("window.callback_failed", chat=chat_id, error=str(exc), exc_info=True)
            finally:
                self._timers.pop(chat_id, None)

    def pending(self, chat_id: int) -> int:
        return self._pending.get(chat_id, 0)

    def is_waiting(self, chat_id: int) -> bool:
        t = self._timers.get(chat_id)
        return t is not None and not t.done()

    async def flush_now(self, chat_id: int) -> None:
        """Примусовий аналіз — використовує команда /fx_check."""
        t = self._timers.get(chat_id)
        if t is not None and not t.done():
            t.cancel()
        async with self._lock(chat_id):
            self._pending.pop(chat_id, None)
            await self._callback(chat_id)

    async def shutdown(self) -> None:
        """Коректне завершення: скасувати всі таймери."""
        for t in list(self._timers.values()):
            if not t.done():
                t.cancel()
        self._timers.clear()
        self._pending.clear()
