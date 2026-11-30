"""Список активних задач.

Дошка показує задачі в порядку появи, і за день вона перетворюється на
стрічку, де «що в мене зараз» доводиться гортати. Цей список відповідає
на те саме питання одним повідомленням.

Тут живуть команди й фільтри. Сам список малює board_list — він потрібен
і звідси, і з boards.sync, тому винесений окремо.
"""

from aiogram import Bot, F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from fxcore.enums import (
    PRIORITY_ICON,
    STATUS_ICON,
    STATUS_LABEL,
    ChatRole,
    DealStatus,
)
from fxcore.logging import get_logger
from fxcore.models.chat import TgChat
from fxcore.models.deal import Deal
from fxcore.repositories import deal as deal_repo
from services.bot import board_list, cards, commands, notify

log = get_logger("bot.tasks")

router = Router(name="tasks")

# Етапи у списку фільтрів — у порядку руху задачі, а не за абеткою:
# людина шукає «де воно застрягло», і порядок конвеєра тут природний.
STAGE_FILTERS = (
    DealStatus.NEW,
    DealStatus.IN_PROGRESS,
    DealStatus.ON_HOLD,
    DealStatus.PROBLEM,
    DealStatus.CONSULTATION,
)


def _board_of(chat: TgChat) -> str | None:
    if chat.role is ChatRole.SUPPORT:
        return "SUPPORT"
    if chat.role is ChatRole.OPERATOR:
        return "OPERATOR"
    return None


def _row(deal: Deal, title: str, board_chat_id: int | None) -> str:
    """Рядок списку. Вміщається в один рядок екрана — це головна вимога."""
    mark = PRIORITY_ICON.get(deal.priority, "")
    amount = cards.short_amount(deal)
    cur = ""
    who = (deal.requisites or {}).get(
        "_operator_name" if deal.at_operator else "_support_name") or ""

    # Номер веде на саму картку. Посилання можливе лише в супергрупі —
    # у звичайній групі повідомлення не має адреси, і тоді лишається
    # просто текст, а не кнопка в нікуди.
    msg_id = (deal.operator_card_msg_id if deal.at_operator
              else deal.support_card_msg_id)
    url = cards.chat_link(board_chat_id, msg_id) if board_chat_id else None
    no = f'<a href="{url}">{deal.public_no}</a>' if url else f"<b>{deal.public_no}</b>"

    parts = [f"{mark} {no}" if mark else no, title[:18], f"{amount} {cur}".strip(),
             f"{STATUS_ICON[deal.status]} {STATUS_LABEL[deal.status]}"]
    if who:
        parts.append(who[:14])
    return " · ".join(p for p in parts if p)


async def _titles(session: AsyncSession, deals: list[Deal]) -> dict[int, str]:
    if not deals:
        return {}
    ids = {d.chat_id for d in deals}
    rows = (await session.execute(
        select(TgChat.id, TgChat.title).where(TgChat.id.in_(ids))
    )).all()
    return {i: (t or "—") for i, t in rows}


TITLES = {
    "all": "Активные задачи",
    "mine": "Мои задачи",
    "att": "Требуют внимания",
    "hold": "На паузе",
}


def filter_args(kind: str, arg: str, actor_name: str | None) -> tuple[dict, str]:
    """Фільтр → аргументи запиту й заголовок.

    Живе окремо, бо тими самими фільтрами користуються два місця: команда
    /fx_tasks і постійний список на дошці. Дві копії цієї таблиці рано чи
    пізно розійшлися б, і кнопка означала б різне в різних місцях.
    """
    kw: dict = {}
    head = TITLES.get(kind, "Активные задачи")

    if kind == "mine":
        kw["actor_name"] = actor_name
    elif kind == "att":
        kw["attention"] = True
    elif kind == "hold":
        kw["paused"] = True
    elif kind == "stage" and arg:
        try:
            kw["status"] = DealStatus(arg)
            head = STATUS_LABEL[kw["status"]]
        except ValueError:
            pass
    elif kind == "chat" and arg:
        kw["chat_id"] = int(arg)
    return kw, head


@router.message(Command("fx_tasks"))
async def cmd_tasks(message: Message, session: AsyncSession,
                    db_chat: TgChat, bot: Bot) -> None:
    """Показати список. Він на дошці один, тому команда не створює копію,
    а перевидає той самий список унизу чату."""
    if db_chat.role not in (ChatRole.SUPPORT, ChatRole.OPERATOR):
        await message.reply("Список задач доступен только на досках.")
        return
    await board_list.refresh(bot, session, db_chat.role, bump=True, force=True)
    await session.commit()
    await notify.delete(bot, message.chat.id, message.message_id)


