"""Точка входу Telegram-бота (long polling)."""

import asyncio
import contextlib

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode

from fxcore import db, invoices
from fxcore.config import settings
from fxcore.logging import get_logger, setup_logging
from fxcore.db import SessionFactory
from fxcore.repositories import chat as chat_repo
from fxcore.repositories import lexicon as lexicon_repo
from services.bot.handlers import (
    client_card,
    opflow,
    invoice,
    manual,
    admin,
    callbacks,
    groups,
    membership,
    private,
    prompts,
    proof,
    tasks,
)
from services.bot.middlewares import (
    ChatRegistryMiddleware,
    DbSessionMiddleware,
    ThrottleMiddleware,
)
from services.bot.processor import build_debouncer, recover_pending
from services.bot import (cards, commands, desk, errors, monitor, notify,
                          resync, routing, watchdog)

setup_logging()
log = get_logger("bot")


async def _persist_migration(old_id: int, new_id: int) -> None:
    """Зберегти новий id чату після підвищення групи до супергрупи.

    Викликається з notify, коли про міграцію ми дізнались із помилки
    надсилання, а не зі службового повідомлення. Власна сесія тут тому,
    що подія приходить посеред відправки картки — чужу транзакцію в
    такий момент чіпати не можна.
    """
    async with SessionFactory() as session:
        moved = await chat_repo.migrate_id(session, old_id, new_id)
        await session.commit()
    routing.invalidate()
    log.warning("chat.migration_saved", old=old_id, new=new_id, moved=moved,
                note="роль і задачі лишились на місці")


def build_dispatcher() -> Dispatcher:
    dp = Dispatcher()

    # ── Мідлвари: ЗОВНІШНІ, а не внутрішні ──────────────────────────────────
    #
    # Внутрішні (`.middleware`) виконуються заново для КОЖНОГО обробника,
    # який пройшов фільтри. У нас три роутери ловлять `F.reply_to_message`,
    # і перший із них передає подію далі через SkipHandler — тобто ланцюг
    # мідлварів прокручується по два-три рази на одне повідомлення.
    #
    # Для антифлуду це фатально: перша спроба записує мітку часу, друга
    # бачить, що минуло менше 0.3 с, і повертає None. А None для aiogram —
    # це «оброблено», і подія зупиняється мовчки. Саме через це відповіді
    # оператора не доходили до proof, а відповіді в клієнтських чатах
    # взагалі зникали з аналізу.
    #
    # Зовнішні (`.outer_middleware`) виконуються рівно раз на подію, до
    # розбору фільтрів. Заразом це прибирає зайві сесії БД і повторні
    # upsert-и чату на кожен роутер.
    #
    # Порядок: спочатку сесія БД, потім реєстрація чату (вона нею користується).
    dp.message.outer_middleware(DbSessionMiddleware())
    dp.message.outer_middleware(ChatRegistryMiddleware())
    dp.message.outer_middleware(ThrottleMiddleware())

    # кнопкам під картками потрібна тільки сесія БД
    dp.callback_query.outer_middleware(DbSessionMiddleware())

    # Події «бота додали / прибрали» приходять окремим типом оновлення й
    # своїх мідлварів не успадковують — без цього рядка обробник не
    # отримав би сесію та впав би на першому ж додаванні в чат.
    dp.my_chat_member.outer_middleware(DbSessionMiddleware())

    # Якщо групу підвищили до супергрупи, поки бот був вимкнений, службове
    # повідомлення про це він не побачить. Тоді про зміну id ми дізнаємось
    # лише з помилки при надсиланні картки — і саме тоді її треба зберегти,
    # інакше обхід у пам'яті зникне з наступним перезапуском.
    notify.set_migration_sink(_persist_migration)

    # admin раніше за groups: інакше /fx_on спіймається як звичайний текст
    # Приватні діалоги — окремий роутер перед рештою: у них інші
    # правила доступу, і плутати їх із груповими не можна.
    # Картка клієнта — раніше за private: /fx_client інакше спіймав би
    # загальний обробник тексту в приваті.
    dp.include_router(client_card.router)
    dp.include_router(private.router)
    dp.include_router(membership.router)
    dp.include_router(admin.router)
    dp.include_router(tasks.router)
    dp.include_router(callbacks.router)
    dp.include_router(opflow.router)
    dp.include_router(manual.router)
    # Рахунки лишаються всередині CRM, поки не піднятий окремий бот.
    #
    # Два боти з однаковими обробниками на ту саму базу — це два діалоги
    # на одну людину й гонка за її станом. Тому вмикаємо тут рівно те,
    # чого немає там.
    if not settings.invoice_bot_token:
        invoice.set_card_redraw(desk.open_card)
        dp.include_router(invoice.router)
    # prompts і proof раніше за groups: відповідь на повідомлення бота —
    # не звичайний текст дошки, і groups його б просто проковтнув.
    # Обидва пропускають чуже далі через SkipHandler.
    dp.include_router(prompts.router)
    dp.include_router(proof.router)
    dp.include_router(groups.router)

    # Після роутерів: перехоплювач ловить те, що впало в них.
    errors.attach(dp, "CRM")
    return dp


