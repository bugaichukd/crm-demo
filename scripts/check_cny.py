#!/usr/bin/env python3
"""Оплата CNY: курс і тариф від Китаю, сума в доларах, кроки.

Фрази — ті, якими сапорт пише клієнту в переписці; суми й курси звідти ж
(вони не є даними клієнта: це наші умови).

Запуск: python3 scripts/check_cny.py
"""

from __future__ import annotations

import asyncio
import enum
import re
import sys
import types
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class _StrEnum(str, enum.Enum):
    pass


if not hasattr(enum, "StrEnum"):          # Python 3.10 на хості
    enum.StrEnum = _StrEnum

sys.path.insert(0, str(ROOT / "packages"))

from fxcore import cny, flow  # noqa: E402
from fxcore.enums import OperationType, PaymentMethod, StaffRole  # noqa: E402

ok = True


def want(label: str, got, exp) -> None:
    global ok
    good = got == exp
    ok = ok and good
    print(("✓ " if good else "✗ ") + label)
    if not good:
        print("   отримано:", got, "\n   очікували:", exp)


# ── курс і тариф з тексту ────────────────────────────────────────────
want("«Тариф -2% + курс 6,62 за пионер»",
     cny.parse_terms("Тариф -2% + курс 6,62 за пионер"), (D("6.62"), D("2")))
want("«-2% + курс 6,62 за пионер»",
     cny.parse_terms("-2% + курс 6,62 за пионер"), (D("6.62"), D("2")))
want("коротко: «6,62 2%»", cny.parse_terms("6,62 2%"), (D("6.62"), D("2")))
want("без знака відсотка: «курс 6.7, тариф 1,5»",
     cny.parse_terms("курс 6.7, тариф 1,5"), (D("6.7"), D("1.5")))
want("порядок не важливий: «2% 6.62»", cny.parse_terms("2% 6.62"),
     (D("6.62"), D("2")))
want("сума юанів не стає курсом",
     cny.parse_terms("34670 rmb, курс 6,62, тариф 2%"), (D("6.62"), D("2")))
want("без тарифу — тариф не вигадується",
     cny.parse_terms("курс 6,62"), (D("6.62"), None))
want("без курсу — курс не вигадується",
     cny.parse_terms("тариф 2%"), (None, D("2")))
want("звичайний текст — нічого", cny.parse_terms("ждём ответ от Китая"),
     (None, None))

# ── сума в доларах — як рахують у переписці ──────────────────────────
for rmb, rate, t, exp in ((34670, "6.62", 2, 5344), (5375, "6.62", 2, 829),
                          (11700, "6.62", 2, 1803), (33000, "6.62", 2, 5087),
                          (500, "6.62", 2, 77)):
    want(f"{rmb} / (1−{t}%) / {rate} = {exp} $",
         cny.usd(D(rmb), D(rate), D(t)), D(exp))

# ── кроки ─────────────────────────────────────────────────────────────
steps = flow.FLOWS[OperationType.OUT_CNY]
want("кроки Оплаты CNY", [s.code for s in steps],
     ["rate", "requisites", "await_pion", "to_china", "proof"])
want("«Клиент согласен» кроком немає (замовник прибрав)",
     any("соглас" in (s.button + s.title).lower() for s in steps), False)
want("курс пише сапорт", (steps[0].actor, bool(steps[0].writes)),
     (StaffRole.SUPPORT, True))
want("реквізити — крок оператора, але записати може й сапорт",
     (steps[1].actor, bool(steps[1].writes), steps[1].shared),
     (StaffRole.OPERATOR, True, True))
want("останній крок — підтвердження клієнту через бота", steps[-1].asks, "proof")
for s in steps:
    want(f"«{s.code}» закривається рівно одним способом",
         [bool(s.button), bool(s.writes), s.auto].count(True), 1)

# ── запис курсу в картку ─────────────────────────────────────────────
#
# Справжня функція з opflow, без Telegram: запис курсу й тарифу ставить
# суму в доларах, а запис без них крок не закриває.
src = (ROOT / "services/bot/handlers/opflow.py").read_text(encoding="utf-8")
body = src[src.index("async def _cny_terms("):src.index("# ── перед відправкою клієнту")]
LOCKED: list[str] = []


async def _lock(session, deal_id, field, user_id):
    LOCKED.append(field)

ns = {"AsyncSession": object,
      "deal_repo": types.SimpleNamespace(_lock=_lock)}
exec(compile("from __future__ import annotations\nimport re\n" + body, "opflow._cny_terms",
             "exec"), ns)
terms = ns["_cny_terms"]

deal = types.SimpleNamespace(id=1, rate=None, tariff=None, from_amount=None,
                             review_reasons=["LOW_CONFIDENCE", "HIGH_VALUE"],
                             from_currency="USD", from_method="UNKNOWN",
                             to_amount=D("34670"), to_currency="CNY")
warn = asyncio.run(terms(None, deal, "Тариф -2% + курс 6,62 за пионер"))
want("запис курсу: попереджень немає", warn, None)
want("сума в доларах і курс на картці",
     (deal.from_amount, deal.from_currency, deal.rate, deal.tariff),
     (D("5344"), "USD", D("6.62"), D("2")))
want("клієнт платить Payoneer", deal.from_method, PaymentMethod.PAYONEER)
want("попередження «разобрал не полностью» знято, решта лишилась",
     deal.review_reasons, ["HIGH_VALUE"])
want("суми й курс замкнені від розпізнавання",
     sorted(set(LOCKED)), ["from_amount", "rate", "tariff", "to_amount"])
want("суми в межах правил бази (> 0)",
     deal.from_amount > 0 and deal.to_amount > 0, True)

bad = types.SimpleNamespace(id=2, rate=None, tariff=None, from_amount=None,
                            review_reasons=["LOW_CONFIDENCE"],
                            from_currency=None, from_method="UNKNOWN",
                            to_amount=D("100"), to_currency="CNY")
want("запис без курсу крок не закриває й каже чому",
     bool(asyncio.run(terms(None, bad, "ждём ответ от Китая"))), True)
want("і нічого на картці не міняє", (bad.rate, bad.from_amount), (None, None))

# ── підключення ──────────────────────────────────────────────────────
rec = src[src.index("async def record("):src.index('@router.callback_query(F.data.startswith("rec:"))')]
hook = src[src.index("async def _hook("):src.index("def _uah_recount(")]
want("запис на кроці курсу рахує суму",
     'code == "rate"' in hook and "_cny_terms(session, deal, body)" in hook
     and "_hook(session, deal, step, body)" in rec, True)
want("невдалий запис не закриває крок",
     "return warn, warn is None" in hook and "step.writes and close" in rec, True)
priv = (ROOT / "services/bot/handlers/private.py").read_text(encoding="utf-8")
want("сапорт може писати в картку в особистому чаті з ботом",
     "_record_into_card(bot, session, staff, message)" in priv
     and "opflow.record(bot, session, deal, staff, body," in priv, True)
want("але чужий крок-запис текстом у приваті не закривається",
     "step.shared or step.actor is None or step.actor is staff.acting" in priv,
     True)

print("\nПІДСУМОК:", "усе зійшлося" if ok else "Є РОЗБІЖНОСТІ")
sys.exit(0 if ok else 1)
