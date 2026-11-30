"""Що зазвичай роблять у цьому чаті.

Якщо в чаті рік поспіль міняли долари на Monobank, то фраза «нужно штуку»
майже напевно про долари — навіть якщо валюту не назвали. Правила самі
цього не знають, але історія угод знає.

Важливо: припущення НЕ підвищують упевненість. Вони заповнюють порожні поля
й позначаються окремо, щоб оператор бачив, що це здогад, а не факт із тексту.
"""

from dataclasses import dataclass, field

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from fxcore.logging import get_logger
from fxcore.models.deal import Deal

log = get_logger("chat_context")

# скільки останніх угод дивимось
LOOKBACK = 30
# частка, з якої значення вважається типовим для чату
DOMINANCE = 0.6
# менше цієї кількості угод — статистики ще немає
MIN_DEALS = 4


@dataclass
class ChatDefaults:
    from_currency: str | None = None
    to_currency: str | None = None
    from_method: str | None = None
    to_method: str | None = None
    city: str | None = None
    based_on: int = 0
    applied: list[str] = field(default_factory=list)

    def is_empty(self) -> bool:
        return not any((self.from_currency, self.to_currency,
                        self.from_method, self.to_method, self.city))


async def _dominant(session: AsyncSession, chat_id: int, column) -> tuple[str | None, int]:
    """Найчастіше значення поля, якщо воно переважає."""
    sub = (
        select(column.label("v"))
        .where(
            Deal.chat_id == chat_id,
            column.isnot(None),
            column != "UNKNOWN",
            Deal.status.notin_(("SPAM",)),
        )
        .order_by(Deal.created_at.desc())
        .limit(LOOKBACK)
        .subquery()
    )
    res = await session.execute(
        select(sub.c.v, func.count()).group_by(sub.c.v).order_by(func.count().desc())
    )
    rows = res.all()
    if not rows:
        return None, 0

    total = sum(c for _, c in rows)
    top_value, top_count = rows[0]
    if total >= MIN_DEALS and top_count / total >= DOMINANCE:
        return (top_value.value if hasattr(top_value, "value") else str(top_value)), total
    return None, total


async def learn(session: AsyncSession, chat_id: int) -> ChatDefaults:
    """Типові параметри чату за історією угод."""
    d = ChatDefaults()

    for attr, column in (
        ("from_currency", Deal.from_currency),
        ("to_currency", Deal.to_currency),
        ("from_method", Deal.from_method),
        ("to_method", Deal.to_method),
        ("city", Deal.city),
    ):
        value, total = await _dominant(session, chat_id, column)
        if value:
            setattr(d, attr, value)
        d.based_on = max(d.based_on, total)

    return d


def apply_previous_deal(extraction, deal) -> list[str]:
    """«Еще раз так же» — беремо параметри останньої завершеної угоди.

    Заповнюємо тільки те, чого не сказали зараз: «еще раз так же, но 5000»
    має взяти нову суму, а решту — зі зразка.
    """
    if deal is None:
        return []

    applied: list[str] = []
    pairs = (
        ("from_currency", deal.from_currency),
        ("to_currency", deal.to_currency),
        ("from_amount", deal.from_amount),
        ("rate", deal.rate),
        ("city", deal.city),
    )
    for attr, value in pairs:
        if value is not None and getattr(extraction, attr) is None:
            setattr(extraction, attr, value)
            applied.append(f"{attr}={value}")

    for attr, value in (("from_method", deal.from_method), ("to_method", deal.to_method)):
        raw = value.value if hasattr(value, "value") else value
        if raw and raw != "UNKNOWN" and getattr(extraction, attr) == "UNKNOWN":
            setattr(extraction, attr, raw)
            applied.append(f"{attr}={raw}")

    if applied:
        extraction.signals.append("REPEATED_PREVIOUS")
        extraction.assumed = [*extraction.assumed, f"повтор {deal.public_no}: " + ", ".join(applied)]
        # операцію теж успадковуємо, якщо своєї немає
        if extraction.operation_type == "UNKNOWN":
            op = deal.operation_type
            extraction.operation_type = op.value if hasattr(op, "value") else op

    return applied


def apply(extraction, defaults: ChatDefaults) -> list[str]:
    """Заповнює порожні поля типовими для чату. Повертає список припущень."""
    if defaults.is_empty():
        return []

    applied: list[str] = []

    if extraction.from_currency is None and defaults.from_currency:
        extraction.from_currency = defaults.from_currency
        applied.append(f"from_currency={defaults.from_currency}")

    # Припущення не має робити з угоди безглуздя. «40 000 UAH нал → UAH Wise»
    # саме так і з'явилось: клієнт сказав гривні, а типовим для чату теж були
    # гривні, і бот підставив їх на другий бік. Обмін валюти сам на себе —
    # не угода, і сапорту такий рядок нічого не каже.
    # Клієнт назвав, КУДИ йдуть гроші («на вайз») — валюту там або видно
    # зі способу, або її ніхто не знає. Середнє по чату тут не доказ:
    # на картці з'являлось «25 000 EUR → UAH Wise», хоча про гривні
    # не було й слова.
    to_known = extraction.to_method not in (None, "UNKNOWN", "")

    if (extraction.to_currency is None and defaults.to_currency and not to_known
            and defaults.to_currency != extraction.from_currency):
        extraction.to_currency = defaults.to_currency
        applied.append(f"to_currency={defaults.to_currency}")

    if extraction.from_method == "UNKNOWN" and defaults.from_method:
        extraction.from_method = defaults.from_method
        applied.append(f"from_method={defaults.from_method}")

    if extraction.to_method == "UNKNOWN" and defaults.to_method:
        extraction.to_method = defaults.to_method
        applied.append(f"to_method={defaults.to_method}")

    if extraction.city is None and defaults.city:
        extraction.city = defaults.city
        applied.append(f"city={defaults.city}")

    if applied:
        # позначаємо явно: це здогад із історії, а не факт із повідомлення
        extraction.signals.append("ASSUMED_FROM_HISTORY")
        extraction.assumed = applied

    return applied
