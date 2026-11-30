"""Записи операції всередині заявки: реквізити й зарахування.

Усе це живе в полі requisites — тому ж JSON, де вже лежать службові
позначки заявки. Окремі колонки тут були б передчасні: записів кілька
на заявку, читаються вони завжди разом із нею й ніколи — вибіркою.

Чому списки, а не одне значення. Клієнт просить половину на картку,
половину в USDT; гроші приходять двома переказами. Одне поле означало
б, що другий запис стирає перший — і в суперечці про те, куди саме
платили, не буде чим відповісти.
"""

from __future__ import annotations

import html
import re

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

PAYIN = "_payin"             # наші реквізити, куди платить клієнт
CLIENT_REQ = "_client_req"   # реквізити клієнта, куди платимо ми
CREDITS = "_credits"         # зарахування, які підтвердив оператор


# «+» у робочих чатах означає «отримано». Так відповідають на картку чи
# на повідомлення клієнта, коли гроші, інвойс чи готівка вже на місці.
# Те саме словами: «зашло», «пришли», «всё получили», «отримали». Без
# числа — інакше це сума, і її читає звичайний розбір («1500 зашло»).
_PLUS = re.compile(
    r"^\s*(?:\+{1,3}|➕|плюс|"
    r"(?:\+\s*)?(?:(?:все|всё|усе|вся\s+сумма|уся\s+сума)\s+)?"
    r"(?:зашл[оаи]|пришл[оаи]|дошл[оаи]|прийшл[оаи]|получил[иа]?|получено|"
    r"отримал[иа]?|отримано)(?:\s+(?:все|всё|усе))?)"
    r"\s*[+!.✅👍]*\s*$", re.I)

# Кроки, які «+» закриває: усі вони про те, що щось ОТРИМАЛИ. Кроки
# «відправили / виплатили» сюди навмисно не входять: «+» під ними
# прочитали б як «отримали», а це протилежне.
RECEIVED_STEPS = frozenset({"await_money", "await_usdt", "await_pion",
                            "client_invoice", "pickup", "paid", "client_ok"})


def is_plus(text: str | None) -> bool:
    """Чи це «+» — «отримано»."""
    return bool(_PLUS.match(text or ""))


def _esc(text) -> str:
    return html.escape(str(text or ""), quote=False)


def _now() -> str:
    # За Києвом, а не UTC: час записів читають люди, і «18:58» на
    # повідомленні, відправленому о 19:58, виглядало як помилка.
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo("Europe/Kyiv")).strftime("%d.%m %H:%M")


def add(deal, key: str, body: str, by: str, label: str = "") -> list[dict]:
    """Додати запис. Повертає весь список після додавання."""
    rows = list((deal.requisites or {}).get(key) or [])
    rows.append({"body": body.strip()[:1200], "by": by[:80],
                 "at": _now(), "label": label[:60]})
    deal.requisites = {**(deal.requisites or {}), key: rows}
    return rows


def rows(deal, key: str) -> list[dict]:
    return list((deal.requisites or {}).get(key) or [])


def credited(deal) -> Decimal:
    """Скільки грошей оператор уже підтвердив."""
    total = Decimal("0")
    for row in rows(deal, CREDITS):
        try:
            total += Decimal(str(row.get("body", "0")))
        except InvalidOperation:
            continue
    return total


def expected(deal) -> Decimal | None:
    """Скільки чекаємо. None — сума заявки не відома."""
    return deal.from_amount


def short(rows_: list[dict], money=str) -> str:
    """Список записів рядками, пронумерований.

    Номер потрібен не для краси: у суперечці «я платив на другі
    реквізити» має бути на що вказати пальцем.
    """
    out = []
    for i, row in enumerate(rows_, start=1):
        head = f"{i}. "
        if row.get("label"):
            head += f"<b>{_esc(row['label'])}</b> · "
        head += f"<i>{row.get('at', '')} · {_esc(row.get('by', ''))}</i>"
        out.append(f"{head}\n<code>{_esc(row.get('body', '')[:400])}</code>")
    return "\n".join(out)


# ── Борг ─────────────────────────────────────────────────────────────
#
# «Отправлено в долг»: клієнт заплатив не все, а ми вже виплачуємо.
# Позначка лежить у заявці, а розмір боргу щоразу рахується з картки —
# очікувана сума мінус підтверджене. Окремим числом він би розходився
# з зарахуваннями при першій же доплаті частинами.
DEBT = "_debt"


def debt(deal) -> Decimal | None:
    """Скільки клієнт винен. None — боргу немає."""
    if not (deal.requisites or {}).get(DEBT):
        return None
    want = expected(deal)
    if want is None:
        return None
    left = want - credited(deal)
    return left if left > 0 else None

