"""Регулярні вирази для чисел, курсів і реквізитів.

Найтонше місце — відрізнити СУМУ від КУРСУ. Обидва числа, часто поруч.
Логіка розрізнення описана в is_rate_like().
"""

import re
from decimal import Decimal, InvalidOperation

from fxcore.numbering import DEAL_NO

# ── Множники ─────────────────────────────────────────────────────────────
MULTIPLIERS: dict[str, int] = {
    "к": 1_000, "k": 1_000, "тис": 1_000, "тыс": 1_000, "т": 1_000,
    "кк": 1_000_000, "kk": 1_000_000, "лям": 1_000_000, "млн": 1_000_000, "m": 1_000_000,
}

_MULT_ALT = "|".join(sorted(MULTIPLIERS, key=len, reverse=True))

# ── Суми словами ─────────────────────────────────────────────────────────
# «штуку», «две штуки», «пять косарей» — у чатах так пишуть постійно,
# і цифр у такому повідомленні немає взагалі.

WORD_UNITS: dict[str, int] = {
    "штука": 1_000, "штуку": 1_000, "штуки": 1_000, "штук": 1_000, "штукі": 1_000,
    "косар": 1_000, "косарь": 1_000, "косаря": 1_000, "косарей": 1_000, "косарів": 1_000,
    "кусок": 1_000, "куска": 1_000, "куски": 1_000, "кусков": 1_000, "кусків": 1_000,
    "тонна": 1_000, "тонны": 1_000, "тонну": 1_000,
    "лям": 1_000_000, "ляма": 1_000_000, "лямов": 1_000_000, "лямів": 1_000_000,
    "лимон": 1_000_000, "лимона": 1_000_000, "лимонов": 1_000_000,
}

NUMERALS: dict[str, int] = {
    "пол": 0, "половину": 0, "полторы": 0, "полтори": 0,   # обробляються окремо
    "один": 1, "одну": 1, "одна": 1, "одін": 1,
    "два": 2, "две": 2, "дві": 2, "двух": 2, "двi": 2,
    "три": 3, "трех": 3, "трьох": 3,
    "четыре": 4, "чотири": 4, "четырех": 4, "чотирьох": 4,
    "пять": 5, "пʼять": 5, "п'ять": 5, "пяти": 5, "пяток": 5,
    "шесть": 6, "шість": 6, "семь": 7, "сім": 7,
    "восемь": 8, "вісім": 8, "девять": 9, "девʼять": 9, "дев'ять": 9,
    "десять": 10, "десятка": 10, "десятку": 10,
    "пятнадцать": 15, "пʼятнадцять": 15,
    "двадцать": 20, "двадцять": 20, "тридцать": 30, "тридцять": 30,
    "полтинник": 50, "пятьдесят": 50, "пʼятдесят": 50, "сто": 100,
}

_UNIT_ALT = "|".join(sorted(WORD_UNITS, key=len, reverse=True))
_NUM_ALT = "|".join(sorted(NUMERALS, key=len, reverse=True))

# «две штуки», «пять косарей», «штуку», «полторы штуки»
RE_WORD_AMOUNT = re.compile(
    rf"(?:\b(?P<num>{_NUM_ALT})\s+)?\b(?P<unit>{_UNIT_ALT})\b",
    re.IGNORECASE | re.UNICODE,
)

# 12к · 12.5к · 1,2 лям · 500k
RE_AMOUNT_MULT = re.compile(
    rf"(?<![\w.,])(\d{{1,4}}(?:[.,]\d{{1,3}})?)\s*({_MULT_ALT})(?![\w])",
    re.IGNORECASE,
)

# 12 000 · 12000 · 1 200 000 — від 3 цифр, щоб не ловити «по 5»
# Скісна риска з обох боків виключена навмисно.
#
# «Назначение: INVOICE 070926/04NWD» це номер рахунка, а розпізнавач
# бачив у ньому суму 70 926, множив на курс і ставив у картку
# 2 872 503 USDT. Номер задачі такого вигляду вже маскується окремо
# (DEAL_NO), але номери рахунків, договорів і платіжок пишуть через
# риску, і жоден список масок їх не вичерпає. Тому просто: число,
# приліплене до риски, сумою не буває.
# Кома чи крапка ПІСЛЯ числа відкидає його, лише коли за нею цифра
# («5000,50», «1.500»). Інакше «отдаем пион 5000, нужны usdt» і «нужно
# 5000.» губили суму зовсім: розділовий знак у кінці фрази читався як
# частина числа.
RE_AMOUNT_PLAIN = re.compile(r"(?<![\w.,/])(\d{1,3}(?:[  ]\d{3})+|\d{3,9})(?![\w/]|[.,]\d)")

