"""Робота в приватному діалозі: доступ і ролі.

Дошки-групи замінюються особистими діалогами — кожен співробітник
відкриває бота й бачить свою дошку. Це знімає стару проблему (усі бачать
усі кнопки й тиснуть чужі) і створює нову: приватний діалог може відкрити
будь-хто, хто знає ім'я бота.

Тому доступ тут дозвільний, а не заборонний: нова людина за замовчуванням
не бачить нічого, а адміністратор отримує запит із кнопками. Це важлива
відмінність від старої схеми, де потрапляння в групу автоматично давало
права за фактом присутності.

Перший, хто відкриє бота, стає адміністратором — інакше видати першу роль
не було б кому. Момент навмисно гучний: і в лозі, і у відповіді людині.
"""

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from fxcore.enums import (
    OPERATION_CHOICES,
    STATUS_SHORT,
    next_stage,
    STAFF_ROLE_RU,
    DealStatus,
    StaffRole,
)
from fxcore import flow, oprecord
from fxcore.logging import get_logger
from fxcore.models.chat import TgChat
from fxcore.repositories import deal as deal_repo
from fxcore.repositories import staff as staff_repo
from services.bot import boards, cards, commands, desk, escalate, files, notify
from services.bot.handlers import invoice, manual, opflow, prompts, proof

log = get_logger("bot.private")

router = Router(name="private")
router.message.filter(F.chat.type == "private")


def _board(staff) -> str:
    """З якою дошкою працює ця людина.

    Було вписано рядком «SUPPORT» у кожному місці, де щось зберігалось.
    Для оператора це означало, що його дії підписувались як сапортівські:
    коментар лягав не на ту дошку, а ім'я в картці ставало «саппорт».
    """
    return "OPERATOR" if staff.acting is StaffRole.OPERATOR else "SUPPORT"


def _grant_keyboard(user_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Саппорт", callback_data=f"gr:{user_id}:SUPPORT"),
         InlineKeyboardButton(text="Оператор", callback_data=f"gr:{user_id}:OPERATOR")],
        [InlineKeyboardButton(text="Казначей", callback_data=f"gr:{user_id}:TREASURER"),
         InlineKeyboardButton(text="Руководитель", callback_data=f"gr:{user_id}:BOSS")],
        [InlineKeyboardButton(text="Отказать", callback_data=f"gr:{user_id}:NONE")],
    ])


@router.message(CommandStart())
async def on_start(message: Message, session: AsyncSession, bot: Bot,
                   command: CommandObject | None = None) -> None:
    user = message.from_user
    if user is None:
        return

    row = await staff_repo.ensure(session, user.id, user.full_name)

    # Перехід із групи операторів: кнопка «Открыть у себя в боте» — це
    # посилання t.me/<бот>?start=d<номер>. Telegram переносить людину
    # сюди й надсилає /start із цим хвостом; нам лишається показати ту
    # саму заявку, заради якої вона й прийшла.
    payload = (command.args or "") if command else ""
    if payload.startswith("d") and payload[1:].isdigit():
        if row.role is not StaffRole.NONE:
            deal = await deal_repo.get_by_id(session, int(payload[1:]))
            if deal is not None:
                # Сам «/start d123» людина не писала — його надіслав
                # Telegram за неї (див. on_open). Прибираємо, щоб у чаті
                # не копичились службові команди. Список теж прибираємо:
                # картка — останнє повідомлення, і Telegram уже опустив
                # чат униз, бо «людина щось надіслала».
                await notify.delete(bot, message.chat.id, message.message_id)
                if row.list_msg_id:
                    await notify.delete(bot, message.chat.id, row.list_msg_id)
                    row.list_msg_id = None
                await commands.attach_keys(bot, message.chat.id, row.acting)
                await desk.open_card(bot, session, row, deal, fresh=True)
                await staff_repo.clear_state(session, user.id)
                await session.commit()
                return
            await notify.flash(bot, message.chat.id,
                               "Эта заявка уже закрыта или удалена.")
            await session.commit()
            return

    # Перший запуск системи: адміністратора ще немає, і видати роль
    # нікому. Робимо адміном того, хто прийшов першим — іншого способу
    # почати не існує, а мовчазний глухий кут гірший.
    if row.role is StaffRole.NONE and not await staff_repo.has_admin(session):
        row.role = StaffRole.ADMIN
        await session.commit()
        log.warning("staff.bootstrap_admin", tg_user_id=user.id, name=user.full_name)
        await message.answer(
            "👑 <b>Вы администратор</b>\n"
            "<i>Вы первый, кто открыл бота, поэтому права выданы автоматически.</i>\n\n"
            "Теперь новые сотрудники будут появляться здесь как запросы доступа.\n"
            "Список: /fx_team")
        await commands.attach_keys(bot, message.chat.id, row.acting)
        return

    if row.role is StaffRole.NONE:
        await session.commit()
        await notify.flash(
            bot, message.chat.id,
            "🔒 Доступа пока нет. Запрос уже отправлен администратору, "
            "и ответ придёт сюда же, как только доступ выдадут.",
            seconds=60)
        await _ask_admins(bot, session, user.id, user.full_name)
        log.info("staff.access_requested", tg_user_id=user.id, name=user.full_name)
        return

    await session.commit()
    await notify.flash(bot, message.chat.id,
                       f"Вы в системе как {STAFF_ROLE_RU[row.role]}.")
    await commands.attach_keys(bot, message.chat.id, row.acting)


async def _ask_admins(bot: Bot, session: AsyncSession, user_id: int,
                      name: str | None) -> None:
    """Запит доступу — усім адміністраторам одразу.

    Одному могло б бути достатньо, але тоді доступ залежав би від того,
    чи він сьогодні дивиться в телефон. Перший, хто відповість, закриє
    питання; решта побачить, що воно вже вирішене.
    """
    for admin in await staff_repo.admins(session):
        try:
            await bot.send_message(
                admin.tg_user_id,
                f"🔑 <b>Запрос доступа</b>\n"
                f"{name or '—'} · <code>{user_id}</code>",
                reply_markup=_grant_keyboard(user_id),
            )
        except Exception as exc:  # noqa: BLE001
            log.info("staff.admin_unreachable", admin=admin.tg_user_id, error=str(exc))


@router.callback_query(F.data.startswith("gr:"))
async def on_grant(query: CallbackQuery, session: AsyncSession, bot: Bot) -> None:
    """Адміністратор видав або відхилив доступ."""
    if await staff_repo.role_of(session, query.from_user.id) is not StaffRole.ADMIN:
        await query.answer("Только для администратора", show_alert=True)
        return

    _, raw_id, raw_role = query.data.split(":", 2)
    user_id = int(raw_id)
    try:
        role = StaffRole(raw_role)
    except ValueError:
        await query.answer("Неизвестная роль", show_alert=True)
        return

    row = await staff_repo.set_role(session, user_id, role, by=query.from_user.id)
    if row is None:
        await query.answer("Человек не найден", show_alert=True)
        return
    await session.commit()

    await query.message.edit_text(
        f"🔑 {row.name or user_id} — <b>{STAFF_ROLE_RU[role]}</b>\n"
        f"<i>выдал: {query.from_user.full_name}</i>")
    await query.answer(STAFF_ROLE_RU[role])

    # Людині кажемо одразу: інакше вона сидітиме перед мовчазним ботом,
    # не знаючи, дали доступ чи ні.
    if role is StaffRole.NONE:
        await _tell(bot, user_id, "🔒 Доступ не выдан.")
    else:
        await _tell(bot, user_id,
                    f"✅ Доступ выдан: <b>{STAFF_ROLE_RU[role]}</b>.\n"
                    "<i>Кнопки для работы появились внизу экрана.</i>")
        await commands.attach_keys(bot, user_id, role)


