"""Прибрати з дошки операторів старі заявки, які бот передав помилково.

17.10 автопередача спрацювала на всіх «Новых» заявках, у яких перший
крок операторський, — зокрема на тих, що висять тижнями й ніхто їх не
брав. Вони з'явились у групі операторів із текстом «Задача: …».

20.10 — ще й робочі: запис тарифу в чаті клієнта брав заявку в роботу
й передавав оператору повз сапорта.

Скрипт знаходить саме такі: стан «Новая» або «В работе», задача автоматична
(«Задача: …»), оператор нічого по ній не робив. Знімає з них задачу й
прибирає картку з дошки операторів. Самі заявки не чіпає: у сапорта вони
лишаються як були.

Запуск у контейнері бота на сервері:
    docker compose -f docker-compose.yml -f docker-compose.prod.yml \\
        exec -T bot python scripts/undo_auto_hand.py           # лише показати
    ... exec -T bot python scripts/undo_auto_hand.py --apply   # прибрати
"""

from __future__ import annotations

import asyncio
import sys

from datetime import datetime, timedelta, timezone

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from sqlalchemy import select

from fxcore.config import settings
from fxcore.db import SessionFactory
from fxcore.enums import ChatRole, DealStatus
from fxcore.models.deal import Deal

AUTO_PREFIX = "Задача: "


async def main(apply: bool) -> None:
    from services.bot import notify, routing

    bot = Bot(token=settings.telegram_bot_token,
              default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    # «Новая» в операторів — завжди помилка: тепер заявку передає лише
    # сапорт, узявши її в роботу. Беремо всі, крім щойно створених
    # (кілька хвилин), — раптом сапорт саме зараз її бере.
    edge = datetime.now(timezone.utc) - timedelta(minutes=5)
    try:
        async with SessionFactory() as session:
            rows = (await session.execute(
                select(Deal).where(
                    Deal.status.in_((DealStatus.NEW, DealStatus.IN_PROGRESS,
                                     DealStatus.ON_HOLD, DealStatus.PROBLEM,
                                     DealStatus.CONSULTATION)),
                    Deal.operator_task_text.like(f"{AUTO_PREFIX}%"),
                    Deal.operator_user_id.is_(None),
                    Deal.operator_confirmed_at.is_(None),
                    Deal.sent_to_client_at.is_(None),
                    Deal.created_at < edge,
                ).order_by(Deal.id)
            )).scalars().all()
            # «В работе» — лише ті, що передав бот сам і по яких оператор ще
            # нічого не зробив (ні грошей, ні гаманця, ні реквізитів). Їх
            # 20.10 узяв у роботу запис тарифу з робочого чату.
            rows = [d for d in rows
                    if d.status is DealStatus.NEW
                    or ((d.requisites or {}).get("_auto_hand")
                        and not (d.requisites or {}).get("_credits")
                        and not (d.requisites or {}).get("_payin"))]
            print(f"Найдено заявок, переданных по ошибке: {len(rows)}")
            for d in rows:
                print(f"  {d.public_no}  ({d.status.value})")
            if not apply or not rows:
                if rows:
                    print("\nЧтобы убрать их у операторов, запустите с --apply")
                return

            board = await routing.board_id(session, ChatRole.OPERATOR)
            removed = 0
            for d in rows:
                if board and d.operator_card_msg_id:
                    if await notify.delete(bot, board, d.operator_card_msg_id):
                        removed += 1
                    else:
                        # Старше 48 годин без прав адміністратора — не
                        # видалити, але відредагувати можна завжди.
                        await notify.edit(
                            bot, board, d.operator_card_msg_id,
                            f"🗑 <b>{d.public_no}</b> · передана по ошибке, "
                            f"не в работе", None, d.public_no)
                d.operator_card_msg_id = None
                d.operator_task_text = None
                req = {k: v for k, v in (d.requisites or {}).items()
                       if k != "_auto_hand"}
                # Щоб бот не передав її оператору знову при першому ж
                # оновленні. Передати можна, як і раніше, кнопкою
                # «Задача оператору».
                req["_no_auto_hand"] = True
                d.requisites = req
                d.revision += 1
            await session.commit()
            print(f"Готово: задача снята с {len(rows)} заявок, "
                  f"карточек удалено из группы операторов: {removed}.")
    finally:
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main("--apply" in sys.argv))
