"""Дошка як один список.

Раніше кожна задача була окремим повідомленням із кнопками. За день таких
повідомлень набиралось стільки, що питання «що в мене зараз» вимагало
гортати чат. Замовник попросив зворотне: одне повідомлення-список, яке
оновлюється на місці, а при новій заявці переїжджає вниз.

Головне обмеження, під яке довелось підлаштувати макет: **у Telegram
кнопку не можна поставити збоку від рядка тексту**. Кнопки живуть тільки
під повідомленням. Тому «кнопка дії напроти кожної заявки» з макета
замовника зроблена так: рядок містить посилання на чат, а під списком
іде по кнопці на кожну заявку з її номером.

Кнопок під заявками теж немає — замовник сказав, що їх забагато, і мав
рацію: двадцять номерів під списком виглядають як друга клавіатура.
Замість них два посилання просто в тексті рядка: номер веде на картку
задачі, де всі дії, «в чат» — у розмову з клієнтом. Нуль кнопок.
"""

from datetime import datetime, timedelta, timezone

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from fxcore.enums import (
    PRIORITY_ICON,
    STATUS_ICON,
    STATUS_SHORT,
    ChatRole,
    DealStatus,
)
from fxcore.logging import get_logger
from fxcore.models.chat import TgChat
from fxcore.models.deal import Deal
from fxcore.repositories import deal as deal_repo
from services.bot import cards, notify, routing

log = get_logger("bot.list")

# Скільки заявок показуємо. Більше не влізе в екран, а список, який не
# видно цілком, перестає бути списком.
LIMIT = 25

# Через скільки хвилин простою список переїжджає вниз замість оновлення
# на місці. Без цього кожна дрібна зміна смикала б чат нагору, а з надто
# великим значенням список губиться під новими повідомленнями.
BUMP_AFTER_MIN = 20


def _row(deal: Deal, title: str, board_chat_id: int | None,
         card_msg_id: int | None = None, client_url: str | None = None) -> str:
    """Рядок за макетом замовника: номер · клієнт · виконавець · статус · чат."""
    mark = PRIORITY_ICON.get(deal.priority, "")
    who = (deal.requisites or {}).get(
        "_operator_name" if deal.at_operator else "_support_name"
    ) or "—"

    amount = cards.short_amount(deal)

    # Два посилання замість двох кнопок.
    #
    # Спершу під списком стояла кнопка на кожну заявку — замовник сказав,
    # що кнопок забагато, і має рацію: двадцять номерів під списком
    # виглядають як друга клавіатура, а не як список.
    #
    # Посилання в тексті коштують нуль кнопок. Номер веде на картку
    # задачі, де всі дії; «в чат» — у розмову з клієнтом. Рівно ті два
    # переходи, заради яких у список і дивляться.
    card_url = cards.chat_link(board_chat_id, card_msg_id) if board_chat_id else None
    no = (f'<a href="{card_url}">{deal.public_no}</a>' if card_url
          else f"<b>{deal.public_no}</b>")

    parts = [
        f"{mark} " if mark else "",
        no,
        f" · {title[:16]}",
        f" · {who[:12]}",
        f" · {amount}" if amount else "",
        f" · {STATUS_ICON[deal.status]} {STATUS_SHORT[deal.status]}",
    ]
    line = "".join(parts)
    if client_url:
        line += f' · <a href="{client_url}">в чат</a>'
    return line


def _closed_row(deal: Deal, title: str) -> str:
    """Закрита сьогодні — викреслена, як просив замовник."""
    return (f"<s>{deal.public_no} · {title[:16]} · "
            f"{cards.short_amount(deal)}</s>"
            f" {STATUS_ICON[deal.status]}")


async def _chat_ids(session: AsyncSession, deals: list[Deal]) -> dict[int, int]:
    """Внутрішній id чату → telegram-id. Потрібні для посилань у розмову."""
    if not deals:
        return {}
    rows = (await session.execute(
        select(TgChat.id, TgChat.tg_chat_id)
        .where(TgChat.id.in_({d.chat_id for d in deals}))
    )).all()
    return dict(rows)


async def _titles(session: AsyncSession, deals: list[Deal]) -> dict[int, str]:
    if not deals:
        return {}
    ids = {d.chat_id for d in deals}
    rows = (await session.execute(
        select(TgChat.id, TgChat.title).where(TgChat.id.in_(ids))
    )).all()
    return {i: (t or "—") for i, t in rows}