async def _tell(bot: Bot, user_id: int, text: str) -> None:
    try:
        await bot.send_message(user_id, text)
    except Exception as exc:  # noqa: BLE001
        # Людина могла заблокувати бота — це не привід ламати видачу ролі
        log.info("staff.notify_failed", tg_user_id=user_id, error=str(exc))


# ── Дошка ───────────────────────────────────────────────────────────────

@router.message(F.text.in_(commands.KEY_ACTIONS))
async def on_key(message: Message, session: AsyncSession, bot: Bot) -> None:
    """Кнопка з нижньої клавіатури.

    Її натискання — звичайне повідомлення, і в приваті воно теж зайве:
    чат має лишатись таблицею задач, а не журналом натискань.
    """
    staff = await staff_repo.get(session, message.from_user.id)
    if staff is None or staff.role is StaffRole.NONE:
        await notify.flash(bot, message.chat.id, "🔒 Доступа нет.")
        return

    await notify.delete(bot, message.chat.id, message.message_id)
    action = commands.KEY_ACTIONS[message.text]

    if action == "tasks":
        # Список — це вихід із картки. Відкрита картка лишалась висіти над
        # ним, а сам список через неї не перевидавався вниз (desk.refresh
        # навмисно не смикає екран тому, хто працює з карткою). Тож
        # натискання виглядало як «нічого не сталось».
        await desk.close_card(bot, session, staff)
        await desk.refresh(bot, session, staff, bump=True, force=True)
        await session.commit()
        return

    if action == "new":
        if not await manual.may_create(session, staff.tg_user_id):
            await notify.flash(bot, message.chat.id, "Заводить заявки может саппорт.")
            return
        await manual.ask_chat(message, session, bot)
        return

    if action == "stages":
        # Етапи показуємо поверх самої таблиці, а не окремим повідомленням:
        # у чаті має лишатись одна таблиця, а не журнал того, що людина
        # відкривала. Якщо таблиці ще немає — спершу видаємо її.
        if staff.list_msg_id is None:
            await desk.refresh(bot, session, staff, bump=True, force=True)
            await session.commit()
        key, _ = desk.split_filter(staff.list_filter)
        if not await notify.edit_markup(bot, staff.tg_user_id, staff.list_msg_id,
                                        desk.stage_menu(key), "desk.stages"):
            # Таблицю могли видалити руками — тоді перевидаємо її цілком,
            # інакше кнопка мовчить, і виглядає це як зависання.
            await desk.refresh(bot, session, staff, bump=True, force=True)
            await session.commit()
        return

    if action == "find":
        sent = await message.answer(
            "🔍 <b>Как пользоваться поиском</b>\n"
            "Номер чата: <code>10</code> и <code>CL10</code> означают "
            "одно и то же. Близкие номера бот не путает: <code>CL10</code> и "
            "<code>CL110</code> это разные клиенты.\n"
            "Номер заявки целиком: <code>270826-01</code>.\n"
            "Или просто имя клиента.\n"
            "<i>Регистр значения не имеет. Поиск смотрит и среди "
            "выполненных заявок тоже.</i>",
            reply_markup=prompts.cancel_markup())
        await staff_repo.set_state(session, staff.tg_user_id, "find",
                                   prompt_msg_id=sent.message_id if sent else None)
        await session.commit()
        return

    if action == "invfind":
        # Рахунки не залежать від відкритої картки, тому кнопка стоїть до
        # перевірки нижче: питання «що ми виставляли цьому клієнту»
        # виникає саме тоді, коли жодної заявки на екрані немає.
        sent = await message.answer(
            "🧾 <b>Счета клиента</b>\n"
            "Напишите номер чата: <code>10</code> и <code>CL10</code> "
            "означают одно и то же.\n"
            "<i>Бот покажет последние счета этого клиента. Любой из них "
            "можно прислать заново, и это будет тот же файл, что уходил "
            "контрагенту.</i>",
            reply_markup=prompts.cancel_markup())
        await staff_repo.set_state(session, staff.tg_user_id, "inv_search",
                                   prompt_msg_id=sent.message_id if sent else None)
        await session.commit()
        return

    # Решта кнопок працює над карткою, яку людина щойно відкрила.
    # Без відкритої картки вони безадресні — і мовчати тут не можна:
    # людина натисне ще раз і вирішить, що бот завис.
    if staff.card_deal_id is None:
        await notify.flash(
            bot, message.chat.id, seconds=15,
            text="Сначала выберите заявку: нажмите «📋 Список заявок», "
                 "а потом на нужную строку в списке, и откроется её "
                 "карточка. Кнопки панели работают с открытой карточкой.")
        return

    deal = await deal_repo.get_by_id(session, staff.card_deal_id)
    if deal is None:
        await desk.close_card(bot, session, staff)
        await session.commit()
        await notify.flash(
            bot, message.chat.id, seconds=15,
            text="Эта заявка уже закрыта, и карточка убрана с экрана. "
                 "Найти её можно кнопкой «✅ Выполненные», и оттуда же "
                 "можно вернуть её в работу.")
        return

    await _act(bot, session, staff, deal, action, message,
               actor=message.from_user)


@router.callback_query(F.data.startswith("d:a:"))
async def on_card_action(query: CallbackQuery, session: AsyncSession,
                         bot: Bot) -> None:
    """Кнопка під карткою.

    Робить те саме, що кнопка панелі, і навмисно тим самим кодом: два
    входи в одну дію — це два місця, де вона згодом розійдеться.
    """
    staff = await staff_repo.get(session, query.from_user.id)
    if staff is None or staff.role is StaffRole.NONE:
        await query.answer("Доступа нет", show_alert=True)
        return

    _, _, action, raw_id = query.data.split(":", 3)
    deal = await deal_repo.get_by_id(session, int(raw_id))
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return

    # Кнопка під карткою — це і є вибір заявки. Без цього рядка дія
    # пішла б у ту картку, яку відкривали востаннє.
    staff.card_deal_id = deal.id
    staff.card_msg_id = query.message.message_id
    await _act(bot, session, staff, deal, action, query.message,
               actor=query.from_user)
    await session.commit()
    await query.answer()


