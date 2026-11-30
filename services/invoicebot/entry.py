"""Вхід у бот рахунків: /start, доступ і перехід із CRM.

Доступ тут не свій. Ролі лежать у спільній базі, і людина, якій CRM уже
видав роль, працює й тут без жодного другого дозволу. Заводити окремий
список означало б, що звільнену людину треба прибирати двічі — і одного
разу про це забудуть.
"""

from __future__ import annotations

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)
from sqlalchemy.ext.asyncio import AsyncSession

from fxcore.enums import STAFF_ROLE_RU, StaffRole
from fxcore.logging import get_logger
from fxcore.repositories import deal as deal_repo
from fxcore.repositories import staff as staff_repo
from services.bot import notify
from services.bot.handlers import invoice

log = get_logger("invoicebot.entry")

router = Router(name="invoice-entry")
router.message.filter(F.chat.type == "private")

# Панель під полем вводу. Три дії, і всі три — те, заради чого сюди
# заходять: виставити рахунок, знайти виставлений, зрозуміти як.
#
# Кнопки, а не лише команди: набирати /fx_inv щодня ніхто не буде, а
# панель завжди під рукою й не залежить від того, що написано вище в
# стрічці.
KEYS = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="🧾 Новый счёт")],
        [KeyboardButton(text="🔍 Счета клиента"),
         KeyboardButton(text="❓ Справка")],
    ],
    resize_keyboard=True,
    is_persistent=True,
    input_field_placeholder="Новый счёт · Счета клиента",
)

KEY_NEW = "🧾 Новый счёт"
KEY_FIND = "🔍 Счета клиента"
KEY_HELP = "❓ Справка"

COMMANDS = [
    BotCommand(command="start", description="🧾 Выставить счёт"),
    BotCommand(command="fx_inv", description="🔍 Счета клиента"),
    BotCommand(command="fx_help", description="❓ Справка"),
]

HELP = (
    "🧾 <b>Бот счетов</b>\n\n"
    "<b>🧾 Новый счёт</b>\n"
    "<i>Выставить счёт прямо здесь. Бот спросит компанию, реквизиты, "
    "кому выставляем и сумму — или позиции, если компания выставляет "
    "номенклатурой.</i>\n\n"
    "<b>Из заявки</b>\n"
    "<i>В CRM на карточке есть кнопка «Выставить инвойс» — она приводит "
    "сюда с уже открытой заявкой. Так бот знает клиента: подсказывает "
    "его плательщиков и компании, подставляет сумму и оставляет след в "
    "заявке.</i>\n\n"
    "<b>🔍 Счета клиента</b>\n"
    "<i>Последние счета по номеру чата: <code>35</code> или "
    "<code>CL35</code>. Любой из них бот пришлёт заново — тем же файлом, "
    "что уходил контрагенту.</i>\n\n"
    "<i>Доступ и роль у вас те же, что в CRM: отдельных прав этот бот не "
    "требует.</i>"
)


async def attach_commands(bot: Bot) -> None:
    try:
        await bot.set_my_commands(COMMANDS)
    except Exception as exc:  # noqa: BLE001
        log.error("invoicebot.commands_failed", error=str(exc))


@router.message(CommandStart())
async def on_start(message: Message, session: AsyncSession, bot: Bot,
                   command: CommandObject | None = None) -> None:
    """Запуск, у тому числі переходом із картки заявки.

    Хвіст «d<номер>» ставить CRM у посиланні: кнопка з callback_data
    нікуди не переносить, перейти в інший чат уміє лише посилання.
    """
    user = message.from_user
    if user is None:
        return

    staff = await staff_repo.get(session, user.id)
    if staff is None or staff.role is StaffRole.NONE:
        await message.answer(
            "🔒 <b>Доступа нет</b>\n"
            "<i>Этот бот работает для тех, у кого есть доступ в CRM. "
            "Напишите администратору — он выдаёт его там, и здесь он "
            "появится сам.</i>")
        return

    payload = (command.args or "") if command else ""
    if payload.startswith("d") and payload[1:].isdigit():
        deal = await deal_repo.get_by_id(session, int(payload[1:]))
        if deal is None:
            await notify.flash(bot, message.chat.id, seconds=20,
                               text="Эта заявка уже закрыта или удалена.")
            return
        await invoice.begin(bot, session, staff, deal, message)
        return

    await message.answer(
        f"🧾 <b>Бот счетов</b>\n"
        f"<i>Вы в системе как {STAFF_ROLE_RU[staff.role]}. Кнопки внизу "
        f"экрана.</i>",
        reply_markup=KEYS)


@router.message(Command("fx_help"))
async def on_help(message: Message) -> None:
    await message.answer(HELP, reply_markup=KEYS)


@router.message(F.text == KEY_HELP)
async def on_help_key(message: Message) -> None:
    await message.answer(HELP, reply_markup=KEYS)