async def render(session: AsyncSession, *, board: str, board_chat_id: int | None,
                 kind: str = "all", arg: str = "",
                 actor_name: str | None = None) -> tuple[str, InlineKeyboardMarkup]:
    """Текст списку й кнопки під ним."""
    from services.bot.handlers import tasks   # фільтри живуть там

    kw, head = tasks.filter_args(kind, arg, actor_name)

    # Дошка операторів показує тільки їхні задачі.
    #
    # Раніше вона показувала весь список — замовник просив, щоб оператор
    # міг забрати задачу напряму, не чекаючи сапорта. Але група для цього
    # не годиться: у ній опинилось 25 рядків із 431, і серед них чотири
    # справді операторські. Таку стрічку перестають читати на другий день,
    # і разом із нею перестають помічати те, заради чого вона є.
    #
    # Весь список нікуди не подівся: він є в особистому чаті з ботом, де
    # кожен дивиться його тоді, коли сам захотів.
    if board == "OPERATOR":
        kw["at_operator"] = True

    deals = await deal_repo.list_active(session, board=board, limit=LIMIT, **kw)
    titles = await _titles(session, deals)
    chat_ids = await _chat_ids(session, deals)

    lines = []
    for d in deals:
        # Номер веде на картку тієї дошки, де ми зараз: у сапорта — на його,
        # в оператора — на його. Посилання на чужу дошку відкрилось би в
        # групу, до якої в людини може не бути доступу.
        card = d.operator_card_msg_id if board == "OPERATOR" else d.support_card_msg_id
        client_tg = chat_ids.get(d.chat_id)
        client_url = (cards.chat_link(client_tg, d.source_msg_tg_id)
                      if client_tg else None)
        lines.append(_row(d, titles.get(d.chat_id, "—"), board_chat_id,
                          card, client_url))

    # Закриті сьогодні — окремим блоком унизу. Вони не потребують дій,
    # але показують, що день не стояв на місці.
    # Закриті сьогодні операторам у групу не шлемо: дії там уже не треба,
    # а рядків стає вдвічі більше.
    closed = (await deal_repo.closed_today(session, board=board)
              if kind == "all" and board != "OPERATOR" else [])
    if closed:
        ctitles = await _titles(session, closed)
        lines.append("")
        lines.extend(_closed_row(d, ctitles.get(d.chat_id, "—")) for d in closed[:10])

    body = "\n".join(lines) if lines else "<i>Пусто.</i>"
    # Загальна кількість має рахувати той самий зріз, що й список.
    # Інакше заголовок каже «25 из 431», хоча операторських задач чотири.
    total = (len(deals) if board == "OPERATOR"
             else await deal_repo.count_active(session, board=board))
    head_line = f"📋 <b>{head}</b> — {len(deals)}"
    if len(deals) != total:
        head_line += f" <i>из {total}</i>"

    return f"{head_line}\n\n{body}", _keyboard(kind, arg)


def _keyboard(active: str, arg: str) -> InlineKeyboardMarkup:
    """Три щоденні фільтри плюс решта під «ще».

    Було сім кнопок. «Обновить» прибрана зовсім: список оновлюється сам
    при кожній зміні, і кнопка лише вдавала, що від неї щось залежить.
    Рідкісні розрізи сховані — щодня потрібні три.
    """
    def f(text: str, key: str, data: str) -> InlineKeyboardButton:
        return InlineKeyboardButton(
            text=("· " + text) if active == key else text, callback_data=data)

    return InlineKeyboardMarkup(inline_keyboard=[
        [f("Все", "all", "tl:all"), f("Мои", "mine", "tl:mine"),
         f("⚠️", "att", "tl:att")],
        [InlineKeyboardButton(text="⚙️ Ещё фильтры", callback_data="tl:more")],
    ])


def more_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⏸ Пауза", callback_data="tl:hold"),
         InlineKeyboardButton(text="По этапу", callback_data="tl:stages")],
        [InlineKeyboardButton(text="По клиенту", callback_data="tl:chats")],
        [InlineKeyboardButton(text="← Назад", callback_data="tl:all")],
    ])


async def refresh(bot: Bot, session: AsyncSession, role: ChatRole, *,
                  bump: bool = False, force: bool = False) -> None:
    """Оновити список на дошці.

    bump — перевидати вниз чату замість оновлення на місці. Потрібно, коли
    з'явилась нова заявка: список, який лишився вгорі під десятком реплік,
    ніхто не побачить.

    Тихо виходимо, якщо дошки ще немає: це нормальний стан до /fx_role,
    а не помилка.
    """
    # Операторам список не надсилаємо взагалі.
    #
    # Їхня група більше не дошка, а робочий канал: туди приходять картки
    # й туди ж оператор відповідає хешем або квитанцією. Список активних
    # задач серед цього — чуже повідомлення, яке розсуває докази й
    # щоразу спливає вниз. Повний список лишається в особистому чаті з
    # ботом, де кожен відкриває його сам.
    if role is ChatRole.OPERATOR:
        return

    board_id = await routing.board_id(session, role)
    if not board_id:
        return

    chat = (await session.execute(
        select(TgChat).where(TgChat.tg_chat_id == board_id)
    )).scalar_one_or_none()
    if chat is None:
        return

    board = "OPERATOR" if role is ChatRole.OPERATOR else "SUPPORT"
    text, markup = await render(session, board=board, board_chat_id=board_id)

    stale = (chat.list_sent_at is None
             or datetime.now(timezone.utc) - chat.list_sent_at
             > timedelta(minutes=BUMP_AFTER_MIN))

    if chat.list_msg_id and not force and not (bump and stale):
        ok = await notify.edit(bot, board_id, chat.list_msg_id, text, markup, "list")
        if ok:
            return
        # список видалили руками — надішлемо новий

    if chat.list_msg_id:
        await notify.delete(bot, board_id, chat.list_msg_id)

    msg_id = await notify.send(bot, board_id, text, markup, "list")
    if msg_id:
        chat.list_msg_id = msg_id
        chat.list_sent_at = datetime.now(timezone.utc)


async def refresh_both(bot: Bot, session: AsyncSession, *,
                       bump: bool = False) -> None:
    for role in (ChatRole.SUPPORT, ChatRole.OPERATOR):
        await refresh(bot, session, role, bump=bump)