async def _finish(bot: Bot, session: AsyncSession, staff, deal, action: str,
                  message: Message, actor=None) -> None:
    """«✅ Выполнена» / «❌ Провалена» під карткою.

    Закрили — картку прибираємо й перевидаємо список заявок унизу чату,
    щоб людина одразу була на ньому (26.10, просив замовник).
    """
    from services.bot.handlers import prompts as _pr

    if deal.status in DealStatus.terminal():
        await notify.flash(bot, message.chat.id, seconds=10,
                           text=f"Заявка {deal.public_no} уже закрыта.")
        await close_and_list(bot, session, staff)
        return

    # Простий режим, оператор: заявку не закриває, а віддає сапорту з
    # результатом. Остаточно закриває сапорт.
    if cards.simple() and staff.acting is StaffRole.OPERATOR \
            and action in ("done", "failnr"):
        if action == "failnr":
            await notify.delete(bot, message.chat.id, message.message_id)
            await staff_repo.clear_state(session, staff.tg_user_id)
        await opflow.operator_result(
            bot, session, deal, kind="done" if action == "done" else "fail",
            by=staff.name or (actor.full_name if actor else "—"),
            uid=staff.tg_user_id)
        await notify.flash(bot, message.chat.id, seconds=8,
                           text=f"{deal.public_no}: передано саппорту на проверку")
        await close_and_list(bot, session, staff)
        return

    if action == "done" and (owed := oprecord.debt(deal)) is not None:
        cur = f" {deal.from_currency}" if deal.from_currency else ""
        await message.answer(
            f"⚠️ <b>{deal.public_no}</b>: по заявке долг клиента "
            f"{opflow._money(owed)}{cur}. Всё равно закрыть?",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="Да, закрыть",
                                     callback_data=f"d:a:doneforce:{deal.id}"),
                InlineKeyboardButton(text="Отмена", callback_data="d:cancel"),
            ]]))
        return

    if action == "fail":
        sent = await message.answer(
            _pr.reason_text(deal, DealStatus.CLIENT_REFUSED.value),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="Без причины",
                                     callback_data=f"d:a:failnr:{deal.id}"),
                InlineKeyboardButton(text="Отмена", callback_data="d:cancel"),
            ]]))
        await staff_repo.set_state(session, staff.tg_user_id, "reason",
                                   deal_id=deal.id,
                                   field=DealStatus.CLIENT_REFUSED.value,
                                   prompt_msg_id=sent.message_id if sent else None)
        await session.commit()
        return

    target = (DealStatus.CLIENT_REFUSED if action == "failnr"
              else DealStatus.DONE)
    updated, refusal = await deal_repo.set_stage(
        session, deal.id, target,
        actor_name=(actor.full_name if actor else staff.name) or "—",
        board=_board(staff),
        actor_nick=actor.username if actor else None,
        actor_uid=actor.id if actor else staff.tg_user_id, force=True)
    if updated is None:
        await notify.flash(bot, message.chat.id, refusal or "Не получилось",
                           seconds=20)
        return
    if action in ("doneforce", "failnr"):
        # Питання (про борг чи причину) відпрацювало — прибираємо його.
        await notify.delete(bot, message.chat.id, message.message_id)
        await staff_repo.clear_state(session, staff.tg_user_id)
    await session.commit()
    await session.refresh(updated)
    await boards.sync(bot, session, updated)
    await session.commit()
    await notify.flash(bot, message.chat.id, seconds=8,
                       text=f"{updated.public_no}: {STATUS_SHORT[updated.status]}")
    await close_and_list(bot, session, staff)


async def close_and_list(bot: Bot, session: AsyncSession, staff) -> None:
    """Прибрати картку й поставити список заявок унизу чату."""
    await desk.close_card(bot, session, staff)
    await session.commit()
    await desk.refresh(bot, session, staff, bump=True)
    await session.commit()


async def _act(bot: Bot, session: AsyncSession, staff, deal, action: str,
               message: Message, actor=None) -> None:
    """Одна дія над відкритою заявкою.

    `actor` — той, хто натиснув. Окремо від `message`, бо кнопка під
    карткою приходить як натискання на ПОВІДОМЛЕННЯ БОТА: у нього
    `from_user` — сам бот, і все, що бралось звідти, було ботовим.
    Саме через це «Ответственный» лишався без ніка.
    """
    if action == "close":
        await desk.close_card(bot, session, staff)
        await staff_repo.clear_state(session, staff.tg_user_id)
        await session.commit()
        return

    if action in ("waiton", "waitoff"):
        on = action == "waiton"
        req = dict(deal.requisites or {})
        if on:
            req["_wait_in"] = True
            # Сапорт уже вирішив, що далі: результат оператора («вернул»,
            # «выполнил») більше не головне — у списку має стати «ЖДЕМ
            # ЗАХОД», а не «ВЕРНУЛ» (06.11, CL556).
            req.pop(cards.OP_RESULT, None)
        else:
            req.pop("_wait_in", None)
        deal.requisites = req
        await deal_repo.add_comment(
            session, deal.id,
            "💰 Ждём заход" if on else "✅ Деньги зашли",
            author_name=staff.name or (actor.full_name if actor else "—"),
            board=_board(staff))
        deal.revision += 1
        await session.commit()
        await session.refresh(deal)
        await boards.sync(bot, session, deal)
        await desk.open_card(bot, session, staff, deal)
        await desk.refresh(bot, session, staff)
        await session.commit()
        return

    if action in ("done", "doneforce", "fail", "failnr"):
        await _finish(bot, session, staff, deal, action, message, actor)
        return

    # Вкладені набори показуємо на самій картці й тимчасово: панель
    # статична й не вміє вкладеності, а тримати в ній шість станів
    # постійно — це та сама стіна кнопок, від якої замовник ішов.
    if action in ("status", "data"):
        build = cards.state_menu if action == "status" else cards.edit_menu
        await notify.edit_markup(bot, message.chat.id, staff.card_msg_id,
                                 build(deal), deal.public_no)
        return

    if action == "reopen":
        updated, refusal = await deal_repo.reopen(
            session, deal.id,
            actor_name=(actor.full_name if actor else staff.name) or "—")
        if updated is None:
            await notify.flash(bot, message.chat.id, refusal or "Не получилось",
                               seconds=20)
            return
        await session.commit()
        await session.refresh(updated)
        await boards.sync(bot, session, updated)
        await desk.open_card(bot, session, staff, updated)
        await desk.refresh(bot, session, staff, bump=True)
        await session.commit()
        await notify.flash(
            bot, message.chat.id, seconds=15,
            text=f"Заявка {updated.public_no} снова в работе и вернулась "
                 f"в список активных заявок.")
        return

    if action == "invoice":
        await invoice.begin(bot, session, staff, deal, message)
        return

    if action == "tosup" and cards.simple():
        if deal.status in DealStatus.terminal():
            await close_and_list(bot, session, staff)
            return
        await opflow.operator_result(
            bot, session, deal, kind="back",
            by=staff.name or (actor.full_name if actor else "—"),
            uid=staff.tg_user_id)
        await notify.flash(bot, message.chat.id, seconds=8,
                           text=f"{deal.public_no}: вернули саппорту")
        await close_and_list(bot, session, staff)
        return

    if action == "tosup":
        if staff.acting is not StaffRole.OPERATOR:
            await notify.flash(
                bot, message.chat.id, seconds=15,
                text="Вернуть заявку саппорту может только оператор, "
                     "это его кнопка. Вы сейчас работаете в другой роли.")
            return
        if not deal.at_operator:
            await notify.flash(
                bot, message.chat.id, seconds=15,
                text="Эта заявка и так у саппорта: оператору её ещё не "
                     "передавали либо он её уже вернул. Возвращать нечего.")
            return
        await deal_repo.hand_back(session, deal, actor_name=staff.name or "—")
        await session.commit()
        await session.refresh(deal)
        await boards.sync(bot, session, deal)
        await desk.open_card(bot, session, staff, deal)
        await desk.refresh(bot, session, staff)
        await session.commit()
        return

    if action == "proof":
        if staff.acting is not StaffRole.OPERATOR:
            # Підпис кнопки — звичайний текст, його може набрати будь-хто.
            # Єдине місце, звідки бот пише клієнту, має бути закрите не
            # тим, що кнопки не видно, а перевіркою.
            await notify.flash(
                bot, message.chat.id, seconds=15,
                text="Писать в чат клиента может только оператор. Если "
                     "нужно что-то отправить, передайте задачу оператору "
                     "кнопкой «Задача оператору».")
            return
        if deal.sent_to_client_at is not None:
            await notify.flash(
                bot, message.chat.id,
                f"По заявке {deal.public_no} клиенту уже отправляли "
                f"сообщение. Повторно бот не шлёт, чтобы не задваивать "
                f"выдачу. Если нужно написать ещё раз, напишите в чат "
                f"клиента сами.", seconds=25)
            return
        sent = await message.answer(prompts.proof_text(deal),
                                    reply_markup=prompts.cancel_markup())
        await staff_repo.set_state(session, staff.tg_user_id, "proof",
                                   deal_id=deal.id,
                                   prompt_msg_id=sent.message_id if sent else None)
        await session.commit()
        return

    if action == "stage":
        nxt = next_stage(_board(staff), deal.status)
        if nxt is None:
            await notify.flash(
                bot, message.chat.id,
                "У этой заявки нет автоматического следующего шага: "
                "дальше её нужно закрыть или поставить на паузу вручную. "
                "Нажмите «⏹ Статус заявки» внизу экрана, там есть "
                "«Выполнена», «Пауза», «Проблема», «Консультация» "
                "и «Провалена».",
                seconds=20)
            return
        updated, refusal = await deal_repo.set_stage(
            session, deal.id, nxt[1],
            actor_name=(actor.full_name if actor else staff.name) or "—",
            board=_board(staff),
            actor_nick=actor.username if actor else None,
            actor_uid=actor.id if actor else staff.tg_user_id)
        if updated is None:
            await notify.flash(bot, message.chat.id, refusal or "Не получилось")
            return
        await session.commit()
        await session.refresh(updated)
        await boards.sync(bot, session, updated)

        # Виконану заявку прибираємо з очей. Картка закритої задачі —
        # це запрошення продовжити роботу, якої вже немає: людина бачить
        # кнопки й тисне їх, а бот відмовляє. Заявка лишається в списку
        # закритих за сьогодні, тобто нікуди не пропадає.
        if updated.status in DealStatus.terminal():
            await desk.close_card(bot, session, staff)
            await notify.flash(
                bot, message.chat.id, seconds=12,
                text=f"Заявка {updated.public_no} теперь "
                     f"«{STATUS_SHORT[updated.status]}». Карточка свёрнута, "
                     f"а сама заявка стоит внизу списка зачёркнутой. "
                     f"Открыть её заново можно оттуда.")
        else:
            await desk.open_card(bot, session, staff, updated)
        await desk.refresh(bot, session, staff)
        await session.commit()
        return

    if action == "ppfix":
        from services.bot import paypal_live
        sent = await message.answer(paypal_live.fix_prompt(deal),
                                    reply_markup=prompts.cancel_markup())
        await staff_repo.set_state(session, staff.tg_user_id, "pp_fix",
                                   deal_id=deal.id,
                                   prompt_msg_id=sent.message_id if sent else None)
        await session.commit()
        return

    if action in ("comment", "task"):
        text = (prompts.comment_text(deal) if action == "comment"
                else prompts.prompt_text(deal))
        sent = await message.answer(text,
                                    reply_markup=prompts.cancel_markup())
        await staff_repo.set_state(session, staff.tg_user_id, action,
                                   deal_id=deal.id,
                                   prompt_msg_id=sent.message_id if sent else None)
        await session.commit()


