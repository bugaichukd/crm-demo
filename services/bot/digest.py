"""Ранкове зведення задач операторів у групі операторів (03.11).

Щодня в OPERATOR_DIGEST_AT (за Києвом) бот пише в групу операторів одне
повідомлення: які заявки зараз в операторів, скільки вони висять і
посилання на картку кожної в цій же групі. Вчорашнє зведення прибирає,
щоб у групі висіло лише одне.
"""

from __future__ import annotations

import asyncio
import html
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from aiogram import Bot
from sqlalchemy import select

from fxcore import clients
from fxcore.config import settings
from fxcore.db import SessionFactory
from fxcore.enums import ChatRole, DealStatus
from fxcore.logging import get_logger
from fxcore.models.chat import TgChat
from fxcore.models.deal import Deal
from services.bot import cards, notify, routing

log = get_logger("bot.digest")

KYIV = ZoneInfo("Europe/Kyiv")
KEY = "_digest_msg"
SHOWN = 60


def _at() -> tuple[int, int] | None:
    raw = (settings.operator_digest_at or "").strip()
    try:
        h, m = (int(x) for x in raw.split(":"))
        return h, m
    except ValueError:
        return None


def _age(since: datetime | None, now: datetime) -> str:
    if since is None:
        return ""
    hours = (now - since).total_seconds() / 3600
    if hours < 1:
        return "меньше часа"
    if hours < 24:
        return f"{int(hours)} ч"
    return f"{int(hours // 24)} дн"


def _line(deal: Deal, title: str, board: int, now: datetime) -> str:
    no = html.escape(deal.public_no)
    url = (cards.chat_link(board, deal.operator_card_msg_id)
           if deal.operator_card_msg_id else None)
    head = f'<a href="{url}">{no}</a>' if url else f"<b>{no}</b>"
    parts = [head, html.escape(clients.client_code(title))]
    if (kind := cards.type_label(deal)):
        parts.append(kind)
    if (amount := cards.short_amount(deal)) and amount not in ("—", "?"):
        parts.append(html.escape(amount))
    if (age := _age(deal.last_activity_at, now)):
        parts.append(age)
    return " · ".join(parts)


async def build(session) -> tuple[int | None, str]:
    board = await routing.board_id(session, ChatRole.OPERATOR)
    if not board:
        return None, ""
    rows = (await session.execute(
        select(Deal).where(Deal.status.in_(
            [s.value for s in DealStatus.open_statuses()]))
        .order_by(Deal.last_activity_at))).scalars().all()
    mine = [d for d in rows if d.at_operator]
    titles = dict((await session.execute(
        select(TgChat.id, TgChat.title)
        .where(TgChat.id.in_({d.chat_id for d in mine} or {0})))).all())
    now = datetime.now(timezone.utc)

    if not mine:
        return board, "☀️ <b>Задачи операторов на утро</b>\nЗадач у операторов нет."

    waiting = [d for d in mine if (d.requisites or {}).get("_wait_in")]
    rest = [d for d in mine if d not in waiting]
    out = [f"☀️ <b>Задачи операторов на утро · {len(mine)}</b>"]
    for head, items in (("💰 Ждём заход", waiting),
                        ("🧑‍💻 В работе у операторов", rest)):
        if not items:
            continue
        out += ["", f"<b>{head} ({len(items)})</b>"]
        out += [_line(d, titles.get(d.chat_id, "—"), board, now)
                for d in items[:SHOWN]]
        if len(items) > SHOWN:
            out.append(f"<i>…и ещё {len(items) - SHOWN}</i>")
    out += ["", "<i>Номер заявки ведёт на её карточку в этой группе.</i>"]
    return board, "\n".join(out)


async def send_once(bot: Bot) -> bool:
    async with SessionFactory() as session:
        board, text = await build(session)
        if not board:
            return False
        chat = (await session.execute(
            select(TgChat).where(TgChat.tg_chat_id == board))).scalar_one_or_none()
        old = ((chat.settings or {}).get(KEY) if chat else None)
        if old:
            await notify.delete(bot, board, int(old))
        msg_id = await notify.send(bot, board, text, None, "digest")
        if chat is not None and msg_id:
            chat.settings = {**(chat.settings or {}), KEY: msg_id}
            await session.commit()
        log.info("digest.sent", board=board, msg=msg_id)
        return bool(msg_id)


def _next(now: datetime, h: int, m: int) -> datetime:
    local = now.astimezone(KYIV)
    run = local.replace(hour=h, minute=m, second=0, microsecond=0)
    if run <= local:
        run += timedelta(days=1)
    return run


async def run(bot: Bot) -> None:
    at = _at()
    if at is None:
        log.info("digest.off")
        return
    while True:
        wait = (_next(datetime.now(timezone.utc), *at)
                - datetime.now(timezone.utc).astimezone(KYIV)).total_seconds()
        await asyncio.sleep(max(wait, 1))
        try:
            await send_once(bot)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.error("digest.failed", error=str(exc))
        await asyncio.sleep(60)
