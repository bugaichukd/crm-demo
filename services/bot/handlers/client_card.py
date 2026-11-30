"""Картка клієнта: фіксовані тарифи, історія тарифів, заявки, інвойси.

Команда попросила (23.10): бот фіксує кожен тариф, який ставили клієнту,
і показує це в картці клієнта — щоб видно було, де і як домовились. На
кожен тип операції свій фіксований тариф.

Відкривається кнопкою «👤 Клиент» на картці заявки або командою
/fx_client CL360 в особистому чаті з ботом.
"""

from __future__ import annotations

import html
from decimal import Decimal
from zoneinfo import ZoneInfo

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from fxcore import clients
from fxcore.enums import OPERATION_LABEL, STATUS_LABEL, OperationType, StaffRole
from fxcore.logging import get_logger
from fxcore.models.chat import TgChat
from fxcore.models.deal import Deal
from fxcore.models.invoice import Invoice
from fxcore.repositories import deal as deal_repo
from fxcore.repositories import staff as staff_repo
from fxcore.repositories import tariff as tariff_repo
from services.bot import notify

log = get_logger("bot.client_card")

router = Router(name="client_card")

KYIV = ZoneInfo("Europe/Kyiv")

WORKERS = (StaffRole.SUPPORT, StaffRole.OPERATOR, StaffRole.ADMIN)


def _pct(v) -> str:
    return format(Decimal(v).normalize(), "f").replace(".", ",")


def _money(v) -> str:
    v = Decimal(v or 0)
    whole, _, cents = f"{v:.2f}".partition(".")
    out = f"{int(whole):,}".replace(",", " ")
    return out if cents == "00" else f"{out},{cents}"


def _label(op: str | None) -> str:
    try:
        return OPERATION_LABEL.get(OperationType(op), op or "—") if op else "—"
    except ValueError:
        return op or "—"


async def render(session: AsyncSession, chat: TgChat
                 ) -> tuple[str, InlineKeyboardMarkup]:
    """Текст і кнопки картки клієнта."""
    code = clients.client_code(chat.title or "")
    fixed = tariff_repo.fixed(chat)
    hist = await tariff_repo.history(session, chat.id, limit=15)
    deals = (await session.execute(
        select(Deal).where(Deal.chat_id == chat.id)
        .order_by(Deal.id.desc()).limit(5))).scalars().all()
    invs = (await session.execute(
        select(Invoice).join(Deal, Deal.id == Invoice.deal_id)
        .where(Deal.chat_id == chat.id)
        .order_by(Invoice.id.desc()).limit(5))).scalars().all()

    out = [f"👤 <b>{html.escape(code)}</b> · {html.escape(chat.title or '—')}",
           ""]
    out.append("📌 <b>Фиксированные тарифы</b>")
    if fixed:
        out += [f"• {_label(op)}: <b>{_pct(v)}%</b>" for op, v in fixed.items()]
    else:
        out.append("<i>не заданы. Зафиксировать можно кнопкой ниже, из "
                   "истории.</i>")

    out += ["", "📈 <b>История тарифов</b>"]
    if hist:
        # Формат від команди: дата, тип операції, тариф. Плата «за пп» —
        # частина тарифу, тому стоїть поруч із відсотком.
        for h in hist:
            fee = (f" + {_money(h.fee)} {h.fee_currency or ''} пп".rstrip()
                   if h.fee else "")
            mark = " 📌" if h.source == "fixed" else ""
            out.append(f"• {h.created_at.astimezone(KYIV):%d.%m.%Y} · "
                       f"{_label(h.operation_type)} · "
                       f"<b>{_pct(h.tariff)}%{fee}</b>{mark}")
    else:
        out.append("<i>пока пусто: тарифы появятся здесь, как только их "
                   "напишут клиенту или в карточке.</i>")

    out += ["", "🗂 <b>Последние заявки</b>"]
    if deals:
        for d in deals:
            amounts = (f"{_money(d.from_amount)} {d.from_currency or ''}"
                       if d.from_amount is not None else "?")
            if d.to_amount is not None:
                amounts += f" → {_money(d.to_amount)} {d.to_currency or ''}"
            tariff = f" · {_pct(d.tariff)}%" if d.tariff is not None else ""
            out.append(f"• {d.public_no} · {_label(getattr(d.operation_type, 'value', None))}"
                       f" · {amounts.strip()}{tariff} · "
                       f"{STATUS_LABEL.get(d.status, d.status)}")
    else:
        out.append("<i>нет</i>")

    if invs:
        out += ["", "🧾 <b>Инвойсы</b>"]
        out += [f"• {i.number} · {_money(i.total)} {i.currency} · "
                f"{i.issued_on:%d.%m.%Y}" for i in invs]

    # Кнопки: зафіксувати останній тариф кожного типу, якщо він ще не
    # фіксований; зняти фіксований.
    rows: list[list[InlineKeyboardButton]] = []
    seen: set[str] = set()
    for h in hist:
        op = h.operation_type
        if not op or op in seen or h.source == "fixed":
            continue
        seen.add(op)
        if fixed.get(op) is not None and fixed[op] == Decimal(h.tariff):
            continue
        rows.append([InlineKeyboardButton(
            text=f"📌 Зафиксировать {_label(op)}: {_pct(h.tariff)}%",
            callback_data=f"cl:f:{chat.id}:{op}:{Decimal(h.tariff).normalize()}")])
    for op in fixed:
        rows.append([InlineKeyboardButton(
            text=f"✖ Снять фикс: {_label(op)}",
            callback_data=f"cl:u:{chat.id}:{op}")])
    rows.append([InlineKeyboardButton(text="Закрыть", callback_data="cl:x")])
    return "\n".join(out), InlineKeyboardMarkup(inline_keyboard=rows)