@router.callback_query(F.data.startswith("d:l:"))
async def on_filter(query: CallbackQuery, session: AsyncSession, bot: Bot) -> None:
    """Перемикання фільтра. Запам'ятовується на людину."""
    staff = await staff_repo.get(session, query.from_user.id)
    if staff is None or staff.role is StaffRole.NONE:
        await query.answer("Доступа нет", show_alert=True)
        return

    # Зміна фільтра завжди повертає на першу сторінку: людина шукає
    # інший зріз, а не те саме місце в іншому зрізі.
    staff.list_filter = query.data[len("d:l:"):]
    staff.list_msg_id = query.message.message_id
    await desk.refresh(bot, session, staff)
    await session.commit()
    await query.answer()


@router.callback_query(F.data == "rm:hide")
async def on_hide_remind(query: CallbackQuery, session: AsyncSession,
                         bot: Bot) -> None:
    """Прибрати нагадування.

    Через пів години прийде наступне, якщо привід лишиться, — кнопка
    прибирає повідомлення, а не вимикає нагадування. Це навмисно: людина
    ховає те, що вже прочитала, а не відмовляється знати про застряглі
    заявки.
    """
    staff = await staff_repo.get(session, query.from_user.id)
    if staff is not None:
        staff.remind_msg_id = None
        await session.commit()
    await notify.delete(bot, query.message.chat.id, query.message.message_id)
    await query.answer()


# Сторінок більше немає — увесь список одним екраном. Обробники «d:g:»
# і «d:noop» жили саме під стрілки й пішли разом із ними. Старі кнопки
# могли лишитись у вже надісланих повідомленнях, але вони перемалюються
# при першому ж оновленні дошки.


@router.callback_query(F.data.startswith("d:o:"))
async def on_open(query: CallbackQuery, session: AsyncSession, bot: Bot) -> None:
    """Відкрити картку задачі окремим повідомленням."""
    staff = await staff_repo.get(session, query.from_user.id)
    if staff is None or staff.role is StaffRole.NONE:
        await query.answer("Доступа нет", show_alert=True)
        return

    deal = await deal_repo.get_by_id(session, int(query.data[len("d:o:"):]))
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return

    # Картка стає на місце натиснутого списку. Прокрутити чат за людину
    # Telegram боту не дає; посилання-обхід через /start відкривало
    # браузер на Маку, тож від нього відмовились.
    await desk.open_card(bot, session, staff, deal,
                         into=query.message.message_id)
    await staff_repo.clear_state(session, query.from_user.id)
    await session.commit()
    await query.answer(deal.public_no)


@router.callback_query(F.data == "d:cancel")
async def on_cancel_prompt(query: CallbackQuery, session: AsyncSession,
                           bot: Bot) -> None:
    """Вийти із запиту, нічого не змінивши.

    Прибираємо саме питання, а не картку: людина відмовилась відповідати,
    а не закрити заявку. Стан теж знімаємо — інакше наступний написаний
    нею рядок пішов би у скасований запит.
    """
    await staff_repo.clear_state(session, query.from_user.id)
    await session.commit()
    await notify.delete(bot, query.message.chat.id, query.message.message_id)
    await query.answer("Отменено")


@router.callback_query(F.data == "d:x")
async def on_close_card(query: CallbackQuery, session: AsyncSession,
                        bot: Bot) -> None:
    """Прибрати картку. Таблиця лишається єдиним постійним повідомленням."""
    staff = await staff_repo.get(session, query.from_user.id)
    if staff is not None:
        await desk.close_card(bot, session, staff)
    await staff_repo.clear_state(session, query.from_user.id)
    await session.commit()
    await query.answer()


@router.message(Command("fx_team"))
async def cmd_team(message: Message, session: AsyncSession, bot: Bot) -> None:
    """Хто в системі і з якими правами."""
    if await staff_repo.role_of(session, message.from_user.id) is not StaffRole.ADMIN:
        await notify.flash(bot, message.chat.id, "Команда для администратора.")
        return

    rows = await staff_repo.all_rows(session)
    if not rows:
        await notify.flash(bot, message.chat.id, "Пока никого.")
        return

    lines = ["<b>Команда</b>"]
    for role in (StaffRole.ADMIN, StaffRole.BOSS, StaffRole.TREASURER,
                 StaffRole.SUPPORT, StaffRole.OPERATOR, StaffRole.NONE):
        group = [r for r in rows if r.role is role]
        if not group:
            continue
        lines.append("")
        lines.append(f"<b>{STAFF_ROLE_RU[role].capitalize()}</b> — {len(group)}")
        for r in group[:30]:
            lines.append(f"  {r.name or '—'} · <code>{r.tg_user_id}</code>")

    lines.append("")
    lines.append("<i>Выдать или снять доступ: /fx_grant &lt;id&gt; "
                 "support|operator|treasurer|boss|admin|none</i>")
    await notify.flash(bot, message.chat.id, "\n".join(lines), seconds=60)


