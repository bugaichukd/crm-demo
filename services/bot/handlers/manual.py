"""Завести заявку руками й прибрати зайву.

Розпізнавання ловить не все й ловить зайве. Обидва промахи досі не мали
ліку: пропущену заявку не було як завести, а вигадану — як прибрати, і
вона висіла в списку, поки хтось не закриє її як «провалену», хоча
провалювати не було чого.

Дві дії свідомо різні на дотик. Створення — команда, бо це початок
роботи й місце для нього одне. Видалення — кнопка на самій заявці з
підтвердженням, бо тиснуть її на конкретній картці й помилитись тут
дорожче: заявка зникає разом із ревізіями, і відновити її нічим.
"""

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from fxcore.enums import ChatRole, StaffRole
from fxcore.logging import get_logger
from fxcore.models.chat import TgChat
from fxcore.repositories import chat as chat_repo
from fxcore.repositories import deal as deal_repo
from fxcore.repositories import staff as staff_repo
from services.bot import boards, desk, notify

log = get_logger("bot.manual")

router = Router(name="manual")

# Скільки чатів показувати у виборі. Дванадцять — стільки кнопок ще
# читаються списком; решту знайдуть пошуком, а не гортанням.
CHATS_SHOWN = 12


async def may_create(session: AsyncSession, user_id: int) -> bool:
    """Заводити заявки може сапорт і адміністратор.

    Оператора тут немає навмисно: він працює з тим, що йому передали, і
    заявки не заводить.
    """
    return await staff_repo.role_of(session, user_id) in (
        StaffRole.SUPPORT, StaffRole.ADMIN)


async def may_delete(session: AsyncSession, user_id: int) -> bool:
    """Видаляти заявку може будь-хто зі співробітників.

    Спершу видалення було тільки в сапорта — з міркування, що прибирати
    чужу роботу не має бути під рукою в того, кому це не потрібно. На
    практиці вийшло інше: бот регулярно робить заявку зі звичайної
    репліки, і така порожня картка висить у всіх. Оператор її бачить,
    прибрати не може й іде просити сапорта — тобто відриває від роботи
    двох замість одного.

    Замовник попросив дати кнопку всім, і ризик тут менший, ніж
    здається: бот питає підтвердження, а видалення пишеться в лог із
    іменем. Ролі без доступу до бота сюди не доходять узагалі.
    """
    return await staff_repo.role_of(session, user_id) is not None


@router.message(Command("fx_new"))
async def cmd_new(message: Message, session: AsyncSession, bot: Bot) -> None:
    """Завести заявку. У чаті клієнта — одразу, у приваті — з вибором чату."""
    if not await may_create(session, message.from_user.id):
        await notify.flash(bot, message.chat.id, "Заводить заявки может саппорт.")
        return

    here = (await session.execute(
        select(TgChat).where(TgChat.tg_chat_id == message.chat.id)
    )).scalar_one_or_none()

    # У клієнтському чаті питати нічого: заявка належить саме йому.
    if here is not None and here.role is ChatRole.CLIENT:
        await _create(bot, session, message.from_user.id, here.id,
                      message.from_user.full_name)
        await notify.delete(bot, message.chat.id, message.message_id)
        return

    await ask_chat(message, session, bot)


async def ask_chat(message: Message, session: AsyncSession,
                   bot: Bot | None = None) -> None:
    """Спитати, у якому чаті заводимо заявку.

    Окремо від команди, бо той самий крок починається і з кнопки панелі.
    Команду лишили теж: вона працює в чаті клієнта, де питати нічого.
    """
    # Номер чату вручну (01.11, просила команда). Список із дванадцяти
    # останніх чатів не показував потрібного клієнта, якщо той давно не
    # писав, — і завести заявку на нього було нічим.
    sent = await message.answer(
        "➕ <b>Новая заявка</b>\n"
        "<i>Напишите номер чата клиента, например CL236 или просто 236.</i>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="Отмена", callback_data="d:cancel")]]))
    user_id = message.chat.id
    await staff_repo.set_state(session, user_id, NEW_CHAT,
                               prompt_msg_id=sent.message_id if sent else None)
    await session.commit()


NEW_CHAT = "newchat"


async def on_chat_number(bot: Bot, session: AsyncSession, staff,
                         message: Message, body: str) -> bool:
    """Відповідь на «Напишите номер чата». True — питання відпрацювало."""
    from fxcore import clients

    code = clients.as_code(body.strip())
    if code is None:
        await notify.flash(bot, message.chat.id, seconds=15,
                           text="Не понял номер. Напишите, например, CL236 или 236.")
        await notify.delete(bot, message.chat.id, message.message_id)
        return False
    found = [c for c in (await session.execute(
        select(TgChat).where(TgChat.role == ChatRole.CLIENT))).scalars()
        if clients.matches(c.title or "", *code)]
    if not found:
        await notify.flash(bot, message.chat.id, seconds=15,
                           text=f"Чата «{body.strip()[:20]}» нет. Проверьте номер "
                                f"или добавьте бота в этот чат.")
        await notify.delete(bot, message.chat.id, message.message_id)
        return False
    if len(found) > 1:
        await message.answer(
            "Под этот номер подходит несколько чатов, выберите нужный:",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text=(c.title or str(c.tg_chat_id))[:40],
                                      callback_data=f"nc:{c.id}")]
                for c in found[:CHATS_SHOWN]]))
        return True
    await _create(bot, session, staff.tg_user_id, found[0].id,
                  staff.name or (message.from_user.full_name
                                 if message.from_user else "—"))
    return True


