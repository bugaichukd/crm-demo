"""Догнати дошки за змінами, які зробив не CRM.

Бот рахунків може жити окремим процесом зі своїм токеном. Коли він
виставляє рахунок для «Прием БН», крок «Нужно выставить инвойс клиенту»
закривається прямо в базі, але оновити картки й покликати оператора
(«дальше: реквизиты») він не може: дошки — повідомлення CRM, і чужий бот
їх не редагує.

Тому він лишає в заявці позначку «_resync» з тим, що сталося, а цей
цикл раз на кілька секунд її підхоплює: перемальовує картки, кличе
наступного й прибирає позначку.
"""

from __future__ import annotations

import asyncio

from aiogram import Bot
from sqlalchemy import select

from fxcore import flow
from fxcore.db import SessionFactory
from fxcore.enums import StaffRole
from fxcore.logging import get_logger
from fxcore.models.deal import Deal

log = get_logger("bot.resync")

EVERY = 5
KEY = "_resync"


async def once(bot: Bot) -> int:
    from services.bot import boards
    from services.bot.handlers import opflow

    done = 0
    async with SessionFactory() as session:
        rows = (await session.execute(
            select(Deal).where(Deal.requisites.has_key(KEY)).limit(20)
        )).scalars().all()
        for deal in rows:
            what = str((deal.requisites or {}).get(KEY) or "Шаг закрыт")
            file = (deal.requisites or {}).get("_resync_file")
            deal.requisites = {k: v for k, v in (deal.requisites or {}).items()
                               if k not in (KEY, "_resync_file")}
            deal.revision += 1
            await session.commit()
            await session.refresh(deal)
            await boards.sync(bot, session, deal)
            await session.commit()
            nxt = flow.current(deal)
            if nxt is not None:
                await opflow._call(
                    bot, session, nxt.actor or StaffRole.SUPPORT,
                    f"🔸 <b>{deal.public_no}</b> · {what}\n"
                    f"<i>Дальше: {nxt.title.lower()}.</i>\n"
                    f"Открыть: /fx_find {deal.public_no}")
            if file and file.get("path") and file.get("to"):
                # Рахунок — тому, хто його зробив: подивитись і відправити
                # клієнту одним «✅».
                await opflow.preview_file(bot, session, deal, int(file["to"]),
                                          {k: file[k] for k in ("path", "name", "kind")
                                           if k in file})
            log.info("resync.done", deal=deal.public_no, what=what)
            done += 1
    return done


# Списки «Активные задачи» в особистих чатах — раз на 5 хвилин самі
# (03.11, просила команда): заявки міняють інші люди й розпізнавання, а
# список у людини оновлювався лише після її власної дії.
LISTS_EVERY = 300


async def refresh_lists(bot: Bot) -> None:
    from services.bot import desk

    async with SessionFactory() as session:
        await desk.refresh_all(bot, session, bump=False)
        await session.commit()


async def run(bot: Bot) -> None:
    loop = asyncio.get_running_loop()
    lists_at = loop.time() + LISTS_EVERY
    while True:
        try:
            await once(bot)
            if loop.time() >= lists_at:
                lists_at = loop.time() + LISTS_EVERY
                await refresh_lists(bot)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.error("resync.failed", error=str(exc))
        await asyncio.sleep(EVERY)