@router.message(Command("fx_grant"))
async def cmd_grant(message: Message, session: AsyncSession, bot: Bot) -> None:
    """Видати роль руками — коли запит уже загубився у стрічці."""
    if await staff_repo.role_of(session, message.from_user.id) is not StaffRole.ADMIN:
        await notify.flash(bot, message.chat.id, "Команда для администратора.")
        return

    parts = (message.text or "").split()
    if len(parts) < 3:
        await notify.flash(
            bot, message.chat.id,
            "/fx_grant <id> support|operator|treasurer|boss|admin|none\n"
            "ID видно в /fx_team", seconds=30)
        return

    try:
        user_id = int(parts[1])
        role = StaffRole(parts[2].strip().upper())
    except ValueError:
        await notify.flash(bot, message.chat.id,
                           "Не понял. Пример: /fx_grant 100200300 support")
        return

    row = await staff_repo.set_role(session, user_id, role, by=message.from_user.id)
    if row is None:
        await notify.flash(bot, message.chat.id,
                           "Такого человека бот ещё не видел. Пусть он "
                           "сначала откроет бота и нажмёт «Start», после "
                           "этого доступ выдастся.", seconds=20)
        return
    await session.commit()

    await notify.flash(bot, message.chat.id,
                       f"✅ {row.name or user_id} — {STAFF_ROLE_RU[role]}")
    if role is not StaffRole.NONE:
        await _tell(bot, user_id,
                    f"✅ Доступ выдан: <b>{STAFF_ROLE_RU[role]}</b>.")
        await commands.attach_keys(bot, user_id, role)


def _attachment(message: Message) -> dict | None:
    """Фото або документ із повідомлення — у вигляді, придатному для JSON."""
    if message.photo:
        return {"id": message.photo[-1].file_id, "kind": "photo"}
    if message.document:
        return {"id": message.document.file_id, "kind": "document"}
    return None


async def _proof_preview(bot: Bot, session: AsyncSession, deal, body: str,
                         message: Message) -> bool:
    """Показати, що саме й куди піде клієнту.

    Передперегляд однаковий для групи й для привату — і функція, що його
    малює, теж одна. Це не економія рядків: підтвердження клієнту єдине
    місце, де помилка не відкочується, і два описи того самого екрана
    рано чи пізно розійшлися б саме тут.
    """
    file_id = kind = None
    if message.photo:
        file_id, kind = message.photo[-1].file_id, "photo"
    elif message.document:
        file_id, kind = message.document.file_id, "document"

    if not body and not file_id:
        await notify.flash(
            bot, message.chat.id, seconds=15,
            text="Сообщение пустое, отправлять клиенту нечего. Напишите "
                 "текст или пришлите фото либо файл.")
        return False

    client = (await session.execute(
        select(TgChat).where(TgChat.id == deal.chat_id)
    )).scalar_one_or_none()
    if client is None:
        await notify.flash(
            bot, message.chat.id, seconds=15,
            text="Клиентский чат для этой заявки не найден, отправлять "
                 "некуда. Возможно, бота удалили из чата.")
        return True

    deal.operator_proof = body or None
    deal.proof_file_id = file_id
    deal.proof_kind = kind
    await session.commit()

    await message.answer(proof.preview_text(deal, client.title, body or None,
                                            bool(file_id)),
                         reply_markup=proof.preview_markup(deal))
    log.info("proof.preview", deal=deal.public_no, has_file=bool(file_id),
             to_chat=client.tg_chat_id, private=True)
    return True


@router.message(F.photo | F.document)
async def on_media(message: Message, session: AsyncSession, bot: Bot) -> None:
    """Фото або файл у приватному чаті з ботом.

    Куди він іде:
      • бот чекає задачу оператору — файл до задачі;
      • бот чекає підтвердження клієнту — це підтвердження;
      • бот чекає коментар або просто відкрита картка — файл до заявки:
        лягає на картку й одразу йде другій стороні.

    Доти файл приймався лише до задачі й підтвердження, а в усіх інших
    випадках бот відповідав, що не знає, до якої заявки він належить, —
    навіть коли картка була відкрита просто над ним.
    """
    staff = await staff_repo.get(session, message.from_user.id)
    if staff is None or staff.role is StaffRole.NONE:
        return

    state = await staff_repo.get_state(session, message.from_user.id)
    deal_id = (state.deal_id if state is not None and state.deal_id
               else staff.card_deal_id)
    deal = await deal_repo.get_by_id(session, deal_id) if deal_id else None
    if deal is None:
        await notify.flash(
            bot, message.chat.id, seconds=20,
            text="Откройте заявку из списка и пришлите файл ещё раз, "
                 "тогда он прикрепится к ней.")
        return

    kind = state.kind if state is not None else None

    if kind == "task":
        if not await _apply(bot, session, staff, state, deal,
                            (message.caption or "").strip(), message):
            return
    elif kind == "proof":
        if not await _proof_preview(bot, session, deal,
                                    (message.caption or "").strip(), message):
            return
    else:
        await _file_to_deal(bot, session, staff, deal, message)

    if state is not None and state.prompt_msg_id:
        await notify.delete(bot, message.chat.id, state.prompt_msg_id)
    await notify.delete(bot, message.chat.id, message.message_id)
    await staff_repo.clear_state(session, message.from_user.id)
    await session.commit()


async def _file_to_deal(bot: Bot, session: AsyncSession, staff, deal,
                        message: Message) -> None:
    """Файл до заявки: на картку, коментарем — і другій стороні."""
    from services.bot.handlers import opflow

    who = message.from_user.full_name if message.from_user else "—"
    note = (message.caption or "").strip()
    # Крок «Нужно выставить инвойс клиенту»: PDF у картці і є цей
    # інвойс — він закриває крок.
    step = flow.current(deal)
    invoice = step is not None and step.code in flow.FILE_STEPS \
        and flow.may_press(step, staff.role)
    row = files.add(deal, files.of(message), by=who,
                    purpose=files.INVOICE if invoice else files.COMMENT,
                    note=note)
    name = row.get("name") or ("фото" if row["kind"] == "photo" else "файл")
    await deal_repo.add_comment(session, deal.id,
                                f"📎 {name}" + (f": {note}" if note else ""),
                                author_name=who, board=_board(staff))
    deal.revision += 1
    await session.commit()
    await session.refresh(deal)
    await boards.sync(bot, session, deal)
    await session.commit()

    if staff.acting is StaffRole.OPERATOR:
        # Від оператора — сапорту, у приват.
        await opflow.tell_support(bot, session, deal,
                                  f"📎 {who} приложил {name}",
                                  skip=staff.tg_user_id, file=row)
    elif deal.at_operator:
        # Від сапорта — на дошку операторів, під картку.
        await files.to_board(bot, session, deal, row,
                             files.caption(deal, row, head=(
                                 "инвойс клиента, платить по нему"
                                 if invoice and step.code == flow.INVOICE_IN
                                 else "к заявке")))
    if invoice and step.code == flow.INVOICE_OUT:
        await opflow._move(bot, session, deal, "🧾 Инвойс клиенту выставлен",
                           by=staff.tg_user_id)
        await opflow.preview_file(bot, session, deal, message.chat.id,
                                  files.of(message))
    elif invoice:
        await opflow._move(bot, session, deal, "📄 Инвойс клиента получен",
                           by=staff.tg_user_id)
    if staff.card_deal_id == deal.id:
        await desk.open_card(bot, session, staff, deal)
    log.info("deal.file", deal=deal.public_no, by=who, kind=row["kind"],
             invoice=invoice)