@router.message(F.text.in_(commands.KEY_ACTIONS))
async def on_key(message: Message, session: AsyncSession, db_chat: TgChat,
                 bot: Bot) -> None:
    """Кнопка з нижньої клавіатури.

    Її натискання — звичайне повідомлення в чаті, тому одразу його
    прибираємо: дошка має лишатись списком задач, а не журналом того,
    хто що натискав.
    """
    if db_chat.role not in (ChatRole.SUPPORT, ChatRole.OPERATOR):
        raise SkipHandler

    action = commands.KEY_ACTIONS[message.text]
    await notify.delete(bot, message.chat.id, message.message_id)

    if action == "tasks":
        await board_list.refresh(bot, session, db_chat.role, bump=True, force=True)
        await session.commit()
    elif action == "find":
        await message.answer(
            "🔍 Что искать?\n"
            "<code>/fx_find 270826-01</code>: найти по номеру заявки\n"
            "<code>/fx_find CL236</code>: найти по названию чата")
    else:
        await message.answer("/fx_help")


@router.message(Command("fx_find"))
async def cmd_find(message: Message, session: AsyncSession, db_chat: TgChat,
                   command: CommandObject) -> None:
    """Пошук за номером, сумою або містом."""
    board = _board_of(db_chat)
    if board is None:
        await message.reply("Поиск доступен только на досках.")
        return
    q = (command.args or "").strip()
    if not q:
        await message.reply(
            "Что искать? Например:\n"
            "<code>/fx_find 270826-01</code>: найти по номеру заявки\n"
            "<code>/fx_find CL236</code>: найти по названию чата"
        )
        return

    deals = await deal_repo.list_active(session, board=board, query=q)
    titles = await _titles(session, deals)
    body = ("\n".join(_row(d, titles.get(d.chat_id, "—"), db_chat.tg_chat_id)
                      for d in deals)
            if deals else "<i>Ничего не нашлось.</i>")
    await message.answer(f"🔍 <b>{q[:40]}</b> — {len(deals)}\n\n{body}",
                         disable_web_page_preview=True)


async def _swap(query: CallbackQuery, text: str, markup) -> None:
    """Перемалювати повідомлення. Telegram відмовляє, якщо нічого не
    змінилось, — для кнопки «Обновить» це норма, а не помилка."""
    try:
        await query.message.edit_text(text, reply_markup=markup,
                                      disable_web_page_preview=True)
    except Exception:  # noqa: BLE001
        pass


@router.callback_query(F.data.startswith("tl:"))
async def on_filter(query: CallbackQuery, session: AsyncSession) -> None:
    parts = query.data.split(":", 2)
    kind = parts[1]
    arg = parts[2] if len(parts) > 2 else ""

    chat = (await session.execute(
        select(TgChat).where(TgChat.tg_chat_id == query.message.chat.id)
    )).scalar_one_or_none()
    board = _board_of(chat) if chat else None
    if board is None:
        await query.answer("Только на досках", show_alert=True)
        return

    # Підменю вибору — міняємо лише клавіатуру, текст лишається на місці,
    # щоб список не блимав під час вибору.
    if kind == "more":
        await query.message.edit_reply_markup(reply_markup=board_list.more_menu())
        await query.answer()
        return
    if kind == "stages":
        await query.message.edit_reply_markup(reply_markup=_stage_menu())
        await query.answer()
        return
    if kind == "chats":
        await query.message.edit_reply_markup(
            reply_markup=await _chat_menu(session, board))
        await query.answer()
        return

    text, markup = await board_list.render(
        session, board=board, board_chat_id=chat.tg_chat_id, kind=kind, arg=arg,
        actor_name=query.from_user.full_name)
    await _swap(query, text, markup)
    await query.answer()


def _stage_menu() -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(
        text=f"{STATUS_ICON[s]} {STATUS_LABEL[s]}",
        callback_data=f"tl:stage:{s.value}")] for s in STAGE_FILTERS]
    rows.append([InlineKeyboardButton(text="← Назад", callback_data="tl:all")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _chat_menu(session: AsyncSession, board: str) -> InlineKeyboardMarkup:
    """Клієнти, у яких зараз є відкриті задачі.

    Показувати всі чати підряд немає сенсу: у списку потрібні ті, де є що
    дивитись, а решта лише подовжує його.
    """
    deals = await deal_repo.list_active(session, board=board, limit=200)
    titles = await _titles(session, deals)
    counts: dict[int, int] = {}
    for d in deals:
        counts[d.chat_id] = counts.get(d.chat_id, 0) + 1

    rows = []
    for chat_id, n in sorted(counts.items(), key=lambda kv: -kv[1])[:12]:
        rows.append([InlineKeyboardButton(
            text=f"{titles.get(chat_id, '—')[:24]} · {n}",
            callback_data=f"tl:chat:{chat_id}")])
    rows.append([InlineKeyboardButton(text="← Назад", callback_data="tl:all")])
    return InlineKeyboardMarkup(inline_keyboard=rows)