# «2024 г.», «2024 году», «2024 рік» — тільки так відрізняємо рік від суми
RE_YEAR_MARKER = re.compile(
    r"\s*(?:[гр]\.|(?:году|год|года|рік|року|роки|year)\b)", re.IGNORECASE
)

# курс 41.35 · по 41,35 · @41.35 · за 41.35
RE_RATE_MARKED = re.compile(
    r"(?:курс|по\s+курсу|по|@|за|ставк[аи])\s*[:\-]?\s*(\d{1,4}[.,]\d{1,4})",
    re.IGNORECASE,
)

# просто десяткове число — кандидат у курс
RE_DECIMAL = re.compile(r"(?<![\w.,])(\d{1,4}[.,]\d{1,4})(?![\w])")

# ── Реквізити ────────────────────────────────────────────────────────────
RE_CARD = re.compile(r"(?<!\d)(\d{4})[\s\-]?(\d{4})[\s\-]?(\d{4})[\s\-]?(\d{4})(?!\d)")
RE_IBAN = re.compile(r"\b(UA\d{2}[A-Z0-9]{25})\b", re.IGNORECASE)
RE_TRC20 = re.compile(r"\b(T[1-9A-HJ-NP-Za-km-z]{33})\b")
RE_ERC20 = re.compile(r"\b(0x[a-fA-F0-9]{40})\b")
RE_PHONE = re.compile(r"(?<!\d)(\+?38)?[\s\-]?0\d{2}[\s\-]?\d{3}[\s\-]?\d{2}[\s\-]?\d{2}(?!\d)")

# ── Межі правдоподібності курсу UAH/USD ──────────────────────────────────
RATE_MIN = Decimal("5")
RATE_MAX = Decimal("120")


def _to_decimal(raw: str) -> Decimal | None:
    try:
        return Decimal(raw.replace(",", ".").replace(" ", "").replace(" ", ""))
    except InvalidOperation:
        return None


def is_rate_like(value: Decimal, had_marker: bool) -> bool:
    """Чи схоже число на курс, а не на суму.

    Курс майже завжди має дробову частину й лежить у діапазоні 5–120
    (гривня за долар, злотий за долар тощо). Сума з копійками в чатах
    практично не зустрічається — там оперують круглими числами.
    """
    if had_marker:
        return RATE_MIN <= value <= RATE_MAX
    has_fraction = value != value.to_integral_value()
    return has_fraction and RATE_MIN <= value <= RATE_MAX


def _mask_deal_numbers(text: str) -> str:
    """Замінює номери задач на пробіли тієї ж довжини.

    «270826-09» — це не сума й не дві суми, а адреса задачі. Але для
    пошуку чисел вона виглядає як «270826» і «09», і одного разу так і
    вийшло: сапорт згадав номер у чаті, розпізнавач узяв 270 826 за суму,
    помножив на курс і поставив у картку 10 968 453 гривні.

    Пробіли, а не порожній рядок: зміщення решти тексту мають лишитись
    тими самими, за ними впорядковуються знайдені суми.
    """
    return DEAL_NO.sub(lambda m: " " * len(m.group(0)), text)


# Число, приліплене до слова кирилицею: «30000грн», «6000грн», «5кгрн».
#
# Клієнти пишуть так постійно, а розпізнавач такі суми не бачив узагалі:
# після числа стоїть буква, тобто межа слова не збігається, і жоден із
# шаблонів не спрацьовував. У повідомленні «Іваненко Олена -30000грн і
# 6000грн» бот не знаходив жодної суми.
#
# Тільки кирилиця: латиною пишуть номери документів («04NWD»), і
# розділяти їх пробілом означало б повернути ту саму помилку з іншого
# боку.
_GLUED = re.compile(r"(\d)([а-яіїєґё]+)", re.IGNORECASE)