# ── Відповідь звичайним повідомленням ────────────────────────────────────

@router.message(F.text & ~F.text.startswith("/"))
async def on_text(message: Message, session: AsyncSession, bot: Bot) -> None:
    """Людина написала текст — дивимось, чого ми від неї чекали.

    Стоїть останнім у роутері: усе, що мало обробитись раніше — команди,
    кнопки панелі — туди й пішло. Сюди доходить лише вільний текст.

    Якщо ми нічого не питали, мовчати не можна: людина написала боту й
    має розуміти, що він її почув, але не зрозумів.
    """
    staff = await staff_repo.get(session, message.from_user.id)
    if staff is None or staff.role is StaffRole.NONE:
        return

    state = await staff_repo.get_state(session, message.from_user.id)
    if state is None and await _record_into_card(bot, session, staff, message):
        return
    if state is None:
        await notify.flash(
            bot, message.chat.id,
            "Бот не понял это сообщение, потому что он ничего у вас "
            "сейчас не спрашивал. Чтобы начать работу, нажмите "
            "«📋 Список заявок» внизу экрана и выберите заявку.",
            seconds=15)
        return

    # Підтвердження оплати бот чекає в групі операторів, а не тут.
    #
    # Стан один на людину, і якщо не сказати цього вголос, оператор
    # напише хеш у приват, нічого не станеться, і він вирішить, що бот
    # зламався.
    if state.kind == "opproof":
        await notify.flash(
            bot, message.chat.id, seconds=20,
            text="Подтверждение для клиента бот ждёт в группе операторов, "
                 "там, где вы нажали «Оплачено». Там же оно и останется "
                 "как доказательство оплаты.")
        return

    # Рахунок переїхав у окремий бот, а стан лишився спільним: обидва
    # боти дивляться в одну базу. Мовчати тут не можна — людина вставила
    # дані й чекає, а відповідає їй інший бот.
    from fxcore.config import settings
    if state.kind.startswith("inv_") and settings.invoice_bot_token:
        await notify.flash(
            bot, message.chat.id, seconds=25,
            text="Счёт бот оформляет в отдельном диалоге, там, где вы "
                 "нажали «Выставить инвойс». Напишите это сообщение там.")
        return

    # Пошук — єдиний стан без заявки: вона ще не обрана, її й шукають.
    # Тому він стоїть до перевірки нижче, яка вимагає відкриту картку.
    if state.kind == "find":
        # Довжина колонки в базі — тридцять два символи разом із «q:».
        # Довший запит однаково нічого не знайде: номер має дев'ять
        # символів, назва чату — до двадцяти.
        staff.list_filter = "q:" + (message.text or "").strip()[:30]
        if state.prompt_msg_id:
            await notify.delete(bot, message.chat.id, state.prompt_msg_id)
        await notify.delete(bot, message.chat.id, message.message_id)
        await staff_repo.clear_state(session, message.from_user.id)
        await desk.refresh(bot, session, staff, bump=True, force=True)
        await session.commit()
        return

    body = (message.text or "").strip()

    # Кроки виставлення рахунка заявки не потребують.
    #
    # Вони живуть своєю чернеткою в пам'яті, і заявка їм потрібна рівно в
    # кінці — щоб дописати коментар. Перевірка нижче вимагала її на
    # кожному кроці, і будь-який рахунок, у якого заявку встигли закрити
    # чи видалити, глух: людина вставляє платника, а бот відповідає
    # «заявка не найдена» й мовчки скидає діалог. Переробка рахунка
    # тижневої давнини не працювала з тієї ж причини.
    if state.kind == manual.NEW_CHAT:
        # Новая заявка: номер чату вручну (manual.on_chat_number).
        if await manual.on_chat_number(bot, session, staff, message, body):
            if state.prompt_msg_id:
                await notify.delete(bot, message.chat.id, state.prompt_msg_id)
            await notify.delete(bot, message.chat.id, message.message_id)
            await staff_repo.clear_state(session, message.from_user.id)
            await session.commit()
        return

    if state.kind.startswith("inv_"):
        invoice.start_text_step()
        done = await _apply(bot, session, staff, state, None, body, message)
        await invoice.drop_leftover(bot)
        if done:
            # Питання бот міг уже перетворити на наступний екран (список
            # знайдених рахунків тощо): тоді воно живе, і видаляти не можна.
            if state.prompt_msg_id and not invoice.kept(state.prompt_msg_id):
                await notify.delete(bot, message.chat.id, state.prompt_msg_id)
            await notify.delete(bot, message.chat.id, message.message_id)
            await staff_repo.clear_state(session, message.from_user.id)
            await session.commit()
        return

    deal = await deal_repo.get_by_id(session, state.deal_id) if state.deal_id else None
    if deal is None:
        await staff_repo.clear_state(session, message.from_user.id)
        await session.commit()
        await notify.flash(bot, message.chat.id, "Заявка не найдена, возможно её уже закрыли или удалили.")
        return

    handled = await _apply(bot, session, staff, state, deal, body, message)
    if not handled:
        return

    # Прибираємо і питання, і відповідь: обидва відпрацювали, а результат
    # уже видно в картці. Інакше чат перетворюється на журнал уточнень.
    if state.prompt_msg_id:
        await notify.delete(bot, message.chat.id, state.prompt_msg_id)
    await notify.delete(bot, message.chat.id, message.message_id)

    await staff_repo.clear_state(session, message.from_user.id)
    await session.commit()
    if state.kind == "reason" and deal is not None:
        await session.refresh(deal)
        if (deal.status in DealStatus.terminal()
                or (deal.requisites or {}).get(cards.OP_RESULT)):
            # Закрили з причиною — картка геть, список унизу чату.
            await close_and_list(bot, session, staff)
            return
    await desk.refresh(bot, session, staff)
    await session.commit()


