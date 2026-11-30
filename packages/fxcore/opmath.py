"""Арифметика кроків-записів: що саме людина написала в картку.

Кроки-записи закриваються текстом, і в деяких операціях із цього тексту
треба взяти числа: «10000 1%» — сума й тариф Пополнения Payoneer, «814» —
оплачений інвойс, «4441…7890 27500 грн» — картка й сума в Оплате UAH.
Саме ці розрахунки в переписці робить калькулятор у чаті; бот робить їх
сам і ставить результат на картку.

Тут лише розбір і арифметика — без бази й без Telegram, щоб усе можна
було перевірити на фразах із переписки.
"""

from __future__ import annotations

import re
from decimal import ROUND_DOWN, Decimal

from fxcore.paypal import money

# Число з будь-якими роздільниками тисяч і копійками: «20 000», «75,023.52»,
# «3,426.32», «1135.69», «15200».
_NUM = re.compile(
    r"(?<![\w.,])(\d{1,3}(?:[   ,.]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?)"
    r"(?![\w])")
_PERCENT = re.compile(r"(\d+(?:[.,]\d+)?)\s*%")
_TARIFF_WORD = re.compile(r"(?i)тариф\D{0,6}(\d+(?:[.,]\d+)?)")

# Номер картки, телефон, рахунок — довгий ряд цифр. Сумою не буває.
LONG_DIGITS = 8


def tariff(text: str | None) -> Decimal | None:
    """Тариф у відсотках: «1%», «-1,7%», «тариф 2». Немає — None."""
    t = text or ""
    m = _PERCENT.search(t) or _TARIFF_WORD.search(t)
    return money(m.group(1)) if m else None


# Фіксована плата «за пп» поверх відсотка: «0,75+80 евро пп»,
# «тариф 1% + 50$ за пп», «+80€ пп».
_FEE = re.compile(
    r"(?i)\+\s*(\d+(?:[.,]\d+)?)\s*"
    r"(\$|€|евро|euro?|eur|usdt|usd|дол\w*|бакс\w*)?\s*(?:за\s*)?пп\b")
_FEE_CUR = {"$": "USD", "€": "EUR", "евро": "EUR", "euro": "EUR",
            "eur": "EUR", "usd": "USD", "usdt": "USDT"}


def fee(text: str | None) -> tuple[Decimal, str | None] | None:
    """Фіксована плата «за пп»: (сума, валюта) або None."""
    m = _FEE.search(text or "")
    if not m:
        return None
    cur = (m.group(2) or "").lower()
    if cur.startswith(("дол", "бакс")):
        cur = "usd"
    return money(m.group(1)), _FEE_CUR.get(cur)


def amounts(text: str | None) -> list[Decimal]:
    """Усі суми з тексту — без тарифу, номерів карток і телефонів.

    Картка «4441 0000 0000 0002» записана групами по чотири, і групи
    роздільником тисяч не є: такий ряд пропускаємо цілком.
    """
    t = text or ""
    t = _PERCENT.sub(" ", t)
    # Нумерація списку («1) 75,023.52 ₴») і телефон («+380 (98) 023 97 86»)
    # сумами не є.
    t = re.sub(r"(?m)^\s*\d{1,2}[).]\s+", " ", t)
    t = re.sub(r"\+\d[\d \u00a0()\-]{8,}\d", " ", t)
    t = re.sub(r"\d{4}(?:[  ]\d{4}){3}", " ", t)      # картка групами
    out = []
    for m in _NUM.finditer(t):
        raw = m.group(1)
        if len(re.sub(r"\D", "", raw)) >= LONG_DIGITS and not re.search(
                r"[.,]\d{1,2}$", raw):
            continue
        # «60.000 грн» — крапка тут відділяє тисячі, а не копійки.
        if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", raw):
            raw = raw.replace(".", "")
        v = money(raw)
        if v is not None and v > 0:
            out.append(v)
    return out


def payoneer_terms(text: str | None) -> tuple[Decimal | None, Decimal | None]:
    """«10000 1%» → (10000, 1). Сума — найбільше число, тариф — відсоток."""
    found = amounts(text)
    return (max(found) if found else None), tariff(text)