# «15 евро», «15 с чем-то евро», «20$» — тисячі, сказані без «к».
#
# У цих чатах ніхто не міняє п'ятнадцять євро: «можем от орион 15 с чем
# то евро» означає п'ятнадцять тисяч з хвостиком (02.11, CL09 — заявку бот
# пропустив, бо «15» не вважав сумою). Лише одна-дві цифри й лише одразу
# перед валютою, щоб «по 5», «в 15:00» і номери не ставали сумами.
RE_AMOUNT_SMALL_CUR = re.compile(
    r"(?<![\w.,/:])(\d{1,2})(?![\d.,:])\s*"
    r"(?:с\s+(?:чем[\s-]?то|хвостиком|копейками|копейкой|копійками|чимось)\s*)?"
    r"(?=(?:евро|євро|eur|€|долл\w*|доллар\w*|долар\w*|usd|\$|usdt|юсдт|тез\w*)"
    r"(?![a-zа-яіїє]))",
    re.IGNORECASE,
)


def find_amounts(text: str) -> list[Decimal]:
    """Усі суми в повідомленні, у порядку появи."""
    text = _GLUED.sub(r"\1 \2", _mask_deal_numbers(text))
    found: list[tuple[int, Decimal]] = []

    for m in RE_AMOUNT_SMALL_CUR.finditer(text):
        found.append((m.start(), Decimal(int(m.group(1)) * 1000)))

    for m in RE_AMOUNT_MULT.finditer(text):
        base = _to_decimal(m.group(1))
        if base is None:
            continue
        mult = MULTIPLIERS[m.group(2).lower()]
        found.append((m.start(), base * mult))

    consumed = {(m.start(), m.end()) for m in RE_AMOUNT_MULT.finditer(text)}
    for m in RE_AMOUNT_PLAIN.finditer(text):
        if any(s <= m.start() < e for s, e in consumed):
            continue
        val = _to_decimal(m.group(1))
        if val is None:
            continue
        # Рік відсікаємо ТІЛЬКИ за явним маркером після числа.
        # Діапазон 1900–2100 сам по собі не підходить: «2000» в обміннику
        # це майже завжди сума, а не рік.
        if RE_YEAR_MARKER.match(text[m.end():]):
            continue
        found.append((m.start(), val))

    # суми словами: «штуку», «две штуки», «полторы штуки»
    for m in RE_WORD_AMOUNT.finditer(text):
        if any(s <= m.start() < e for s, e in consumed):
            continue
        unit = WORD_UNITS[m.group("unit").lower()]
        raw_num = (m.group("num") or "").lower()

        if raw_num in ("полторы", "полтори"):
            qty = Decimal("1.5")
        elif raw_num in ("пол", "половину"):
            qty = Decimal("0.5")
        elif raw_num:
            qty = Decimal(NUMERALS[raw_num])
        else:
            qty = Decimal(1)

        value = qty * unit
        # 1.5 × 1000 дає Decimal('1500.0') — прибираємо хвостовий нуль,
        # інакше в картці буде «1 500,0»
        if value == value.to_integral_value():
            value = value.to_integral_value()
        found.append((m.start(), value))

    return [v for _, v in sorted(found)]


def find_rate(text: str) -> Decimal | None:
    """Курс, якщо він є. Спершу шукаємо з маркером — це надійніше."""
    m = RE_RATE_MARKED.search(text)
    if m:
        val = _to_decimal(m.group(1))
        if val is not None and is_rate_like(val, had_marker=True):
            return val

    for m in RE_DECIMAL.finditer(text):
        val = _to_decimal(m.group(1))
        if val is not None and is_rate_like(val, had_marker=False):
            return val
    return None


def find_requisites(text: str) -> dict:
    """Реквізити — ЗАВЖДИ маскуємо, повні номери в базу не потрапляють."""
    out: dict = {}

    if m := RE_CARD.search(text):
        out["card_mask"] = f"{m.group(1)}****{m.group(4)}"
    if m := RE_IBAN.search(text):
        iban = m.group(1).upper()
        out["iban_mask"] = f"{iban[:6]}****{iban[-4:]}"
    if m := RE_TRC20.search(text):
        addr = m.group(1)
        out["crypto_address"] = addr          # публічна за природою
        out["network"] = "TRC20"
    if m := RE_ERC20.search(text):
        out["crypto_address"] = m.group(1)
        out["network"] = "ERC20"
    if m := RE_PHONE.search(text):
        digits = re.sub(r"\D", "", m.group(0))
        out["phone_mask"] = f"+{digits[:5]}***{digits[-2:]}" if len(digits) >= 9 else None

    return {k: v for k, v in out.items() if v}