async def _record_into_card(bot: Bot, session: AsyncSession, staff,
                            message: Message) -> bool:
    """Текст без питання від бота — запис у відкриту картку, якщо вона його чекає.

    Крок-запис («нужны курс и тариф», «нужен кошелёк») доти можна було
    закрити лише відповіддю на картку в групі операторів. Сапорт працює в
    особистому чаті з ботом, групи в нього немає — і його крок-запис
    закрити було нічим: бот відповідав «не понял».

    Тепер у приваті досить просто написати, поки відкрита картка, чий
    поточний крок чекає тексту. Нічого більше сюди не потрапляє: якщо
    картка нічого не чекає, бот, як і раніше, каже, що не зрозумів.
    """
    body = (message.text or "").strip()
    if not body or not staff.card_deal_id:
        return False
    deal = await deal_repo.get_by_id(session, staff.card_deal_id)
    if deal is None or deal.status in DealStatus.terminal():
        return False
    # Пополнение Payoneer: список інвойсів клієнта (з поштою) — на картку.
    if (n := await opflow.add_invoices(bot, session, deal, body,
                                       who=staff.name or "—", board=_board(staff))):
        await notify.delete(bot, message.chat.id, message.message_id)
        await notify.flash(bot, message.chat.id, seconds=10,
                           text=f"💳 {deal.public_no}: инвойсов добавлено: {n}")
        await session.commit()
        return True
    # Крок грошей, а людина написала число — стільки й зайшло.
    now = flow.current(deal)
    money_step = (now if now is not None and now.asks == "money"
                  else flow.money_ahead(deal))
    if (money_step is not None and (part := opflow._plain_amount(body))
            and flow.may_press(money_step, staff.role)):
        await notify.delete(bot, message.chat.id, message.message_id)
        await opflow.credit(bot, session, deal, staff, part, message.chat.id)
        await session.commit()
        return True
    # Висить борг, а людина написала число — це доплата (як відповідь
    # на картку в групі операторів).
    if oprecord.debt(deal) is not None and (part := opflow._plain_amount(body)):
        said = await opflow.pay_debt(bot, session, deal, who=staff.name or "—",
                                     uid=staff.tg_user_id, acting=staff.acting,
                                     amount=part)
        await notify.delete(bot, message.chat.id, message.message_id)
        await notify.flash(bot, message.chat.id, text=said, seconds=12)
        await session.commit()
        return True
    step = flow.current(deal)
    if (step is not None or oprecord.debt(deal) is not None) \
            and (oprecord.is_plus(body) or opflow.plus_sum(deal, body)):
        # «+» при відкритій картці — «отримано» (див. opflow.plus).
        said = await opflow.plus(bot, session, deal, staff)
        await notify.delete(bot, message.chat.id, message.message_id)
        await notify.flash(bot, message.chat.id, text=said, seconds=12)
        await session.commit()
        return True
    if step is None or not (step.writes or step.accepts):
        return False
    # Чужий крок-запис текстом не закриваємо: сапорт, який щось написав
    # при відкритій картці Продажи БН, не має «вписати компанію й тариф»
    # замість оператора. Виняток — спільні кроки (shared).
    if not (step.shared or step.actor is None or step.actor is staff.acting
            or staff.acting is StaffRole.ADMIN):
        # Доти бот відповідав «не понял, я ничего не спрашивал», хоча
        # картка відкрита й чекає саме такого запису — тільки від іншої
        # ролі. Кажемо прямо, чий це крок.
        who = "оператор" if step.actor is StaffRole.OPERATOR else "саппорт"
        await notify.flash(
            bot, message.chat.id, seconds=20,
            text=(f"{deal.public_no}: сейчас шаг «{step.title}», его отмечает "
                  f"{who}. Ваше сообщение не записано. Если это нужно "
                  f"передать, нажмите «Комментарий к сделке»."))
        await notify.delete(bot, message.chat.id, message.message_id)
        return True

    warn = await opflow.record(bot, session, deal, staff, body,
                               chat_id=message.chat.id)
    await notify.delete(bot, message.chat.id, message.message_id)
    if warn == opflow.PREVIEW:
        await session.commit()
        return True
    await notify.flash(bot, message.chat.id, seconds=20 if warn else 8,
                       text=(f"✍️ Записано в {deal.public_no} комментарием. {warn}"
                             if warn else f"✍️ Записано в {deal.public_no}"))
    await session.commit()
    return True


async def _apply(bot: Bot, session: AsyncSession, staff, state, deal,
                 body: str, message: Message) -> bool:
    """Застосувати відповідь. False — якщо текст не підійшов і чекаємо ще."""
    who = message.from_user.full_name if message.from_user else "—"
    nick = message.from_user.username if message.from_user else None
    uid = message.from_user.id if message.from_user else None

    if state.kind == "comment":
        if not body or body.lower() in prompts.SKIP:
            return True
        # Посилання платникам PayPal, написані коментарем у картку.
        if (deal.requisites or {}).get("_payers"):
            from services.bot import paypal_live
            paypal_live.links_from_card(deal, body, None)
        await deal_repo.add_comment(session, deal.id, body, author_name=who,
                                    board=_board(staff), human=True)
        deal.revision += 1
        # Коментар оператора — сапорту сповіщенням: у нього картка
        # оновлюється тихо, і без цього рядка він дізнався б про запис,
        # лише відкривши її сам.
        if staff.acting is StaffRole.OPERATOR:
            await opflow.tell_support(bot, session, deal,
                                      f"💬 {who}: {body[:300]}",
                                      skip=staff.tg_user_id)
        elif staff.acting is StaffRole.SUPPORT:
            await opflow.tell_operator(bot, session, deal,
                                       f"💬 {who}: {body[:300]}",
                                       skip=staff.tg_user_id)

    elif state.kind == "task":
        # Задача — не одноразова. Її переписують скільки завгодно разів і
        # докладають файли; кожна нова версія замінює стару на картці, а
        # оператор отримує «Задачу изменили» з новим текстом і новими
        # файлами. Доти файл був лише один, а другий бот відкидав.
        had_task = bool(deal.operator_task_text)
        attached = files.of(message)
        new_files = []
        if attached is not None:
            new_files.append(files.add(
                deal, attached, by=who, purpose=files.TASK,
                note=(message.caption or "").strip()))
        text = body or (message.caption or "").strip()
        if text and text.lower() in prompts.SKIP:
            text = ""
        if not text and attached is not None and not had_task:
            text = "(файл)"

        if text or new_files:
            # Через репозиторій, а не полем: передача заявки оператору
            # має ще й знімати позначку «повернуто сапорту», інакше
            # повторна передача нічого б не змінила.
            await deal_repo.hand_to_operator(
                session, deal, text or deal.operator_task_text,
                actor_name=who, actor_nick=nick, actor_uid=uid)
            await session.commit()
            chat = (await session.execute(
                select(TgChat).where(TgChat.id == deal.chat_id)
            )).scalar_one_or_none()
            await escalate.to_operator(
                bot, session, deal, chat.title if chat else "—", who,
                client_url=(cards.chat_link(chat.tg_chat_id, deal.source_msg_tg_id)
                            if chat else None),
                edited=had_task, new_files=new_files)
        else:
            deal.revision += 1

    elif state.kind == "field":
        value, error = prompts.parse_field(state.field, body)
        if error:
            await notify.flash(bot, message.chat.id, error)
            return False
        updated, refusal = await deal_repo.set_field(
            session, deal.id, state.field, value, actor_name=who)
        if updated is None:
            await notify.flash(bot, message.chat.id, refusal or "Не получилось")
            return False
        if (state.field == "tariff" and value is not None
                and (updated.requisites or {}).get("_payers") is not None):
            # Пачка PayPal: тариф із картки — перерахувати «К выплате».
            from services.bot import paypal_live
            await paypal_live.set_tariff(session, updated, value)
        if state.field == "tariff" and value is not None:
            from fxcore.repositories import tariff as tariff_repo
            await tariff_repo.note(session, updated, source="card",
                                   text=f"Тариф в карточке: {body}",
                                   author=who)

    elif state.kind == "reason":
        try:
            target = DealStatus(state.field)
        except (ValueError, TypeError):
            return True
        if (cards.simple() and staff.acting is StaffRole.OPERATOR
                and target is DealStatus.CLIENT_REFUSED):
            # Оператор «не смог» — причина йде сапорту, заявка не закривається.
            await opflow.operator_result(
                bot, session, deal, kind="fail", by=who, uid=uid,
                reason=body.strip() or None)
            return True
        updated, refusal = await deal_repo.set_stage(
            session, deal.id, target, actor_name=who, board=_board(staff),
            actor_nick=nick, actor_uid=uid, reason=body[:500] or None,
            force=cards.simple() and target in DealStatus.terminal())
        if updated is None:
            await notify.flash(bot, message.chat.id, refusal or "Не получилось")
            return False

    elif state.kind in (opflow.PAYIN_NEW, opflow.PAYIN_LABEL,
                        opflow.MONEY, opflow.CLIENT_REQ):
        # Кроки операції прибирають за собою одразу, а не після
        # завершення: між реквізитами й питанням «запамʼятати?» інакше
        # висіли б обидва питання й відповідь між ними.
        step = {
            opflow.PAYIN_NEW: opflow.on_payin_text,
            opflow.PAYIN_LABEL: opflow.on_payin_label,
            opflow.MONEY: opflow.on_money,
            opflow.CLIENT_REQ: opflow.on_client_req,
        }[state.kind]
        done = await step(bot, session, staff, message, body)
        await opflow.consume(bot, message, state)
        return done

    elif state.kind == "inv_notes":
        return await invoice.on_notes(bot, session, staff, message, body)

    elif state.kind == "inv_bank":
        return await invoice.on_bank(bot, session, staff, message, body)

    elif state.kind == "inv_label":
        return await invoice.on_label(bot, session, staff, message, body)

    elif state.kind == "inv_client":
        return await invoice.on_client(bot, session, staff, message, body)

    elif state.kind == "inv_find":
        return await invoice.on_client_find(bot, session, staff, message, body)

    elif state.kind == "inv_details":
        return await invoice.on_client_details(bot, session, staff, message,
                                               body)

    elif state.kind == "inv_date":
        return await invoice.on_date(bot, session, staff, message, body)

    elif state.kind == "inv_number":
        return await invoice.on_number(bot, session, staff, message, body)

    elif state.kind == "inv_total":
        return await invoice.on_total(bot, session, staff, message, body)

    elif state.kind == "inv_cfind":
        return await invoice.on_company_find(bot, session, staff, message,
                                             body)

    elif state.kind == "inv_lines":
        return await invoice.on_lines(bot, session, staff, message, body)

    elif state.kind == "inv_note":
        return await invoice.on_footnote(bot, session, staff, message, body)

    elif state.kind == "inv_search":
        return await invoice.on_search(bot, session, staff, message, body)

    elif state.kind == "inv_kind":
        return await invoice.on_kind_text(bot, session, staff, message, body)

    elif state.kind == "proof":
        # Нічого не міняємо в задачі, крім самого тексту підтвердження:
        # відправку робить окреме натискання, і до нього нічого не
        # вважається зробленим.
        return await _proof_preview(bot, session, deal, body, message)

    elif state.kind == "pp_fix":
        from services.bot import paypal_live
        error = paypal_live.fix(deal, body)
        if error:
            await notify.flash(bot, message.chat.id, error, seconds=20)
            return False
        await deal_repo.add_comment(session, deal.id,
                                    "Плательщики исправлены:\n" + body[:1500],
                                    author_name=who, board=_board(staff))

    elif state.kind == "optype":
        if not body.isdigit() or not 1 <= int(body) <= len(OPERATION_CHOICES):
            await notify.flash(bot, message.chat.id,
                               f"Нужен номер от 1 до {len(OPERATION_CHOICES)}.")
            return False
        await deal_repo.set_operation(session, deal.id,
                                      OPERATION_CHOICES[int(body) - 1],
                                      actor_name=who)

    await session.commit()
    await session.refresh(deal)
    await boards.sync(bot, session, deal)
    await session.commit()

    # Файл до задачі — на дошку операторів, відповіддю на картку.
    #
    # Доти він ішов тільки в особисті чати тих, у кого в базі роль
    # оператора. Оператори ж працюють на дошці: картка там оновилась,
    # написала «файл пришёл отдельным сообщением» — а самого файлу на
    # дошці не було. Шлемо ПІСЛЯ sync: картка вже на місці, і файл стає
    # під неї, а не над нею.
    if state.kind == "task" and files.of(message) is not None:
        await escalate.file_to_board(bot, session, deal,
                                     new_files=files.all_of(deal)[-1:])

    # Картка оновлюється на місці — людина дивиться саме на неї.
    if staff.card_deal_id == deal.id:
        await desk.open_card(bot, session, staff, deal)
        # Після правки поля повертаємо той самий екран, з якого пішли.
        # Інакше людина, що править чотири суми поспіль, після кожної
        # опинялась на початку й проходила шлях «Данные → Суммы» заново.
        if state.kind == "field" and (screen := FIELD_SCREEN.get(state.field)):
            await notify.edit_markup(bot, staff.tg_user_id, staff.card_msg_id,
                                     cards.SCREENS[screen](deal), deal.public_no)
    return True