async def main() -> None:
    if not settings.telegram_bot_token:
        log.error("bot.no_token", hint="впишіть TELEGRAM_BOT_TOKEN у .env")
        raise SystemExit(1)

    # Попередній перегляд посилань вимкнено для всіх повідомлень бота.
    #
    # Посилання трапляються в чужих даних: сайт платника в реквізитах,
    # адреса з картки заявки. Telegram підтягує під таке повідомлення
    # картку сайта — з чужим заголовком, рекламним текстом і картинкою.
    # На передперегляді рахунка вона відтіснила кнопки підтвердження, і
    # оператор просто не знайшов, чим створювати документ.
    #
    # Користі від цих карток немає ніде: бот показує робочі дані, а не
    # ділиться посиланнями.
    bot = Bot(
        token=settings.telegram_bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML,
                                     link_preview_is_disabled=True),
    )
    dp = build_dispatcher()

    # debouncer живе весь час роботи бота й доступний хендлерам через data
    debouncer = build_debouncer(bot)
    dp["debouncer"] = debouncer

    me = await bot.get_me()
    cards.remember_username(me.username or "")
    log.info("bot.started", username=me.username, id=me.id)

    # Шрифт рахунків перевіряємо одразу, а не при першому рахунку.
    # Підміна шрифта нічого не ламає видимо: PDF складеться, помилки не
    # буде, просто рядки опису налізуть на сусідню колонку — і побачить
    # це вже контрагент. Тому міряємо на старті й пишемо в лог.
    try:
        await asyncio.to_thread(invoices.layout.fonts)
    except Exception as exc:  # noqa: BLE001
        log.error("invoices.font_missing", error=str(exc))

    # Меню команд залежить від ролі чату, а ролі змінюються командою
    # /fx_role — тому розставляємо його на кожному старті, а не один раз
    # при налаштуванні.
    async with SessionFactory() as session:
        await commands.apply(bot, await chat_repo.list_all(session))

    # Словник живе в БД, а поповнюється і через код (seed.py), і через інтерфейс.
    # Без цієї синхронізації нові терміни з коду ніколи не дійшли б до системи:
    # міграція 003 залила словник один раз, і все дописане пізніше загубилось.
    async with db.session_scope() as session:
        await lexicon_repo.sync_seed(session)

    # догнати повідомлення, які лишились необробленими після минулого запуску
    await recover_pending(bot, debouncer)

    # сторож мовчання — окремим фоновим завданням
    watchdog_task = asyncio.create_task(watchdog.run(bot))

    # сторож сайтів — окремо від сторожа задач: у них різні цикли,
    # різні адресати й різні причини впасти
    monitor_task = asyncio.create_task(monitor.run(bot))

    # Зміни від бота рахунків (крок «выставить инвойс») — на дошки.
    resync_task = asyncio.create_task(resync.run(bot))

    # Ранкове зведення задач операторів (OPERATOR_DIGEST_AT).
    from services.bot import digest
    digest_task = asyncio.create_task(digest.run(bot))

    # Список типів оновлень рахуємо з зареєстрованих хендлерів, а не руками:
    # вручну легко забути callback_query, і тоді кнопки просто не працюють,
    # причому без жодної помилки в логах.
    used = dp.resolve_used_update_types()
    log.info("bot.subscribed", updates=used)

    try:
        # накопичені за час простою апдейти пропускаємо
        await bot.delete_webhook(drop_pending_updates=True)
        await dp.start_polling(bot, allowed_updates=used)
    finally:
        watchdog_task.cancel()
        monitor_task.cancel()
        resync_task.cancel()
        digest_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await watchdog_task
        with contextlib.suppress(asyncio.CancelledError):
            await monitor_task
        await debouncer.shutdown()
        await bot.session.close()
        await db.dispose()
        log.info("bot.stopped")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        pass