async def _allowed(session: AsyncSession, uid: int) -> bool:
    return await staff_repo.acting_of(session, uid) in WORKERS


@router.callback_query(F.data.startswith("cl:d:"))
async def on_open(query: CallbackQuery, session: AsyncSession, bot: Bot) -> None:
    """«👤 Клиент» на картці заявки."""
    if not await _allowed(session, query.from_user.id):
        await query.answer("Доступа нет", show_alert=True)
        return
    deal = await deal_repo.get_by_id(session, int(query.data[len("cl:d:"):]))
    chat = (await session.get(TgChat, deal.chat_id)
            if deal is not None and deal.chat_id else None)
    if chat is None:
        await query.answer("У этой заявки нет чата клиента.", show_alert=True)
        return
    text, markup = await render(session, chat)
    await bot.send_message(query.from_user.id, text, reply_markup=markup,
                           disable_web_page_preview=True)
    await query.answer()


@router.message(Command("fx_client"), F.chat.type == "private")
async def cmd_client(message: Message, command: CommandObject,
                     session: AsyncSession, bot: Bot) -> None:
    """/fx_client CL360 — картка клієнта за кодом чату."""
    if not await _allowed(session, message.from_user.id):
        await notify.flash(bot, message.chat.id, "🔒 Доступа нет.")
        return
    term = (command.args or "").strip()
    code = clients.as_code(term) if term else None
    if code is None:
        await notify.flash(bot, message.chat.id, seconds=20,
                           text="Напишите код клиента: /fx_client CL360")
        return
    chats = [c for c in (await session.execute(select(TgChat))).scalars()
             if clients.matches(c.title or "", *code)]
    if len(chats) != 1:
        await notify.flash(bot, message.chat.id, seconds=20,
                           text=("Клиента с таким кодом не нашёл." if not chats
                                 else "Под этот код подходит несколько чатов, "
                                      "напишите код полностью."))
        return
    text, markup = await render(session, chats[0])
    await message.answer(text, reply_markup=markup,
                         disable_web_page_preview=True)
    await notify.delete(bot, message.chat.id, message.message_id)


@router.callback_query(F.data.startswith(("cl:f:", "cl:u:")))
async def on_fix(query: CallbackQuery, session: AsyncSession, bot: Bot) -> None:
    """Зафіксувати тариф на тип або зняти фіксований."""
    if not await _allowed(session, query.from_user.id):
        await query.answer("Доступа нет", show_alert=True)
        return
    parts = query.data.split(":")
    chat = await session.get(TgChat, int(parts[2]))
    if chat is None:
        await query.answer("Клиент не найден.", show_alert=True)
        return
    staff = await staff_repo.get(session, query.from_user.id)
    who = (staff.name if staff else None) or query.from_user.full_name
    op = parts[3]
    pct = Decimal(parts[4]) if parts[1] == "f" else None
    await tariff_repo.set_fixed(session, chat, op, pct, author=who)
    await session.commit()
    text, markup = await render(session, chat)
    await notify.edit(bot, query.message.chat.id, query.message.message_id,
                      text, markup, "client")
    await query.answer("Зафиксировано" if pct is not None else "Снято")


@router.callback_query(F.data == "cl:x")
async def on_close(query: CallbackQuery, bot: Bot) -> None:
    await notify.delete(bot, query.message.chat.id, query.message.message_id)
    await query.answer()
