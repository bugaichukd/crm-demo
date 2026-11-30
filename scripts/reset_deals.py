"""Обнулити заявки перед тестуванням з командою (23.10.2026).

Що робить:
  1. прибирає картки всіх заявок з груп сапорта й операторів, службові
     повідомлення під ними й відкриті картки в особистих чатах із ботом;
  2. видаляє всі заявки разом із коментарями, історією й привʼязками до
     повідомлень (ON DELETE CASCADE);
  3. скидає нумерацію: перша нова заявка дня буде -01;
  4. скидає незавершені діалоги з ботом (staff_state);
  5. позначає всі старі повідомлення чатів прочитаними (is_noise), інакше
     після видалення заявок бот бачив би старі запити як «нічиї» і на
     першому ж «ок» клієнта заводив би їх заново;
  6. оновлює списки «Активные задачи» — вони стають порожніми.

Що НЕ чіпає: журнал інвойсів і їхню нумерацію, Google Таблицю, збережених
платників і реквізити, налаштування чатів і людей.

Запуск (бот зупинений, щоб нічого не створював посеред обнулення):
    docker compose -f docker-compose.yml -f docker-compose.prod.yml stop bot
    docker compose -f docker-compose.yml -f docker-compose.prod.yml \\
        run --rm -T bot python scripts/reset_deals.py            # показати
    ... run --rm -T bot python scripts/reset_deals.py --apply    # обнулити
    docker compose -f docker-compose.yml -f docker-compose.prod.yml start bot
"""

from __future__ import annotations

import asyncio
import sys

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from sqlalchemy import delete, func, select, text, update

from fxcore.config import settings
from fxcore.db import SessionFactory
from fxcore.enums import ChatRole
from fxcore.models.deal import Deal
from fxcore.models.message import TgMessage
from fxcore.models.staff import TgStaff
from fxcore.models.state import StaffState


async def main(apply: bool) -> None:
    from services.bot import boards, notify, routing

    async with SessionFactory() as session:
        deals = (await session.execute(select(Deal).order_by(Deal.id))
                 ).scalars().all()
        msgs = (await session.execute(
            select(func.count()).select_from(TgMessage)
            .where(TgMessage.is_noise.is_not(True)))).scalar_one()
        states = (await session.execute(
            select(func.count()).select_from(StaffState))).scalar_one()
        print(f"Заявок к удалению: {len(deals)}")
        print(f"Незавершённых диалогов с ботом: {states}")
        print(f"Старых сообщений, которые станут прочитанными: {msgs}")
        if not apply:
            print("\nЧтобы обнулить, запустите с --apply")
            return

    bot = Bot(token=settings.telegram_bot_token,
              default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    gone = 0
    try:
        async with SessionFactory() as session:
            sup = await routing.board_id(session, ChatRole.SUPPORT)
            op = await routing.board_id(session, ChatRole.OPERATOR)

            # 1. Картки й службові повідомлення.
            deals = (await session.execute(select(Deal))).scalars().all()
            for d in deals:
                req = d.requisites or {}
                spots = [(sup, d.support_card_msg_id),
                         (op, d.operator_card_msg_id),
                         (op, req.get("_op_summary"))]
                spots += [tuple(x) for x in (req.get(boards.TRACK) or [])]
                for chat_id, msg_id in spots:
                    if chat_id and msg_id and await notify.delete(
                            bot, chat_id, int(msg_id)):
                        gone += 1

            people = (await session.execute(select(TgStaff))).scalars().all()
            for s in people:
                for msg_id in (s.card_msg_id, s.remind_msg_id):
                    if msg_id and await notify.delete(bot, s.tg_user_id, msg_id):
                        gone += 1
                s.card_msg_id = None
                s.card_deal_id = None
                s.remind_msg_id = None

            # 2–5. База.
            await session.execute(delete(StaffState))
            await session.execute(delete(Deal))
            await session.execute(text("DELETE FROM deal_daily_seq"))
            await session.execute(update(TgMessage)
                                  .where(TgMessage.is_noise.is_not(True))
                                  .values(is_noise=True))
            await session.commit()

            # 6. Списки «Активные задачи».
            await boards._sync_lists(bot, session, bump=False)
            await session.commit()
        print(f"Готово: заявок удалено {len(deals)}, "
              f"сообщений бота убрано {gone}.")
    finally:
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main("--apply" in sys.argv))
