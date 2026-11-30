#!/usr/bin/env python3
"""Пополнение Payoneer, Принять БН — выдать кэш, Cash-Cash, Оплата UAH.

Кроки кожної операції й те, що бот робить із записами в картку: рахує
USDT за тарифом, веде залишок неоплачених інвойсів, складає гривні по
картках. Фрази — ті, якими це пишуть у переписці; номери карток вигадані.

Перевіряється справжня функція з opflow (_hook), а не її копія: перший
збій PayPal навчив, що підставна копія збереження нічого не ловить.

Запуск: python3 scripts/check_ops.py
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

from fxcore import flow, opmath  # noqa: E402
from fxcore.enums import OperationType as Op, PaymentMethod, StaffRole  # noqa: E402

ok = True


def want(label: str, got, exp) -> None:
    global ok
    good = got == exp
    ok = ok and good
    print(("✓ " if good else "✗ ") + label)
    if not good:
        print("   отримано:", got, "\n   очікували:", exp)


# ── розбір чисел ─────────────────────────────────────────────────────
want("«10000 1%» → сума й тариф", opmath.payoneer_terms("10000 1%"),
     (D("10000"), D("1")))
want("10000 − 1% = 9 900", opmath.after_tariff(D("10000"), D("1")), D("9900.00"))
want("15586,1 − 1% = 15 430,23 (центи вниз)",
     opmath.after_tariff(D("15586.1"), D("1")), D("15430.23"))
want("картка одним рядком не стає сумою",
     opmath.uah("4441000000000001\n15200 грн"), [D("15200")])
want("картка групами по чотири — теж",
     opmath.uah("4441 0000 0000 0002\n43583 грн"), [D("43583")])
want("список із номерами й різними написаннями",
     opmath.uah("1) 75,023.52 ₴\n2) 60.000 грн\n3) 6,576.36 ₴"),
     [D("75023.52"), D("60000"), D("6576.36")])
want("«20 000 грн» — тисячі через пробіл",
     opmath.uah("5168000000000003\n20 000 грн"), [D("20000")])
want("час поруч не стає сумою, коли є «грн»",
     opmath.uah("4441… 43583 грн, до 18:00"), [D("43583")])
want("телефон не стає сумою", opmath.amounts("+380 (98) 023 97 86"), [])
want("сума інвойсу Payoneer у різних написаннях",
     [opmath.amounts(x) for x in ("814", "3,426.32", "5,045.54")],
     [[D("814")], [D("3426.32")], [D("5045.54")]])
want("гривні за курсом: (21265+20000+27500+14000+15200)/45,05 = 2174,58",
     opmath.by_rate(D("97965"), D("45.05")), D("2174.58"))

# ── кроки ─────────────────────────────────────────────────────────────
F = flow.FLOWS
want("Пополнение Payoneer", [s.code for s in F[Op.OUT_PAYONEER]],
     ["terms", "wallet", "await_usdt", "pay"])
want("Принять БН — выдать кэш: початок як у Прием БН",
     [s.code for s in F[Op.IN_BANK_CASH]],
     ["payin", "await_money", "cash_place", "proof"])
want("і ті самі кроки, а не копії",
     F[Op.IN_BANK_CASH][0] is F[Op.IN_UAH][0]
     and F[Op.IN_BANK_CASH][1] is F[Op.IN_UAH][1], True)
want("Cash-Cash", [s.code for s in F[Op.IN_CASH_CASH]],
     ["terms", "pickup", "proof", "client_ok"])
want("Оплата UAH", [s.code for s in F[Op.OUT_UAH]],
     ["rate", "cards", "paid", "proof"])
want("Оплата ZL поки без кроків (прикладів у переписці немає)",
     F.get(Op.OUT_ZL), None)
want("гошик і Прочий доход — тільки вручну, без кроків",
     (F.get(Op.IN_GOSHIK), F.get(Op.IN_OTHER)), (None, None))
want("Payoneer CASH — ланцюжок БН CASH", F[Op.IN_PAYONEER_CASH] is F[Op.IN_BANK_CASH],
     True)
want("Прием Payoneer — тариф + ланцюжок Прием UAH", F[Op.IN_PAYONEER][1:] == F[Op.IN_UAH], True)
want("Прием БН — той самий ланцюжок після тарифу й інвойсу, без реквізитів",
     F[Op.IN_BANK][2:] == F[Op.IN_UAH][1:], True)
want("USDT CASH", [s.code for s in F[Op.IN_USDT_CASH]],
     ["wallet", "await_usdt", "cash_place", "proof"])
want("CASH USDT", [s.code for s in F[Op.OUT_CASH_USDT]],
     ["terms", "pickup", "client_wallet", "proof"])
from fxcore.enums import OPERATION_CHOICES  # noqa: E402
want("кожен тип зі списку 1С має кроки, крім ручних і ZL",
     sorted(o.value for o in OPERATION_CHOICES
            if o not in F and o not in (Op.IN_GOSHIK, Op.IN_OTHER, Op.OUT_ZL)),
     [])
for op in (Op.OUT_PAYONEER, Op.IN_BANK_CASH, Op.IN_CASH_CASH, Op.OUT_UAH,
           Op.IN_USDT_CASH, Op.OUT_CASH_USDT):
    for s in F[op]:
        want(f"{op.value} · «{s.code}» закривається рівно одним способом",
             [bool(s.button), bool(s.writes), s.auto].count(True), 1)
want("умови й курс пише сапорт",
     [F[op][0].actor for op in (Op.OUT_PAYONEER, Op.IN_CASH_CASH, Op.OUT_UAH)],
     [StaffRole.SUPPORT] * 3)
want("місто й контакт видачі пише сапорт",
     (F[Op.IN_BANK_CASH][2].actor, bool(F[Op.IN_BANK_CASH][2].writes)),
     (StaffRole.SUPPORT, True))
want("видачу й розрахунок клієнту шле бот (підтвердження)",
     [F[op][-1].asks if op != Op.IN_CASH_CASH else F[op][2].asks
      for op in (Op.IN_BANK_CASH, Op.IN_CASH_CASH, Op.OUT_UAH)],
     ["proof"] * 3)
want("крок у борг і крок дописати картку приймають записи",
     (F[Op.OUT_PAYONEER][2].accepts, F[Op.OUT_UAH][2].accepts), (True, True))

# ── записи в картку: справжній _hook ─────────────────────────────────
src = (ROOT / "services/bot/handlers/opflow.py").read_text(encoding="utf-8")
chunk = src[src.index("async def _cny_terms("):src.index("# ── перед відправкою клієнту")]
LOCKED: list[str] = []


async def _lock(session, deal_id, field, user_id):
    LOCKED.append(field)

ns = {"AsyncSession": object, "D": D,
      "deal_repo": types.SimpleNamespace(_lock=_lock)}
exec(compile("from __future__ import annotations\nimport re\nfrom decimal import Decimal\n"
             + chunk, "opflow._hook", "exec"), ns)
hook = ns["_hook"]
MODEL = (ROOT / "packages/fxcore/models/deal.py").read_text(encoding="utf-8")
POSITIVE = re.findall(r'CheckConstraint\("(\w+) IS NULL OR \1 > 0"', MODEL)


def deal(op, **kw):
    base = dict(id=1, operation_type=op, requisites={}, rate=None, tariff=None,
                from_amount=None, from_currency=None, from_method="UNKNOWN",
                to_amount=None, to_currency=None, to_method="UNKNOWN",
                review_reasons=["LOW_CONFIDENCE"])
    return types.SimpleNamespace(**{**base, **kw})


def step(op, code):
    return next(s for s in F[op] if s.code == code)


def run(d, code, text):
    return asyncio.run(hook(None, d, step(d.operation_type, code), text))


def rules_ok(d) -> bool:
    return all(getattr(d, c) is None or getattr(d, c) > 0 for c in POSITIVE)


# Продажа БН: компанія, баланс і тариф
sb = deal(Op.OUT_BANK, to_amount=D("50000"), to_currency="USD")
want("«кр 79999 -0.7» закриває крок", run(sb, "company", "кр 79999 -0.7"), (None, True))
want("тариф 0,7, клієнт платить 50 352,47 USDT; баланс сумою угоди не стає",
     (sb.tariff, sb.from_amount, sb.from_currency, sb.to_amount),
     (D("0.7"), D("50352.47"), "USDT", D("50000")))
want("компанію бот не запам'ятовує", "_company" in sb.requisites, False)
sc = deal(Op.OUT_BANK)
run(sc, "company", "KR, 5671.04/0.9945 = 5702.403")
want("розрахунок «5671.04/0.9945 = 5702.403» → 5671.04 → 5702.403 USDT, тариф 0,55",
     (sc.to_amount, sc.from_amount, sc.tariff), (D("5671.04"), D("5702.403"), D("0.55")))
want("і без назви компанії крок закривається (математика однаково є)",
     run(deal(Op.OUT_BANK), "company", "79999 0.7"), (None, True))

# Прием Payoneer: тариф і розрахунок
for text, exp in (("5000-2% = 4900", (D("2"), D("5000"), D("4900"))),
                  ("2%", (D("2"), D("5000"), D("4900.00")))):
    pi = deal(Op.IN_PAYONEER, from_amount=D("5000"), from_currency="USD")
    want(f"Прием Payoneer «{text}» закриває крок", run(pi, "terms", text), (None, True))
    want(f"Прием Payoneer «{text}» → тариф, 5000 USD → 4900 USDT",
         (pi.tariff, pi.from_amount, pi.to_amount), exp)
want("Прием Payoneer без тарифу — крок стоїть і пояснює",
     run(deal(Op.IN_PAYONEER), "terms", "ок")[1], False)

# Прием БН: тариф і розрахунок
for text, exp in (("1.5% 9850", D("9850")),
                  ("тариф 1,5%, к выплате 9850 USDT", D("9850")),
                  ("1,5%", D("9850.00"))):
    b = deal(Op.IN_BANK, from_amount=D("10000"), from_currency="USD",
             to_currency="USDT")
    run(b, "terms", text)
    want(f"Прием БН «{text}» → тариф 1,5% і {exp} USDT",
         (b.tariff, b.to_amount, b.to_currency), (D("1.5"), exp, "USDT"))

# Пополнение Payoneer: так, як пишуть у чаті клієнта
pp = deal(Op.OUT_PAYONEER)
want("«10000-1% = 9900» → 10 000 USD Payoneer, 9 900 USDT, тариф 1%",
     (run(pp, "terms", "10000-1% = 9900"), pp.to_amount, pp.from_amount, pp.tariff),
     ((None, True), D("10000"), D("9900.00"), D("1")))
pp2 = deal(Op.OUT_PAYONEER)
run(pp2, "terms", "10000-0.8% = 9920")
want("«10000-0.8% = 9920» → 9 920 USDT", pp2.from_amount, D("9920.00"))

# Що бот читає з чату клієнта: гаманець і «+ сума»
import re as _re
_src = (ROOT / "services/bot/handlers/opflow.py").read_text(encoding="utf-8")
_ns: dict = {"re": _re}
exec("\n".join(l for l in _src.splitlines()
               if l.startswith(("_WALLET_RX", "_PLAIN_SUM", "                        re.I)"))), _ns)
W, P = _ns["_WALLET_RX"], _ns["_PLAIN_SUM"]
want("гаманець TRC20 у тексті знаходиться",
     bool(W.search("Сюда отправляйте TAbcdefghijkmnopqrstuvwxyz12345678")), True)
want("звичайний текст — не гаманець", bool(W.search("Ждем usdt")), False)
for t, exp in (("+\n9,900", True), ("+ 15,430.239", True), ("814", True),
               ("3,426.32", True), ("Все есть?", False), ("10000-814 = 3976", False)):
    want(f"«{t!r}» — проста сума: {exp}", bool(P.match(t)), exp)

# Пополнение Payoneer
p = deal(Op.OUT_PAYONEER)
want("умови «10000 1%» закривають крок", run(p, "terms", "10000 1%"), (None, True))
want("на картці: 9 900 USDT → 10 000 USD Payoneer",
     (p.from_amount, p.from_currency, p.to_amount, p.to_currency, p.to_method),
     (D("9900.00"), "USDT", D("10000"), "USD", PaymentMethod.PAYONEER))
want("без тарифу крок стоїть і пояснює",
     (bool(run(deal(Op.OUT_PAYONEER), "terms", "10000")[0]),
      run(deal(Op.OUT_PAYONEER), "terms", "10000")[1]), (True, False))
want("оплата в борг до USDT — записується, крок не рухає",
     run(p, "await_usdt", "814"), (None, False))
for amount in ("636", "1341", "1382", "1349", "502", "1190"):
    run(p, "pay", amount)
want("часткова оплата крок не закриває",
     (opmath.total(p.requisites["_payments"]), run(p, "pay", "1,000.00")),
     (D("7214"), (None, False)))
want("коли оплачено всю суму — крок закривається",
     run(p, "pay", "1786"), (None, True))
want("без суми — пояснення, а не мовчазний запис",
     bool(run(p, "pay", "готово")[0]), True)
want("Payoneer у межах правил бази", rules_ok(p), True)

# Оплата UAH
u = deal(Op.OUT_UAH)
want("курс партнера закриває крок", run(u, "rate", "45,05"), (None, True))
want("без курсу — пояснення", bool(run(deal(Op.OUT_UAH), "rate", "ок")[0]), True)
want("перша картка закриває крок карток",
     run(u, "cards", "4441000000000001\n15200 грн"), (None, True))
for text in ("4441000000000004\n14000 грн", "4874000000000005\n27500 грн",
             "4441000000000006\n20 000 грн"):
    run(u, "paid", text)
want("ще картки на кроці оплати — дописуються, крок не рухають",
     run(u, "paid", "4323000000000007\n21265 грн"), (None, False))
want("гривні складено, USDT пораховано за курсом",
     (u.to_amount, u.to_currency, u.from_amount, u.from_currency),
     (D("97965"), "UAH", D("2174.58"), "USDT"))
want("Оплата UAH у межах правил бази", rules_ok(u), True)

# Решта кроків-записів закриваються самим записом.
want("Принять БН — кэш: місто й контакт — просто запис",
     run(deal(Op.IN_BANK_CASH), "cash_place", "Одеса, 0938449288"), (None, True))
want("Cash-Cash: умови — просто запис",
     run(deal(Op.IN_CASH_CASH), "terms", "-3% + курс 44,78, к выдаче 73705 евро"),
     (None, True))
cc = deal(Op.IN_CASH_CASH, from_amount=D("3900000"), from_currency="UAH")
run(cc, "terms", "-3% + курс 44,78, к выдаче 73705 евро")
want("Cash-Cash: сума до видачі й валюта стають на картку",
     (cc.from_amount, cc.from_currency, cc.to_amount, cc.to_currency,
      cc.rate, cc.tariff),
     (D("3900000"), "UAH", D("73705"), "EUR", D("44.78"), D("3")))
want("сума видачі в будь-якому порядку слів",
     [opmath.issue(t) for t in ("73705 евро к выдаче, курс 44,78",
                                "выдать 85089 usdt", "к выдаче 73 705")],
     [(D("73705"), "EUR"), (D("85089"), "USDT"), (D("73705"), None)])
want("курс — не сума видачі",
     opmath.issue("к выдаче курс 44,78 сумма 73705"), (D("73705"), None))
want("Cash-Cash у межах правил бази", rules_ok(cc), True)
cu = deal(Op.OUT_CASH_USDT, from_amount=D("500000"), from_currency="UAH")
run(cu, "terms", "-2%, курс 44,9, к выдаче 10913")
want("CASH USDT: сума до видачі й USDT без підказки валюти",
     (cu.to_amount, cu.to_currency, cu.rate, cu.tariff),
     (D("10913"), "USDT", D("44.9"), D("2")))
want("поля, які поставив запис, замкнені від розпізнавання",
     {"from_amount", "to_amount"} <= set(LOCKED), True)

# ── підключення ──────────────────────────────────────────────────────
opsrc = src
priv = (ROOT / "services/bot/handlers/private.py").read_text(encoding="utf-8")
cards = (ROOT / "services/bot/cards.py").read_text(encoding="utf-8")
want("записи на кроках-подіях приймаються і в групі, і в приваті",
     "(step.writes or step.accepts)" in opsrc
     and "(step.writes or step.accepts)" in priv, True)
want("картка показує залишок інвойсів і гривні по картках",
     '"_payments"' in cards and '"_uah"' in cards, True)

# ── підтвердження після «Оплачено» не перехоплюється записом ──────────
#
# Оператор натиснув «Оплачено», написав «пруф» — і замість передперегляду
# для клієнта бот спитав «Это к какой заявке?» зі списком чужих заявок:
# текст забрав запис у картку, бо обробник кроків стоїть раніше за
# обробник підтвердження.
grp = opsrc[opsrc.index("async def on_group_text("):]
want("поки бот чекає відповіді на інше питання, запис у картку мовчить",
     grp.index("if state is not None and name is None:")
     < grp.index("_maybe_record("), True)
want("після запису суми й тарифу попередження «разобрал не полностью» знято",
     (p.review_reasons, u.review_reasons), ([], []))

print("\nПІДСУМОК:", "усе зійшлося" if ok else "Є РОЗБІЖНОСТІ")
sys.exit(0 if ok else 1)