def after_tariff(total: Decimal, pct: Decimal) -> Decimal:
    """Сума мінус тариф, до центів униз: «10000-1% = 9900»."""
    return (total * (Decimal(100) - pct) / Decimal(100)).quantize(
        Decimal("0.01"), rounding=ROUND_DOWN)


def rate(text: str | None, lo: Decimal, hi: Decimal) -> Decimal | None:
    """Курс — перше число в межах [lo, hi]: «45,05», «курс 45.15»."""
    for v in amounts(text):
        if lo <= v <= hi:
            return v
    return None


def by_rate(total: Decimal, r: Decimal) -> Decimal:
    """Гривні за курсом у USDT, до центів униз: «142408.74/45.15»."""
    return (total / r).quantize(Decimal("0.01"), rounding=ROUND_DOWN)


_UAH_MARK = re.compile(r"(?i)^\s*(?:грн|₴|uah|гривен|гривень)")


def uah(text: str | None) -> list[Decimal]:
    """Суми гривні з запису карток: ті, що позначені «грн» / «₴».

    Якщо позначок немає зовсім — усі суми. Позначка важлива, коли поруч
    стоїть щось іще з цифрами: «до 18:00», «2 картки».
    """
    t = text or ""
    marked = []
    for m in _NUM.finditer(t):
        if _UAH_MARK.match(t[m.end():]):
            marked.extend(amounts(m.group(1)))
    return marked or amounts(t)


# Валюта суми за словом одразу після неї: «73705 евро», «85089 usdt».
_CURRENCY_AFTER = (
    (re.compile(r"(?i)^\s*(?:usdt|юсдт|тез\w*|tether)"), "USDT"),
    (re.compile(r"(?i)^\s*(?:евро|євро|eur\w*|€)"), "EUR"),
    (re.compile(r"(?i)^\s*(?:usd|дол\w*|бакс\w*|\$)"), "USD"),
    (re.compile(r"(?i)^\s*(?:грн|гривн\w*|гривен\w*|uah|₴)"), "UAH"),
    (re.compile(r"(?i)^\s*(?:pln|zł|zl|злот\w*)"), "PLN"),
)
_ISSUE_WORD = re.compile(r"(?i)(?:к\s+выдаче|до\s+видачі|выда\w*|вида\w*)")


def issue(text: str | None) -> tuple[Decimal | None, str | None]:
    """Сума до видачі й її валюта: «к выдаче 73705 евро» → (73705, EUR).

    Спершу — сума з названою валютою («73705 евро»): валюту курсу ніхто не
    пише, тож переплутати їх не вийде. Немає такої — перша сума після
    слова «выдача / к выдаче», крім числа відразу після «курс».
    """
    t = _PERCENT.sub(" ", text or "")
    for m in _NUM.finditer(t):
        cur = next((code for rx, code in _CURRENCY_AFTER
                    if rx.match(t[m.end():])), None)
        if cur and (found := amounts(m.group(1))):
            return found[0], cur
    if (w := _ISSUE_WORD.search(t)):
        for m in _NUM.finditer(t, w.end()):
            if re.search(r"(?i)курс\W*$", t[:m.start()]):
                continue
            if (found := amounts(m.group(1))):
                return found[0], None
    return None, None


def course(text: str | None) -> Decimal | None:
    """Число одразу після слова «курс»: «курс 44,78» → 44.78."""
    m = re.search(r"(?i)курс\D{0,6}(\d+(?:[.,]\d+)?)", text or "")
    return money(m.group(1)) if m else None


def total(rows: list[str] | None) -> Decimal:
    return sum((money(x) or Decimal(0) for x in rows or ()), Decimal(0))


