"""Тарифи клієнта: історія й фіксований тариф на кожен тип операції.

Клієнт — це його чат (CL360 тощо). Історія — таблиця client_tariffs,
фіксований тариф — tg_chats.settings["fixed_tariffs"] = {"OUT_BANK": "0.75"}.
"""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from fxcore.logging import get_logger
from fxcore.models.chat import TgChat
from fxcore.models.tariff import ClientTariff

log = get_logger("repo.tariff")

FIXED = "fixed_tariffs"
# Який тариф ця заявка вже записала в історію (requisites).
NOTED = "_tariff_noted"


def _op(deal) -> str | None:
    op = getattr(deal, "operation_type", None)
    return getattr(op, "value", op) or None


async def note(session: AsyncSession, deal, *, source: str, text: str | None,
               author: str | None, before: Decimal | None = None) -> bool:
    """Записати тариф заявки в історію клієнта, якщо він новий.

    `before` — тариф до запису. Той самий тариф повторно не пишемо: інакше
    кожен коментар з «1%» у тій самій заявці множив би історію.
    """
    from fxcore import opmath

    if deal.tariff is None or deal.chat_id is None:
        return False
    # Порівнюємо з тим, що вже записано в історію ЦІЄЮ заявкою, а не з
    # тарифом до запису: тариф міг поставити ще розпізнавач (з того ж
    # «5000-2% = 4900» у чаті), і тоді людина, підтвердивши його, нічого
    # не «змінювала» — а в історії клієнта його так і не було.
    noted = (deal.requisites or {}).get(NOTED)
    if noted is not None and Decimal(str(noted)) == Decimal(deal.tariff):
        return False
    paid = opmath.fee(text)
    session.add(ClientTariff(
        chat_id=deal.chat_id, deal_id=deal.id, deal_no=deal.public_no,
        operation_type=_op(deal), tariff=deal.tariff,
        fee=paid[0] if paid else None, fee_currency=paid[1] if paid else None,
        source=source[:16], text=(text or "")[:2000] or None,
        author_name=(author or "")[:255] or None))
    deal.requisites = {**(deal.requisites or {}), NOTED: str(deal.tariff)}
    await session.flush()
    log.info("tariff.noted", deal=deal.public_no, tariff=str(deal.tariff),
             source=source)
    return True


async def history(session: AsyncSession, chat_id: int,
                  limit: int = 15) -> list[ClientTariff]:
    return list((await session.execute(
        select(ClientTariff).where(ClientTariff.chat_id == chat_id)
        .order_by(ClientTariff.id.desc()).limit(limit))).scalars().all())


def fixed(chat: TgChat | None) -> dict[str, Decimal]:
    """Фіксовані тарифи клієнта: {тип: відсоток}."""
    raw = ((chat.settings or {}).get(FIXED) or {}) if chat else {}
    out = {}
    for op, v in raw.items():
        try:
            out[op] = Decimal(str(v))
        except Exception:  # noqa: BLE001
            continue
    return out


async def set_fixed(session: AsyncSession, chat: TgChat, op: str,
                    pct: Decimal | None, *, author: str) -> None:
    """Зафіксувати тариф на тип (або зняти, якщо pct None)."""
    settings = dict(chat.settings or {})
    table = dict(settings.get(FIXED) or {})
    if pct is None:
        table.pop(op, None)
    else:
        table[op] = str(pct)
        session.add(ClientTariff(
            chat_id=chat.id, operation_type=op, tariff=pct, source="fixed",
            text="Зафиксирован тариф клиента", author_name=author[:255]))
    settings[FIXED] = table
    chat.settings = settings
    await session.flush()
    log.info("tariff.fixed", chat=chat.tg_chat_id, op=op,
             tariff=str(pct) if pct is not None else None)
