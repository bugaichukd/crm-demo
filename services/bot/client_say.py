"""Що бот пише клієнту сам.

Доти бот у клієнтський чат не писав нічого, крім одного підтвердження:
реквізити й гаманець оператор вписував у картку, сапорт копіював їх і
пересилав клієнту руками. Замовник попросив інакше — «бот пише клієнту
сам»: реквізити, гаманець і «получили» йдуть у чат клієнта одразу,
щойно їх вписали в картку.

Кожне таке повідомлення бот запам'ятовує в заявці (requisites["_to_client"])
і показує в групі операторів під карткою з кнопкою «🗑 Удалить у клиента»:
вписали з помилкою — один дотик, і клієнт її вже не бачить.

Тексти — російською, як і весь інтерфейс для клієнтів.
"""

from __future__ import annotations

import html
from datetime import datetime, timezone
from decimal import Decimal

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from fxcore import oprecord
from fxcore.enums import ChatRole
from fxcore.logging import get_logger
from services.bot import notify

log = get_logger("bot.client_say")

KEY = "_to_client"

# Кроки, вписане в які йде клієнту, і як воно називається.
#   payin       — наші реквізити, куди клієнт платить;
#   wallet      — наш гаманець для USDT;
#   requisites  — реквізити Payoneer у «Оплате CNY».
WALLET = "wallet"
REQUISITES = "requisites"
PAYIN = "payin"
TO_CLIENT_STEPS = frozenset({PAYIN, WALLET, REQUISITES})


def _money(value) -> str:
    v = Decimal(value or 0).normalize()
    whole, _, cents = f"{v:.2f}".partition(".")
    out = f"{int(whole):,}".replace(",", " ")
    return out if cents == "00" else f"{out},{cents}"


def text_for(step_code: str, body: str) -> str:
    """Повідомлення клієнту для вписаного в крок."""
    body = html.escape(body.strip())
    if step_code == WALLET:
        return f"<b>Кошелёк для перевода USDT:</b>\n<code>{body}</code>"
    if step_code == REQUISITES:
        return f"<b>Реквизиты Payoneer для оплаты:</b>\n{body}"
    return f"<b>Реквизиты для оплаты:</b>\n{body}"


def money_text(deal, amount: Decimal, *, rest: bool = False) -> str:
    """«Получили …» після зарахування.

    amount — саме цей платіж; скільки всього й скільки чекаємо, бот
    рахує сам із картки.
    """
    cur = f" {deal.from_currency}" if deal.from_currency else ""
    got = oprecord.credited(deal)
    want = oprecord.expected(deal)
    if rest:
        return f"Получили остаток {_money(amount)}{cur}. Спасибо!"
    if want is not None and got < want:
        return (f"Получили {_money(amount)}{cur} из {_money(want)}. "
                f"Ждём ещё {_money(want - got)}{cur}.")
    if amount == got:
        return f"Получили всю сумму, {_money(got)}{cur}. Спасибо!"
    return f"Получили {_money(amount)}{cur}. Спасибо!"


def sent(deal) -> list[dict]:
    return list((deal.requisites or {}).get(KEY) or [])


INVOICE_CAPTION = "<b>Инвойс для оплаты</b>"


async def send_file(bot: Bot, chat_id: int, file: dict, caption: str,
                    markup=None) -> int | None:
    """Файл у чат: свій file_id або шлях на спільному диску.

    Рахунок робить бот рахунків, і його file_id для CRM чужий — Telegram
    видає їх кожному ботові свої. Тому рахунок береться з диска, куди бот
    рахунків його зберіг (том receipts спільний для обох).
    """
    from aiogram.types import FSInputFile

    src = FSInputFile(file["path"], filename=file.get("name") or None) \
        if file.get("path") else file["id"]
    try:
        if file.get("kind") == "photo" and not file.get("path"):
            msg = await bot.send_photo(chat_id, src, caption=caption,
                                       reply_markup=markup)
        else:
            msg = await bot.send_document(chat_id, src, caption=caption,
                                          reply_markup=markup)
        return msg.message_id
    except Exception as exc:  # noqa: BLE001
        log.error("client_say.file_failed", to=chat_id, error=str(exc))
        return None


async def say(bot: Bot, session: AsyncSession, deal, text: str, *,
              what: str, by: str, actor_chat: int | None = None,
              file: dict | None = None, note: bool = True) -> int | None:
    """Написати клієнту й показати це операторам з кнопкою «удалить».

    actor_chat — куди ще показати кнопку, якщо картки на дошці операторів
    немає (заявку веде лише сапорт): тоді прибрати помилку має змогу він.
    """
    from services.bot import boards, routing

    chat = await boards._client_chat(session, deal)
    if chat is None:
        return None
    msg_id = (await send_file(bot, chat.tg_chat_id, file, text) if file
              else await notify.send(bot, chat.tg_chat_id, text, None,
                                     deal.public_no))
    if not msg_id:
        log.error("client_say.failed", deal=deal.public_no, what=what)
        return None

    row = {"msg": msg_id, "what": what, "by": by[:80],
           "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    deal.requisites = {**(deal.requisites or {}), KEY: [*sent(deal), row]}

    if not note:
        # «Получили …» — бот склав сам із суми на картці. Окремий рядок
        # під карткою про це лише засмічував групу: сума й так на картці.
        log.info("client_say.sent", deal=deal.public_no, what=what, msg=msg_id)
        return msg_id

    shown_name = f"📎 {html.escape(file.get('name') or 'файл')}\n" if file else ""
    note = (f"📨 <b>{deal.public_no}</b> · отправлено клиенту ({what}) · "
            f"{html.escape(by)}\n{shown_name}{text}")
    markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
        text="🗑 Удалить у клиента", callback_data=f"cs:del:{deal.id}:{msg_id}")]])

    board = await routing.board_id(session, ChatRole.OPERATOR)
    shown = False
    if board and deal.operator_card_msg_id:
        try:
            m = await bot.send_message(board, note, reply_markup=markup,
                                       reply_to_message_id=deal.operator_card_msg_id,
                                       disable_web_page_preview=True)
            boards.track(deal, board, m.message_id)
            shown = True
        except Exception as exc:  # noqa: BLE001
            log.warning("client_say.board_note_failed", deal=deal.public_no,
                        error=str(exc))
    if not shown and actor_chat:
        await notify.send(bot, actor_chat, note, markup, deal.public_no)
    log.info("client_say.sent", deal=deal.public_no, what=what, msg=msg_id)
    return msg_id


async def unsay(bot: Bot, session: AsyncSession, deal, msg_id: int) -> bool:
    """Прибрати повідомлення бота з чату клієнта."""
    from services.bot import boards

    chat = await boards._client_chat(session, deal)
    if chat is None:
        return False
    ok = await notify.delete(bot, chat.tg_chat_id, msg_id)
    deal.requisites = {**(deal.requisites or {}),
                       KEY: [r if r.get("msg") != msg_id else {**r, "deleted": True}
                             for r in sent(deal)]}
    return bool(ok)
