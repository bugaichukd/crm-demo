"""Оплата CNY: курс і тариф від Китаю → скільки доларів платить клієнт.

У переписці це завжди одна й та сама арифметика:

    «Тариф -2% + курс 6,62 за пионер»
    34670 / 0.98 / 6.62 = 5344 $

Сапорт пише курс і тариф у картку — так само, як пише їх клієнту, — а
бот рахує суму в доларах сам. Чисті функції, без бази: щоб розбір
можна було перевірити на справжніх фразах.
"""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

# Межі, у яких числа взагалі можуть бути курсом і тарифом. Юань до
# долара за пионером у переписці — 6,6–6,7; тариф — 1,5–2%. Межі ширші
# із запасом, але відсікають суму («34670») і номер інвойсу.
RATE_MIN, RATE_MAX = Decimal("3"), Decimal("20")
TARIFF_MAX = Decimal("10")

_NUM = r"(\d+(?:[.,]\d+)?)"


def _dec(raw: str) -> Decimal | None:
    try:
        return Decimal(raw.replace(",", "."))
    except InvalidOperation:
        return None


def parse_terms(text: str | None) -> tuple[Decimal | None, Decimal | None]:
    """(курс, тариф у відсотках) з тексту сапорта. Чого немає — None.

    Тариф — число зі знаком «%» або після слова «тариф». Курс — після
    слова «курс», а без слів — те число, що влазить у межі курсу.
    «-2%» і «2%» — те саме: мінус у переписці означає «з вас утримуємо».
    """
    t = (text or "").lower()
    tariff = rate = None

    m = re.search(_NUM + r"\s*%", t) or re.search(r"тариф\D{0,6}" + _NUM, t)
    if m:
        v = _dec(m.group(1))
        if v is not None and Decimal(0) <= v <= TARIFF_MAX:
            tariff = v
            t = t[:m.start(1)] + " " * len(m.group(1)) + t[m.end(1):]

    m = re.search(r"курс\D{0,6}" + _NUM, t)
    if m:
        v = _dec(m.group(1))
        if v is not None and RATE_MIN <= v <= RATE_MAX:
            rate = v
    if rate is None:
        for raw in re.findall(_NUM, t):
            v = _dec(raw)
            if v is not None and RATE_MIN <= v <= RATE_MAX:
                rate = v
                break
    return rate, tariff


def usd(cny: Decimal, rate: Decimal, tariff: Decimal) -> Decimal:
    """Скільки доларів платить клієнт: юані / (1 − тариф) / курс.

    До цілого долара — так у переписці: «5344 дол», а не «5344,04».
    """
    k = (Decimal(100) - tariff) / Decimal(100)
    return (cny / k / rate).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