@router.message(F.text == KEY_NEW)
async def on_new(message: Message, session: AsyncSession, bot: Bot) -> None:
    """Рахунок без заявки.

    Це головна відмінність цього бота від кнопки в CRM: там рахунок
    завжди починається з заявки, тут — сам по собі. Бухгалтеру заявка не
    потрібна, щоб виставити документ, і вимагати її означало б, що він
    чекає, поки хтось її заведе.

    Підказок при цьому менше: платники й компанії показуються загальним
    списком, а не підібрані під клієнта. Це зручність, не умова.
    """
    staff = await _staff(message, session)
    if staff is None:
        return
    await invoice.begin(bot, session, staff, None, message)


@router.message(F.text == KEY_FIND)
async def on_find(message: Message, session: AsyncSession, bot: Bot) -> None:
    staff = await _staff(message, session)
    if staff is None:
        return
    await invoice.ask_search(bot, session, staff, message)


async def _staff(message: Message, session: AsyncSession):
    """Хто натиснув. None — значить доступу немає, і про це вже сказано."""
    if message.from_user is None:
        return None
    staff = await staff_repo.get(session, message.from_user.id)
    if staff is None or staff.role is StaffRole.NONE:
        await message.answer(
            "🔒 <b>Доступа нет</b>\n"
            "<i>Этот бот работает для тех, у кого есть доступ в CRM.</i>")
        return None
    return staff


# ─────────────────── текстові кроки діалогу ───────────────────
#
# Усередині CRM їх роздає on_text у private.py — там же живуть кроки
# коментаря, задачі оператору й решти. Сюди тягнути той обробник не
# можна: він вимагає відкриту картку заявки, дошки й половину CRM.
#
# Тому роздача своя й коротка: рахунок знає рівно вісім станів, і кожен
# із них веде в ту саму функцію, що й раніше.

STEPS = {
    "inv_notes": invoice.on_notes,
    "inv_bank": invoice.on_bank,
    "inv_label": invoice.on_label,
    "inv_client": invoice.on_client,
    "inv_find": invoice.on_client_find,
    "inv_details": invoice.on_client_details,
    "inv_date": invoice.on_date,
    "inv_number": invoice.on_number,
    "inv_total": invoice.on_total,
    "inv_lines": invoice.on_lines,
    "inv_note": invoice.on_footnote,
    "inv_cfind": invoice.on_company_find,
    "inv_search": invoice.on_search,
    "inv_kind": invoice.on_kind_text,
}


@router.callback_query(F.data == "d:cancel")
async def on_cancel(query: CallbackQuery, session: AsyncSession,
                    bot: Bot) -> None:
    """Вийти із запиту, нічого не змінивши.

    Кнопка «Отмена» стоїть під кожним питанням діалогу й робить те саме,
    що в CRM: прибирає питання й знімає стан. Без цього обробника вона
    була б єдиною кнопкою в боті, яка мовчить.
    """
    await staff_repo.clear_state(session, query.from_user.id)
    await session.commit()
    await notify.delete(bot, query.message.chat.id, query.message.message_id)
    await query.answer()


@router.message()
async def on_text(message: Message, session: AsyncSession, bot: Bot) -> None:
    """Відповідь на питання діалогу.

    Стоїть останнім: команди й натискання вже розібрані вище. Команди
    пропускаємо ще й тут — порядок роутерів річ тонка, а ціна помилки
    в ньому така, що бот відповідає «я нічого не питав» на власну
    команду.
    """
    user = message.from_user
    if user is None:
        return
    if (message.text or "").startswith("/"):
        return

    staff = await staff_repo.get(session, user.id)
    if staff is None or staff.role is StaffRole.NONE:
        return

    state = await staff_repo.get_state(session, user.id)
    step = STEPS.get(state.kind) if state else None
    if step is None:
        # Мовчати не можна: людина написала боту й має розуміти, що він
        # її почув, але нічого зараз не питав.
        await notify.flash(
            bot, message.chat.id, seconds=20,
            text="Бот ничего сейчас не спрашивал. Счёт выставляется из "
                 "заявки: в CRM на карточке есть кнопка «Выставить "
                 "инвойс». Найти выставленное: /fx_inv")
        return

    body = (message.text or message.caption or "").strip()
    invoice.start_text_step()
    done = await step(bot, session, staff, message, body)
    await invoice.drop_leftover(bot)
    if done:
        # Крок завершився — прибираємо питання й відповідь. Усередині
        # кроків це вже зроблено для тих, що йдуть далі; тут лишається
        # прибрати за останнім. Якщо питання стало новим екраном (бот
        # змінив його на місці), воно живе далі.
        if state.prompt_msg_id and not invoice.kept(state.prompt_msg_id):
            await notify.delete(bot, message.chat.id, state.prompt_msg_id)
        await notify.delete(bot, message.chat.id, message.message_id)
        await staff_repo.clear_state(session, user.id)
        await session.commit()
