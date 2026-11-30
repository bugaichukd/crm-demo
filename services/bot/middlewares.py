"""Middlewares: сесія БД, allowlist чатів, антифлуд."""

import time
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import Message, TelegramObject

from fxcore.db import SessionFactory
from fxcore.logging import get_logger
from fxcore.repositories import chat as chat_repo

log = get_logger("bot.mw")


class DbSessionMiddleware(BaseMiddleware):
    """Одна транзакція на апдейт. Коміт на виході, ролбек на винятку."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        async with SessionFactory() as session:
            data["session"] = session
            try:
                result = await handler(event, data)
                await session.commit()
                return result
            except Exception:
                await session.rollback()
                raise


class ChatRegistryMiddleware(BaseMiddleware):
    """Реєструє чат при першій появі й кладе його в data.

    Ключове: чат створюється з is_enabled=false. Бот бачить повідомлення,
    але нічого не зберігає й не відповідає, доки чат не увімкнули вручну.
    Це захист від випадкового додавання бота не туди.
    """

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        message: Message | None = data.get("event_from_user") and getattr(event, "message", None)
        if message is None and isinstance(event, Message):
            message = event
        if message is None or message.chat is None:
            return await handler(event, data)

        session = data["session"]
        db_chat = await chat_repo.upsert(
            session,
            tg_chat_id=message.chat.id,
            title=message.chat.title or message.chat.full_name or str(message.chat.id),
            chat_type=message.chat.type,
        )
        data["db_chat"] = db_chat
        return await handler(event, data)


class ThrottleMiddleware(BaseMiddleware):
    """Груба відсічка флуду від одного користувача (у пам'яті процесу).

    Реєструвати ТІЛЬКИ як outer_middleware. Як внутрішній він виконується
    для кожного обробника окремо, і друга ж спроба тієї самої події вважає
    себе флудом — подія зупиняється, причому мовчки. Нижче стоїть захист
    від повторного рахунку, але він другий рубіж, а не основний.
    """

    def __init__(self, rate: float = 0.3) -> None:
        self.rate = rate
        self._seen: dict[int, float] = {}
        # id останніх оброблених повідомлень: та сама подія не має
        # рахуватись двічі, у який би спосіб мідлвар не підключили
        self._last_events: dict[int, int] = {}

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user")
        if user is not None:
            # Та сама подія вдруге — пропускаємо без перевірки: це не флуд,
            # а повторний прохід ланцюга мідлварів по іншому обробнику.
            event_id = getattr(event, "message_id", None)
            if event_id is not None and self._last_events.get(user.id) == event_id:
                return await handler(event, data)

            now = time.monotonic()
            last = self._seen.get(user.id, 0.0)
            if now - last < self.rate:
                log.debug("throttle.dropped", user=user.id)
                return None
            self._seen[user.id] = now
            if event_id is not None:
                self._last_events[user.id] = event_id
            # не даємо словнику рости нескінченно
            if len(self._seen) > 10_000:
                cutoff = now - 60
                self._seen = {k: v for k, v in self._seen.items() if v > cutoff}
                self._last_events = {k: v for k, v in self._last_events.items()
                                     if k in self._seen}
        return await handler(event, data)