# ── Продажа БН: з якої нашої компанії платимо ─────────────────────────
#
# У переписці оператор чи сапорт пише компанію і її активний баланс:
# «ARC - 68к дол», «KR - 95к дол», або коротко «кр 79999 -0.7». Велике
# число — це баланс компанії, а не сума угоди. Малий відсоток — тариф.
# Розрахунок пишуть так: «5671.04/0.9945 = 5702.403» — скільки отримує
# клієнт, ділене на (1 − тариф), дорівнює тому, скільки USDT він платить.
COMPANIES = (
    ("SOLARIS", r"solaris|соларіс|slr"),
    ("VERTEX", r"vertex|верт\w*|vtx"),
    ("MERIDIAN", r"meridian|мерид|meridian|nil|нил"),
    ("ARC", r"arc|арк"),
    ("KR", r"kr|кр"),
    ("NWD", r"nwd|нвд"),
    ("BLN", r"bln|блн"),
    ("365", r"365|e365"),
    ("OBS", r"obs|obsidian"),
)
_COMPANY_RX = [(code, re.compile(rf"(?i)(?<![\w])(?:{rx})(?![\w])"))
               for code, rx in COMPANIES]
_K = re.compile(r"(?i)(?<![\w.,])(\d+(?:[.,]\d+)?)\s*(к|k|тыс\w*|тис\w*)(?![\w])")
_CALC = re.compile(r"(\d[\d\s.,]*?)\s*/\s*(0[.,]\d+)\s*=\s*(\d[\d\s.,]*\d)")
_SMALL = re.compile(r"(?<![\w.,])([-−–]?\s*\d(?:[.,]\d{1,3})?)(?![\w.,]*\d)")


def company_terms(text: str | None) -> dict:
    """«кр 79999 -0.7» → компанія, баланс, тариф; і розрахунок, якщо є."""
    t = text or ""
    out: dict = {"company": None, "balance": None, "tariff": None,
                 "receives": None, "pays": None}
    for code, rx in _COMPANY_RX:
        if rx.search(t):
            out["company"] = code
            break
    if (m := _CALC.search(t)):
        out["receives"] = money(re.sub(r"\s", "", m.group(1)))
        out["pays"] = money(re.sub(r"\s", "", m.group(3)))
        divisor = money(m.group(2))
        if divisor is not None and 0 < divisor < 1:
            out["tariff"] = ((Decimal(1) - divisor) * 100).quantize(Decimal("0.01"))
        t = t[:m.start()] + " " + t[m.end():]
    if out["tariff"] is None:
        if (pct := tariff(t)) is not None:
            out["tariff"] = abs(pct)
        else:
            # «-0.7» без знака % — тариф, якщо число мале (до 10).
            for m in _SMALL.finditer(t):
                v = money(re.sub(r"[-−–\s]", "", m.group(1)))
                if v is not None and 0 < v < 10:
                    out["tariff"] = v
                    break
    # Баланс: «68к» або найбільше число.
    if (m := _K.search(t)):
        v = money(m.group(1))
        out["balance"] = v * 1000 if v is not None else None
    else:
        big = [v for v in amounts(_PERCENT.sub(" ", t)) if v >= 100]
        out["balance"] = max(big) if big else None
    return out


# ── Стандарт розрахунку (від команди, 23.10) ────────────────────────
#
# Продаж (Продажа БН): відштовхуємось від суми, яку продаємо, і рахуємо,
# скільки отримати з клієнта:
#     Приём = Сумма продажи / (1 − Тариф) + ПП
# Прийом (Прием БН, Прием Payoneer): відштовхуємось від заходу:
#     Расход = Сумма приёма × (1 − Тариф)
# Не долари спершу переводяться в долари за курсом, який пише оператор.

_DOLLARS = ("USD", "USDT")
_RATE = re.compile(r"(?i)курс\D{0,6}(\d+(?:[.,]\d+)?)")


def rate_in(text: str | None) -> Decimal | None:
    """Курс із запису: «курс 1,0835», «курс 41.5». Немає — None."""
    m = _RATE.search(text or "")
    return money(m.group(1)) if m else None


def to_usd(amount: Decimal, currency: str | None,
           rate: Decimal | None) -> Decimal | None:
    """Сума в доларах. None — валюта не долар, а курсу немає.

    Курс пишуть так, як його називають у чаті: для євро — скільки доларів
    за євро («1,0835»), для гривні — скільки гривень за долар («41,5»).
    Тому курс більше п'яти — це «одиниць за долар», і на нього ділимо.
    """
    if (currency or "USD").upper() in _DOLLARS:
        return amount
    if not rate:
        return None
    return amount / rate if rate >= 5 else amount * rate