# До якого екрана меню належить поле. Потрібне рівно для повернення:
# інакше довелось би тримати назву екрана в стані діалогу, тобто в базі,
# заради того, що однозначно виводиться з самого поля.
FIELD_SCREEN = {
    "from_amount": "sums",
    "to_amount": "sums",
    "from_currency": "sums",
    "to_currency": "sums",
    "rate": "place",
    "tariff": "place",
}


@router.message(Command("fx_panel"))
async def cmd_panel(message: Message, session: AsyncSession, bot: Bot) -> None:
    """Повернути нижню панель у приватному діалозі."""
    role = await staff_repo.acting_of(session, message.from_user.id)
    if role is StaffRole.NONE:
        await notify.flash(bot, message.chat.id, "🔒 Доступа нет.")
        return
    await commands.attach_keys(bot, message.chat.id, role)
    await notify.delete(bot, message.chat.id, message.message_id)


# Ролі, якими можна побути. Адміністратора тут немає навмисно: дивитись
# його очима нема сенсу — саме вони й дивляться.
VIEWABLE = {
    "support": StaffRole.SUPPORT,
    "operator": StaffRole.OPERATOR,
    "treasurer": StaffRole.TREASURER,
    "boss": StaffRole.BOSS,
}


@router.message(Command("fx_as"))
async def cmd_as(message: Message, session: AsyncSession, bot: Bot) -> None:
    """Побути іншою роллю, не втративши своєї.

    Перевірити роботу оператора інакше неможливо: щоб побачити його
    панель, треба бути оператором. А видати собі роль оператора означає
    перестати бути адміністратором — і більше не мати чим повернути собі
    адміністратора. Ця команда змінює тільки те, що людині показують.
    """
    row = await staff_repo.get(session, message.from_user.id)
    if row is None or row.role is not StaffRole.ADMIN:
        await notify.flash(bot, message.chat.id, "Команда для администратора.")
        return

    arg = (message.text or "").split()[1:2]
    want = arg[0].strip().lower() if arg else ""

    if want in ("off", "-", "стоп"):
        await staff_repo.set_view_as(session, row.tg_user_id, None)
        await session.commit()
        await notify.flash(bot, message.chat.id,
                           f"↩️ Снова {STAFF_ROLE_RU[row.role]}.")
        await commands.attach_keys(bot, message.chat.id, row.acting)
        await desk.refresh(bot, session, row, bump=True)
        await session.commit()
        return

    if want not in VIEWABLE:
        now = (f"Сейчас смотрите как <b>{STAFF_ROLE_RU[row.acting]}</b>.\n\n"
               if row.view_as else "")
        await notify.flash(
            bot, message.chat.id, seconds=30, text=
            f"{now}<code>/fx_as operator</code>: побыть оператором\n"
            "<code>/fx_as support</code>: побыть саппортом\n"
            "<code>/fx_as off</code>: вернуться к своей роли\n\n"
            "<i>Роль администратора при этом остаётся: команда меняет "
            "только то, что вы видите.</i>")
        return

    await staff_repo.set_view_as(session, row.tg_user_id, VIEWABLE[want])
    await session.commit()
    await notify.flash(
        bot, message.chat.id, seconds=20, text=
        f"👀 Смотрите как {STAFF_ROLE_RU[VIEWABLE[want]]}. "
        "Права администратора при вас. Вернуться: /fx_as off")
    await commands.attach_keys(bot, message.chat.id, row.acting)
    await desk.refresh(bot, session, row, bump=True)
    await session.commit()