@router.callback_query(F.data.startswith("nc:"))
async def on_pick_chat(query: CallbackQuery, session: AsyncSession,
                       bot: Bot) -> None:
    if not await may_create(session, query.from_user.id):
        await query.answer("Только для саппорта", show_alert=True)
        return

    # Помилка тут не має лишатись у лозі наодинці.
    #
    # Обробник кнопки, який упав, ззовні виглядає точнісінько як кнопка,
    # що нічого не робить: жодного повідомлення, жодного значка. Людина
    # тисне ще раз, потім ще, і йде питати, чи бот узагалі живий.
    try:
        await _create(bot, session, query.from_user.id,
                      int(query.data[3:]), query.from_user.full_name)
    except Exception as exc:  # noqa: BLE001
        await session.rollback()
        log.error("manual.create_failed", chat_id=query.data[3:],
                  error=f"{type(exc).__name__}: {exc}")
        await query.answer(f"Не получилось: {type(exc).__name__}",
                           show_alert=True)
        return

    await notify.delete(bot, query.message.chat.id, query.message.message_id)
    await query.answer()


async def _create(bot: Bot, session: AsyncSession, user_id: int,
                  chat_id: int, actor: str) -> None:
    deal = await deal_repo.create_manual(
        session, chat_id=chat_id, actor_name=actor, tg_user_id=user_id)
    await session.commit()
    await session.refresh(deal)

    await boards.sync(bot, session, deal, list_bump=True)

    # Одразу відкриваємо картку: заявка порожня, і наступний крок завжди
    # той самий — вписати суми через «Данные».
    staff = await staff_repo.get(session, user_id)
    if staff is not None and staff.list_msg_id is not None:
        await desk.open_card(bot, session, staff, deal)
    await session.commit()


def _confirm(deal_id: int) -> InlineKeyboardMarkup:
    # «Отмена» повертає кнопки картки, а не веде в меню «Данные».
    #
    # Раніше вона вела саме туди, і це було непомітною помилкою рівно
    # доти, доки видаляти міг лише сапорт: меню «Данные» його, і після
    # відмови він опинявся там, де й був. Тепер кнопка є в оператора, у
    # якого такого меню немає зовсім, і відмова від видалення викидала б
    # його в чужий екран.
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Да, удалить 🗑", callback_data=f"delok:{deal_id}"),
        InlineKeyboardButton(text="Отмена", callback_data=f"delno:{deal_id}"),
    ]])


@router.callback_query(F.data.startswith("delno:"))
async def on_delete_cancel(query: CallbackQuery, session: AsyncSession) -> None:
    """Передумали видаляти — повертаємо кнопки картки."""
    from services.bot import cards

    deal = await deal_repo.get_by_id(session, int(query.data[6:]))
    staff = await staff_repo.get(session, query.from_user.id)
    if deal is None or staff is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return

    await query.message.edit_reply_markup(
        reply_markup=cards.card_actions(deal, staff.acting))
    await query.answer("Заявка на месте")


@router.callback_query(F.data.startswith("del:"))
async def on_delete_ask(query: CallbackQuery, session: AsyncSession) -> None:
    """Спитати перед видаленням.

    Питаємо на самій картці, не окремим повідомленням: у чаті має
    лишатись дошка й картка, а питання «точно?» — це стан картки, а не
    нова сутність.
    """
    if not await may_delete(session, query.from_user.id):
        await query.answer("Эта кнопка только для сотрудников.",
                           show_alert=True)
        return

    deal = await deal_repo.get_by_id(session, int(query.data[4:]))
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return

    await query.message.edit_reply_markup(reply_markup=_confirm(deal.id))
    await query.answer("Удалить заявку целиком и без следа?")


@router.callback_query(F.data.startswith("delok:"))
async def on_delete(query: CallbackQuery, session: AsyncSession,
                    bot: Bot) -> None:
    if not await may_delete(session, query.from_user.id):
        await query.answer("Эта кнопка только для сотрудников.",
                           show_alert=True)
        return

    deal = await deal_repo.get_by_id(session, int(query.data[6:]))
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return

    # Усе прибираємо ДО видалення рядка, і це не дрібниця порядку.
    #
    # Картки знають свої повідомлення через поля самої заявки, а відкриті
    # картки людей — через tg_staff.card_deal_id, у якого стоїть
    # ON DELETE SET NULL. Тобто після видалення обидва зв'язки зникають
    # разом із рядком, і прибирати вже нічим: у чаті лишається картка
    # заявки, якої більше не існує. Саме так воно й поводилось.
    for role, msg_id in ((ChatRole.SUPPORT, deal.support_card_msg_id),
                         (ChatRole.OPERATOR, deal.operator_card_msg_id)):
        if msg_id and (board := await boards.routing.board_id(session, role)):
            await notify.delete(bot, board, msg_id)

    for staff in await staff_repo.watching_deal(session, deal.id):
        await desk.close_card(bot, session, staff)
    await session.flush()

    no = await deal_repo.delete(session, deal)
    await session.commit()

    await desk.refresh_all(bot, session)
    await session.commit()

    await query.answer(f"{no} удалена")
    log.warning("deal.deleted_by_hand", deal=no, by=query.from_user.full_name)
