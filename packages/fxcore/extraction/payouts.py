"""Список виплат в одному повідомленні.

Замовник дав приклад, який ламає саму ідею «одна заявка — одна сума»:

    Нужно 1000 в юсдт и пополнить счета: Приват 5375000000000011
    Іваненко Олена -30000грн (желательно разделить на пару платежей)
    и 6000грн UA213223130000026007233566001 Петренко Ірина Василівна

Це одна задача, але зробити треба три перекази, на три різні адреси, двом
різним людям. Старий розбір знаходив у цьому три числа й дві валюти,
складав із них одну пару «віддали → отримали» і мовчки викидав усе інше:
хто отримувач, на який рахунок і скільки саме йому.

Тут виправляється рівно це. Ми не переробляємо заявку на кілька — так
вирішив замовник, і він має рацію: клієнт написав одне повідомлення й
чекає однієї відповіді. Ми лише додаємо до картки перелік того, що треба
перерахувати, щоб оператор не ходив за кожним номером у чат.

Прив'язка «сума → рахунок → людина» тут за відстанню в тексті, а не за
граматикою. Це не від бідності: в реальних повідомленнях порядок слів
довільний («Приват 5363… Іваненко Олена -30000грн» і «6000грн UA58…
Петренко Ірина» стоять дзеркально в одному й тому ж реченні), і єдине,
що лишається сталим, — сума, рахунок і отримувач тримаються поруч.

Номери маскуються, як і скрізь: у базу повний номер картки не потрапляє.
Оператор бачить, скільки й кому, а повний номер бере в чаті клієнта —
кнопка переходу стоїть на самій картці.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from fxcore.extraction import patterns as pt

# Наскільки далеко від рахунка шукати суму й ім'я. Півтори сотні символів
# це приблизно одне речення: далі вже інша виплата, і взяти звідти суму
# означало б приписати гроші не тому отримувачу.
NEAR = 150

# Ім'я отримувача: два-три слова з великої літери підряд, кирилицею.
# «Іваненко Олена», «Петренко Ірина Василівна». Апостроф і дефіс всередині
# прізвища лишаємо — «Кривий-Ріг» тут не трапляється, а «Д'Артаньян» так.
_NAME = re.compile(
    r"\b[А-ЯЄІЇҐ][а-яєіїґ'’-]{2,}(?:\s+[А-ЯЄІЇҐ][а-яєіїґ'’-]{2,}){1,2}\b")

# Слово-підказка банку перед номером картки: «Приват 5363…», «моно 4441…».
_BANK_BEFORE = re.compile(r"([А-Яа-яЄЇІҐєїіґA-Za-z]{3,})[\s:]*$")

# Слова, які стоять перед номером, але банком не є. Без цього списку в
# підказку потрапляло б «счета» з «пополнить счета: Приват …».
_NOT_BANK = {
    "счет", "счета", "счёт", "счета", "рахунок", "рахунки", "карта", "карту",
    "картка", "картку", "номер", "реквизиты", "реквізити", "и", "і", "на",
    "для", "это", "це", "iban", "ибан", "їх", "их",
}


@dataclass(frozen=True)
class Payout:
    """Один переказ: скільки, куди й кому."""

    amount: Decimal | None
    currency: str
    kind: str          # CARD | IBAN | TRC20 | ERC20
    mask: str
    bank: str
    name: str

    def as_dict(self) -> dict:
        return {"amount": str(self.amount) if self.amount is not None else None,
                "currency": self.currency, "kind": self.kind,
                "mask": self.mask, "bank": self.bank, "name": self.name}


def _anchors(text: str) -> list[tuple[int, int, str, str]]:
    """Усі реквізити в тексті: (початок, кінець, вид, маска).

    `finditer`, а не `search`: у повідомленні з двома виплатами рахунків
    теж два, і взяти лише перший означає загубити другу виплату цілком.
    Саме на цьому старий розбір і мовчав.
    """
    out: list[tuple[int, int, str, str]] = []

    for m in pt.RE_CARD.finditer(text):
        out.append((m.start(), m.end(), "CARD",
                    f"{m.group(1)}****{m.group(4)}"))
    for m in pt.RE_IBAN.finditer(text):
        iban = m.group(1).upper()
        out.append((m.start(), m.end(), "IBAN", f"{iban[:6]}****{iban[-4:]}"))
    for m in pt.RE_TRC20.finditer(text):
        out.append((m.start(), m.end(), "TRC20", m.group(1)))
    for m in pt.RE_ERC20.finditer(text):
        out.append((m.start(), m.end(), "ERC20", m.group(1)))

    out.sort()
    return out


def _amounts_with_spans(text: str) -> list[tuple[int, int, Decimal]]:
    """Суми разом із місцем, де вони стоять.

    `patterns.find_amounts` віддає лише значення — тут потрібні ще й
    зміщення, щоб зрозуміти, яка сума до якого рахунка ближча.
    """
    prepared = pt._GLUED.sub(r"\1 \2", pt._mask_deal_numbers(text))
    out: list[tuple[int, int, Decimal]] = []

    for m in pt.RE_AMOUNT_MULT.finditer(prepared):
        base = pt._to_decimal(m.group(1))
        if base is not None:
            out.append((m.start(), m.end(),
                        base * pt.MULTIPLIERS[m.group(2).lower()]))

    taken = [(m.start(), m.end()) for m in pt.RE_AMOUNT_MULT.finditer(prepared)]
    for m in pt.RE_AMOUNT_PLAIN.finditer(prepared):
        if any(s <= m.start() < e for s, e in taken):
            continue
        if pt.RE_YEAR_MARKER.match(prepared[m.end():]):
            continue
        val = pt._to_decimal(m.group(1))
        if val is not None:
            out.append((m.start(), m.end(), val))

    out.sort()
    return out


def _name_near(text: str, start: int, end: int) -> str:
    """Ім'я отримувача поруч із рахунком.

    Спершу дивимось після номера, потім перед ним. Порядок не випадковий:
    у переважній більшості повідомлень ім'я пишуть слідом за реквізитами,
    а перед ними частіше стоїть назва банку.
    """
    after = text[end:end + NEAR]
    if m := _NAME.search(after):
        return m.group(0)

    before = text[max(0, start - NEAR):start]
    found = list(_NAME.finditer(before))
    return found[-1].group(0) if found else ""


def _bank_near(text: str, start: int, kind: str) -> str:
    """Назва банку, якщо вона стоїть безпосередньо перед номером картки.

    Тільки для карток. IBAN уже містить банк у собі, а перед ним у
    повідомленні стоїть що завгодно — у прикладі замовника це слово
    «грн» від попередньої суми, і воно чесно потрапляло в підказку банку.
    Гадати там нічого: підказка потрібна рівно для того, щоб відрізнити
    Приват від моно, а це питання виникає лише з картками.
    """
    if kind != "CARD":
        return ""
    m = _BANK_BEFORE.search(text[max(0, start - 40):start])
    if not m:
        return ""
    word = m.group(1)
    return "" if word.lower() in _NOT_BANK else word


def find(text: str, currency_for) -> list[Payout]:
    """Перелік виплат. Порожній, якщо в повідомленні їх менше двох.

    Одна виплата це звичайна заявка: сума й реквізити вже стоять у картці
    зверху, і повторювати їх окремим списком означало б написати те саме
    двічі. Перелік з'являється тоді, коли він щось додає — тобто коли
    адрес більше однієї.

    `currency_for(fragment)` повертає код валюти для шматка тексту біля
    суми. Приходить іззовні, бо валюти живуть у словнику, а словник знає
    про цей модуль менше, ніж навпаки.
    """
    anchors = _anchors(text)
    if len(anchors) < 2:
        return []

    amounts = _amounts_with_spans(text)
    used: set[int] = set()
    out: list[Payout] = []

    for start, end, kind, mask in anchors:
        # Найближча сума, яку ще не забрала попередня виплата. Відстань
        # рахуємо до найближчого краю: сума стоїть то перед рахунком, то
        # після нього, і міряти від початку було б нечесно до однієї з
        # половин.
        best, best_gap = None, NEAR + 1
        for i, (a_start, a_end, value) in enumerate(amounts):
            if i in used:
                continue
            gap = a_start - end if a_start >= end else start - a_end
            if 0 <= gap < best_gap:
                best, best_gap = i, gap

        amount = currency = None
        if best is not None:
            used.add(best)
            a_start, a_end, amount = amounts[best]
            currency = currency_for(text[a_start:a_end + 24])

        out.append(Payout(amount=amount, currency=currency or "",
                          kind=kind, mask=mask,
                          bank=_bank_near(text, start, kind),
                          name=_name_near(text, start, end)))

    return out


def totals(rows: list[Payout]) -> dict[str, Decimal]:
    """Скільки всього й у чому. Виплати без валюти не рахуємо.

    Скласти 30 000 гривень із 1 000 доларів не можна, а показати суму без
    валюти — гірше, ніж не показати нічого: її прочитають як гривні.
    """
    out: dict[str, Decimal] = {}
    for row in rows:
        if row.amount is None or not row.currency:
            continue
        out[row.currency] = out.get(row.currency, Decimal(0)) + row.amount
    return out