def sell_total(amount: Decimal, currency: str | None, pct: Decimal,
               rate: Decimal | None = None,
               fee: tuple[Decimal, str | None] | None = None
               ) -> Decimal | None:
    """Скільки отримати з клієнта за продаж: сума / (1 − тариф) + ПП."""
    usd = to_usd(amount, currency, rate)
    if usd is None:
        return None
    out = usd / (Decimal(1) - pct / Decimal(100))
    if fee is not None:
        extra = to_usd(fee[0], fee[1] or currency, rate)
        if extra is None:
            return None
        out += extra
    return out.quantize(Decimal("0.01"))


def buy_total(amount: Decimal, currency: str | None, pct: Decimal,
              rate: Decimal | None = None) -> Decimal | None:
    """Скільки віддати за прийом: сума × (1 − тариф), до центів униз."""
    usd = to_usd(amount, currency, rate)
    if usd is None:
        return None
    return (usd * (Decimal(1) - pct / Decimal(100))).quantize(
        Decimal("0.01"), rounding=ROUND_DOWN)


def pays_with_tariff(receives: Decimal, pct: Decimal) -> Decimal:
    """Скільки USDT платить клієнт: «50000 / (1 − 0,7%)» = 50 352,47."""
    return (receives / (Decimal(1) - pct / Decimal(100))).quantize(
        Decimal("0.01"))


# Чи схоже повідомлення наших у чаті клієнта на умови угоди: тариф,
# курс, розрахунок або баланси компаній («KR - 95к дол»). Звичайну
# розмову («ждём», «ок, подготовлю инв») бот не чіпає.
_TERMS_WORD = re.compile(r"(?i)(?:тариф|курс|комисси|коміс)\w*\D{0,8}\d")
_BALANCE = re.compile(r"(?i)\d+(?:[.,]\d+)?\s*(?:к|k|тыс\w*|тис\w*)\b")


def looks_like_terms(text: str | None) -> bool:
    t = text or ""
    if _PERCENT.search(t) or _CALC.search(t) or _TERMS_WORD.search(t):
        return True
    has_company = any(rx.search(t) for _, rx in _COMPANY_RX)
    return has_company and bool(_BALANCE.search(t) or amounts(t))


# ── Пополнение Payoneer: інвойси клієнта, які ми оплачуємо ────────────
#
# Клієнт присилає їх списком, кожен — пошта отримувача, призначення й
# номер інвойсу, через порожній рядок:
#   pbk…@gmail.com
#   marketing services
#   PBK-1673-082026
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_INV_NO = re.compile(r"(?i)\b(?:inv(?:oice)?\s*#?\s*(\d{2,}[\w-]*)"
                     r"|([A-Z]{2,}[-_/]?\d[\w-]*|\d{3,}[-/]\d[\w-]*))\b")


def parse_invoices(text: str | None) -> list[dict]:
    """Інвойси з повідомлення: [{email, purpose, number}]. Без пошти — нічого."""
    t = (text or "").replace("\r", "")
    out: list[dict] = []
    blocks = [b for b in re.split(r"\n\s*\n", t) if b.strip()]
    if len(blocks) == 1 and len(_EMAIL.findall(t)) > 1:
        # Усе в одному блоці: ріжемо перед кожною поштою.
        starts = [m.start() for m in _EMAIL.finditer(t)]
        blocks = [t[a:b] for a, b in zip(starts, starts[1:] + [len(t)])]
    for block in blocks:
        m = _EMAIL.search(block)
        if not m:
            continue
        rest = [ln.strip(" /-·") for ln in re.split(r"[\n/]", block.replace(m.group(0), ""))
                if ln.strip(" /-·")]
        number = None
        for ln in rest:
            if (n := _INV_NO.search(ln)):
                number = n.group(1) or n.group(2)
                break
        purpose = next((ln for ln in rest if number is None or number not in ln), "")
        out.append({"email": m.group(0), "purpose": purpose[:80],
                    "number": number or ""})
    return out

