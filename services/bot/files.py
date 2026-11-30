"""Файли заявки: до задачі оператору, до коментаря, інвойс клієнта.

Доти файл міг бути рівно один і рівно в одному місці — у задачі
оператору, причому лише першої версії. Другий файл бот відкидав словами
«не знаю, к какой заявке он относится», навіть коли картка була
відкрита, а файл до коментаря не приймав зовсім.

Тепер усі файли заявки — один список у deal.requisites["_files"]: що за
файл (id і вид, як його дає Telegram), хто приклав, коли й навіщо. Сам
файл лежить у Telegram; бот лише знає, де його взяти, і пересилає туди,
де він потрібен: оператору — під картку на дошці, сапорту — у приват.
"""

from __future__ import annotations

from datetime import datetime, timezone

from aiogram import Bot
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from fxcore.enums import ChatRole
from fxcore.logging import get_logger

log = get_logger("bot.files")

KEY = "_files"
TASK = "task"
COMMENT = "comment"
INVOICE = "invoice"


def of(message: Message) -> dict | None:
    """Файл із повідомлення у вигляді, придатному для JSON. None — файлу нема."""
    if message.photo:
        return {"id": message.photo[-1].file_id, "kind": "photo"}
    if message.document:
        return {"id": message.document.file_id, "kind": "document",
                "name": (message.document.file_name or "")[:80]}
    return None


def add(deal, file: dict, *, by: str, purpose: str, note: str = "") -> dict:
    """Прикласти файл до заявки. Повертає запис про нього."""
    row = {**file, "by": by, "purpose": purpose, "note": note[:200],
           "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    deal.requisites = {**(deal.requisites or {}),
                       KEY: [*all_of(deal), row]}
    return row


def all_of(deal, purpose: str | None = None) -> list[dict]:
    """Файли заявки. Старий одиночний файл задачі теж тут."""
    req = deal.requisites or {}
    rows = list(req.get(KEY) or [])
    if req.get("_task_file") and not any(r.get("purpose") == TASK for r in rows):
        rows.insert(0, {**req["_task_file"], "purpose": TASK, "by": "", "note": ""})
    return [r for r in rows if purpose is None or r.get("purpose") == purpose]


async def send(bot: Bot, chat_id: int, file: dict, caption: str,
               reply_to: int | None = None) -> int | None:
    """Надіслати файл у чат. Не вийшло з відповіддю — без неї."""
    for target in ((reply_to, None) if reply_to else (None,)):
        try:
            if file.get("kind") == "photo":
                msg = await bot.send_photo(chat_id, file["id"], caption=caption,
                                           reply_to_message_id=target)
            else:
                msg = await bot.send_document(chat_id, file["id"],
                                              caption=caption,
                                              reply_to_message_id=target)
            return msg.message_id
        except Exception as exc:  # noqa: BLE001
            log.warning("files.send_failed", to=chat_id, error=str(exc),
                        with_reply=bool(target))
    return None


async def to_board(bot: Bot, session: AsyncSession, deal, file: dict,
                   caption: str) -> int | None:
    """Файл — на дошку операторів, відповіддю на картку заявки."""
    from services.bot import routing

    board = await routing.board_id(session, ChatRole.OPERATOR)
    if not board:
        return None
    from services.bot import boards
    msg_id = await send(bot, board, file, caption, deal.operator_card_msg_id)
    boards.track(deal, board, msg_id)
    return msg_id


def caption(deal, file: dict, *, head: str) -> str:
    """Підпис до пересланого файлу: що це й до якої заявки."""
    note = f"\n{file['note']}" if file.get("note") else ""
    who = f" · {file['by']}" if file.get("by") else ""
    return f"📎 <b>{deal.public_no}</b> · {head}{who}{note}"
