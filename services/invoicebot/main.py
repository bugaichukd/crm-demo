"""Бот рахунків — окремий від CRM, але на тих самих даних.

Навіщо він окремо. Рахунки виставляє не той, хто веде заявки: це інша
людина, інший ритм і інший набір кнопок. Поки все жило в одному боті,
бухгалтер отримував разом із рахунками список чужих заявок, нагадування
сторожа й доступ до всього, що там є.

Чому база спільна. Рахунок без заявки втрачає половину сенсу: платники
й компанії рекомендуються по чату клієнта, у заявку пишеться слід, а в
таблицю йде код клієнта. Розділити процеси можна дешево, розділити дані
— означає викинути сім зв'язків і нічого не отримати натомість.

Що звідси прибрано. Дошки, сторож сайтів, розпізнавання заявок,
групові чати — усе це робота CRM. Тут лишилось рівно те, що потрібно,
щоб скласти документ: діалог рахунка, пошук виставленого й довідка.
"""

from __future__ import annotations

import asyncio
import contextlib

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode

from fxcore import db, invoices
from fxcore.config import settings
from fxcore.logging import get_logger, setup_logging
from services.bot import cards, errors, notify
from services.bot.handlers import invoice
from services.bot.middlewares import DbSessionMiddleware
from services.invoicebot import entry

log = get_logger("invoicebot")


def build_dispatcher() -> Dispatcher:
    dp = Dispatcher()

    # Сесія бази потрібна і повідомленням, і натисканням: діалог рахунка
    # читає довідник, журнал і ролі на кожному кроці.
    dp.message.outer_middleware(DbSessionMiddleware())
    dp.callback_query.outer_middleware(DbSessionMiddleware())

    # invoice раніше за entry, і це важливо.
    #
    # В entry останнім стоїть обробник «усе інше» — він ловить відповіді
    # на питання діалогу. Якби entry йшов першим, цей обробник з'їдав би
    # і /fx_inv, відповідаючи «бот ничего не спрашивал» на власну команду.
    dp.include_router(invoice.router)
    dp.include_router(entry.router)

    # Після роутерів: перехоплювач ловить те, що впало в них.
    errors.attach(dp, "Генератор счетов")
    return dp


async def main() -> None:
    setup_logging()

    if not settings.invoice_bot_token:
        log.error("invoicebot.no_token",
                  hint="впишіть INVOICE_BOT_TOKEN у .env")
        raise SystemExit(1)

    if not invoices.enabled():
        # Запускатись без довідника безглуздо: єдине, що вміє цей бот, —
        # складати рахунки. Падаємо одразу й кажемо чому, а не чекаємо,
        # поки людина натисне кнопку й побачить порожній список.
        log.error("invoicebot.not_configured",
                  hint="немає secrets/companies.yml або assets/invoice")
        raise SystemExit(1)

    bot = Bot(
        token=settings.invoice_bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML,
                                     link_preview_is_disabled=True),
    )
    dp = build_dispatcher()

    # Шрифти бланка — одразу, а не при першому рахунку.
    #
    # Підміна шрифта нічого не ламає видимо: PDF складеться, просто рядки
    # налізуть на сусідню колонку. Тому міряємо на старті й пишемо в лог.
    await asyncio.to_thread(invoices.layout.fonts)

    me = await bot.get_me()
    cards.remember_username(me.username or "")
    log.info("invoicebot.started", username=me.username, id=me.id)

    await entry.attach_commands(bot)

    try:
        await dp.start_polling(bot, allowed_updates=["message", "callback_query"])
    finally:
        with contextlib.suppress(Exception):
            await bot.session.close()
        await db.dispose()


if __name__ == "__main__":
    asyncio.run(main())
