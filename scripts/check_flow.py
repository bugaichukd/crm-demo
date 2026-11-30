#!/usr/bin/env python3
"""Чи правильно йдуть кроки операції.

Кроки живуть окремо від статусу навмисно: статус бачать усі й він має
лишатись грубим, а кроки описують, що відбувається всередині «в роботі»,
і в кожного типу операції свої.

Ціна помилки тут не падіння, а те, що оператор робить дію не в той
момент: просить реквізити клієнта до того, як гроші зайшли, або звітує
за крок, якого не робив. Тому перевіряємо саме порядок і те, кого на
якому кроці чекають.

Запуск: python3 scripts/check_flow.py
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "packages"))


def load(path: Path, name: str, extra: dict | None = None) -> dict:
    """Виконати модуль без Python 3.11: StrEnum зʼявився саме там."""
    src = path.read_text(encoding="utf-8")
    src = src.replace(
        "from enum import StrEnum",
        "from enum import Enum\n\n\nclass StrEnum(str, Enum):\n    pass\n")
    ns: dict = {"__name__": name}
    ns.update(extra or {})
    # dataclass шукає модуль за __name__ у sys.modules — без цього
    # рядка він падає на порожньому записі.
    holder = types.ModuleType(name)
    holder.__dict__.update(ns)
    sys.modules[name] = holder
    exec(compile(src, str(path), "exec"), holder.__dict__)
    return holder.__dict__


enums = load(ROOT / "packages/fxcore/enums.py", "fxcore.enums")
mod = types.ModuleType("fxcore.enums")
mod.__dict__.update(enums)
sys.modules["fxcore.enums"] = mod
flow = load(ROOT / "packages/fxcore/flow.py", "fxcore.flow")

OperationType = enums["OperationType"]
StaffRole = enums["StaffRole"]

ok = True


def want(label: str, got, exp) -> None:
    global ok
    good = got == exp
    ok = ok and good
    print(("✓ " if good else "✗ ") + label)
    if not good:
        print("   отримано:", got, "\n   очікували:", exp)


class Deal:
    def __init__(self, op):
        self.operation_type = op
        self.requisites = None


# ── порядок кроків «Прийом БН» ──
#
# Записаний з розбору живої операції: клієнт платить на наші реквізити,
# оператор підтверджує зарахування, і лише потім потрібні реквізити
# клієнта на виплату. Питати їх раніше означає збирати дані на операцію,
# якої може не бути.
d = Deal(OperationType.IN_UAH)   # ланцюжок без тарифу й інвойсу
walked = []
step = flow["current"](d)
while step is not None:
    walked.append((step.code, step.actor, step.button))
    step = flow["advance"](d)

want("кроків рівно п'ять", len(walked), 5)
want("порядок кроків", [c for c, _, _ in walked],
     ["payin", "await_money", "client_req", "payout", "proof"])
want("реквізити клієнта просять ПІСЛЯ зарахування",
     [c for c, _, _ in walked].index("client_req")
     > [c for c, _, _ in walked].index("await_money"), True)
want("реквізити клієнта вписує саппорт",
     dict((c, a) for c, a, _ in walked)["client_req"], StaffRole.SUPPORT)
want("решту кроків робить оператор",
     {a for c, a, _ in walked if c != "client_req"}, {StaffRole.OPERATOR})
want("у кожного кроку є підпис кнопки",
     [c for c, _, b in walked if not b], [])
want("після останнього кроку все пройдено", flow["done"](d), True)

# ── типи без опису працюють як раніше ──
other = Deal(OperationType.OUT_ZL)
want("неописаний тип не має кроків", flow["current"](other), None)
want("і не вважається пройденим", flow["done"](other), False)

# ── позначка зберігається в заявці, а не в памʼяті ──
half = Deal(OperationType.IN_UAH)
flow["advance"](half)
want("позначка кроку лежить у заявці",
     half.requisites.get("_step"), "await_money")
want("відновлення з позначки",
     flow["current"](half).code, "await_money")

# ── кроки мають бути підключені, а не просто описані ──
#
# Ланцюжок без обробника — це картка з кнопкою, яка мовчить. Перевіряємо
# зв'язки по тексту: виконати обробники тут нічим, вони вимагають
# Telegram і базу.
import re  # noqa: E402

opflow = (ROOT / "services/bot/handlers/opflow.py").read_text(encoding="utf-8")
cards = (ROOT / "services/bot/cards.py").read_text(encoding="utf-8")
main = (ROOT / "services/bot/main.py").read_text(encoding="utf-8")
private = (ROOT / "services/bot/handlers/private.py").read_text(encoding="utf-8")
proof = (ROOT / "services/bot/handlers/proof.py").read_text(encoding="utf-8")

want("роутер кроків підключений", "include_router(opflow.router)" in main, True)
want("кнопка кроку шле step:", 'callback_data=f"step:{' in cards, True)
want("обробник step: є", 'F.data.startswith("step:")' in opflow, True)

for state, who in ((["PAYIN_NEW"], "реквізити від оператора"),
                   (["PAYIN_LABEL"], "назва для збереження"),
                   (["CLIENT_REQ"], "реквізити клієнта")):
    want(f"текстовий крок роздається: {who}",
         f"opflow.{state[0]}" in private, True)

want("чужий крок не можна натиснути",
     "Этот шаг делает" in opflow, True)
want("хід передається вголос", "async def _call" in opflow, True)
want("останній крок закривається після відправки клієнту",
     'step.asks == "proof"' in proof, True)
want("реквізити видно на картці",
     "oprecord.PAYIN" in cards and "oprecord.CLIENT_REQ" in cards, True)
want("на картці видно, скільки зайшло",
     "не хватает" in cards, True)


# ── кілька реквізитів і часткове зарахування ──
#
# Клієнт просить половину на картку, половину в USDT; гроші приходять
# двома переказами. Одне поле означало б, що другий запис стирає перший
# — і в суперечці «я платив на другі реквізити» не буде чим відповісти.
oprec = load(ROOT / "packages/fxcore/oprecord.py", "fxcore.oprecord")


class Simple:
    def __init__(self, amount=None):
        self.requisites = None
        self.from_amount = amount


d2 = Simple()
oprec["add"](d2, oprec["PAYIN"], "Приват 4441", "Иван", label="Приват UAH")
oprec["add"](d2, oprec["PAYIN"], "Моно 5375", "Иван", label="Моно UAH")
want("два набори реквізитів зберігаються обидва",
     len(oprec["rows"](d2, oprec["PAYIN"])), 2)
want("перший не затерся",
     oprec["rows"](d2, oprec["PAYIN"])[0]["body"], "Приват 4441")
want("у кожного запису є автор і час",
     all(r.get("by") and r.get("at")
         for r in oprec["rows"](d2, oprec["PAYIN"])), True)

from decimal import Decimal  # noqa: E402

d3 = Simple(Decimal("2500"))
oprec["add"](d3, oprec["CREDITS"], "1500", "Иван")
want("часткове зарахування рахується", oprec["credited"](d3), Decimal("1500"))
oprec["add"](d3, oprec["CREDITS"], "1000", "Иван")
want("частини складаються", oprec["credited"](d3), Decimal("2500"))
want("видно, скільки чекали", oprec["expected"](d3), Decimal("2500"))

# ── повтор кроку не рухає операцію вперед ──
d4 = Deal(OperationType.IN_UAH)
flow["advance"](d4)                       # пройшли «выдать реквизиты»
want("пройдений крок можна повторити",
     [s.code for s in flow["passed"](d4)], ["payin"])
want("майбутні кроки повторити не можна",
     "client_req" in [s.code for s in flow["passed"](d4)], False)
want("крок назад повертає попередній",
     flow["back"](d4).code, "payin")

opflow = (ROOT / "services/bot/handlers/opflow.py").read_text(encoding="utf-8")
want("повтор не зсуває позначку кроку",
     'data.get("_repeat")' in opflow, True)
want("часткове зарахування лишає заявку на кроці",
     "не хватает" in opflow, True)
want("є вихід «этого достаточно»", 'enough:' in opflow, True)


# ── кроки працюють і в групі, і в приваті ──
#
# Оператор робить кроки там, де бачить картку, — у групі. Роздача
# текстових відповідей жила тільки в приватному діалозі, і повідомлення
# з реквізитами в групі не потрапляло нікуди: бот питав і мовчав.
want("кроки роздаються в групі", "STEPS_IN_GROUP" in opflow, True)
want("усі текстові кроки є в груповій роздачі",
     all(k in opflow.split("STEPS_IN_GROUP")[1][:400]
         for k in ("PAYIN_NEW", "PAYIN_LABEL", "MONEY", "CLIENT_REQ")), True)
want("груповий обробник не чіпає приват",
     'router.message.filter(F.chat.type.in_({"group", "supergroup"}))'
     in opflow, True)
want("і пропускає чуже далі", "SkipHandler" in opflow, True)


# ── питання й відповідь прибираються одразу ──
#
# Після реквізитів бот ставить ще одне питання — чи запамʼятати. Якби
# прибирання чекало кінця кроку, у чаті висіли б обидва питання й
# відповідь між ними.
want("є спільне прибирання", "async def consume(" in opflow, True)
want("група прибирає одразу після відповіді",
     opflow.index("await consume(bot, message, state)")
     < opflow.index("await staff_repo.clear_state(session, message.from_user.id)"),
     True)
want("приват прибирає тим самим кодом",
     "opflow.consume(bot, message, state)" in private, True)
want("питання «запамʼятати» теж лишає слід",
     "prompt_msg_id=ask.message_id" in opflow, True)


# ── питання кроку мають памʼятати свій id ──
#
# Інакше прибирати потім нічого: повідомлення висить, людина відповідає
# під ним, а крок уже минув — і відповідь тоне в тиші.
for ask in ("MONEY", "CLIENT_REQ", "PAYIN_NEW"):
    block = opflow.split(f"{ask}, deal_id=deal.id")
    want(f"питання {ask} запамʼятовує свій id",
         any("prompt_msg_id=ask.message_id" in b[:120] for b in block[1:]),
         True)

want("є кнопка на всю суму", 'allin:' in opflow, True)
want("кнопка дописує залишок, а не всю суму заявки",
     "left = want - oprecord.credited(deal)" in opflow, True)
want("відповідь на застаріле питання не тоне",
     "Этот вопрос уже отработал" in opflow, True)


# ── крок із сумою ніколи не стає глухим кутом ──
#
# Спершу кнопка «далі» зʼявлялась лише за наявності залишку. Коли вся
# сума вже зарахована, іти далі було нічим — і крок замикався.
# Саме питання суми в _start_ask (у plus() є свій step.asks == "money").
money_block = opflow.split("async def _start_ask(")[1] \
    .split('step.asks == "money"')[1].split("return")[0]
want("є кнопка на залишок", "allin:" in money_block, True)
want("і кнопка «все зашло» коли залишку немає",
     "enough:" in money_block, True)
want("кнопка далі є в обох випадках",
     money_block.count("InlineKeyboardButton(") >= 3, True)


# ── спільні кроки: «ждём клиента» відмічає і сапорт, і оператор ──
SHARED = {
    "IN_BANK": {"our_invoice", "await_money"},
    "IN_PAYONEER": {"terms", "payin", "await_money"},
    "IN_UAH": {"payin", "await_money"}, "IN_BANK_CASH": {"payin", "await_money"},
    "IN_PAYONEER_CASH": {"payin", "await_money"},
    "OUT_BANK": {"company", "wallet", "client_invoice", "await_usdt", "client_ok"},
    "OUT_CNY": {"await_pion", "requisites"},
    "OUT_PAYONEER": {"wallet", "await_usdt"},
    "IN_USDT_CASH": {"wallet", "await_usdt"},
    "IN_CASH_CASH": {"client_ok"}, "OUT_UAH": {"paid"},
    "OUT_CASH_USDT": {"client_wallet"},
}
for op, steps_ in flow["FLOWS"].items():
    got = {s.code for s in steps_ if s.shared}
    want(f"{op.name}: спільні кроки {sorted(SHARED.get(op.name, set()))}",
         got, SHARED.get(op.name, set()))
may = flow["may_press"]
st = next(s for s in flow["FLOWS"][OperationType.IN_BANK] if s.code == "await_money")
want("«Деньги зашли»: сапорт може", may(st, StaffRole.SUPPORT), True)
want("«Деньги зашли»: оператор може", may(st, StaffRole.OPERATOR), True)
want("«Деньги зашли»: казначей ні", may(st, StaffRole.TREASURER), False)
st = next(s for s in flow["FLOWS"][OperationType.IN_BANK] if s.code == "payout")
want("«Выплачено» — лише оператор, сапорт ні", may(st, StaffRole.SUPPORT), False)

# ── Прием БН: тариф і інвойс клієнта перед реквізитами ──
want("Прием БН: порядок",
     [s.code for s in flow["FLOWS"][OperationType.IN_BANK]],
     ["terms", "our_invoice", "await_money", "client_req", "payout", "proof"])
want("Прием БН: хвіст — ті самі кроки, що в Payoneer/UAH, без реквізитів",
     flow["FLOWS"][OperationType.IN_BANK][2:] == flow["FLOWS"][OperationType.IN_UAH][1:],
     True)
_old2 = Deal(OperationType.IN_BANK)
_old2.requisites = {"_step": "payin"}
want("Прием БН на старому кроці реквізитів чекає грошей",
     flow["current"](_old2).code, "await_money")
_pay = Deal(OperationType.IN_UAH)
_pay.requisites = {"_step": "payin"}
want("Прием UAH — крок реквізитів лишився", flow["current"](_pay).code, "payin")
want("Прием Payoneer: спершу тариф, далі ланцюжок Прием UAH",
     [s.code for s in flow["FLOWS"][OperationType.IN_PAYONEER]],
     ["terms"] + [s.code for s in flow["FLOWS"][OperationType.IN_UAH]])

# ── борг: рахується з картки, а не окремим числом ──
_op = load(ROOT / "packages/fxcore/oprecord.py", "fxcore.oprecord")
from decimal import Decimal as _D
class _Debt:
    def __init__(self, want, credits, flag):
        self.from_amount = _D(want) if want is not None else None
        self.requisites = {"_credits": [{"body": c} for c in credits]}
        if flag:
            self.requisites["_debt"] = True
want("борг: без позначки — немає", _op["debt"](_Debt("10000", ["5000"], False)), None)
want("борг: 10000 − 5000 = 5000", _op["debt"](_Debt("10000", ["5000"], True)), _D("5000"))
want("борг: доплатили частину — 2000", _op["debt"](_Debt("10000", ["5000", "3000"], True)), _D("2000"))
want("борг: доплатили все — немає", _op["debt"](_Debt("10000", ["5000", "5000"], True)), None)
want("борг: суми не знаємо — немає", _op["debt"](_Debt(None, ["5000"], True)), None)

_old = Deal(OperationType.IN_BANK)
_old.requisites = {"_step": "invoice_in"}
want("заявка на старому кроці «invoice_in» стоїть на «our_invoice»",
     flow["current"](_old).code, "our_invoice")

# ── «+» — «отримано» ──
oprec = load(ROOT / "packages/fxcore/oprecord.py", "fxcore.oprecord")
for t, exp in (("+", True), (" + ", True), ("++", True), ("➕", True),
               ("плюс", True), ("зашло", True), ("Зашло!", True),
               ("всё пришло", True), ("получили", True), ("отримали", True),
               ("зашли все", True), ("+ зашло", True), ("1500 +", False),
               ("1500 зашло", False), ("+380", False), ("не зашло", False),
               ("", False)):
    want(f"«{t}» — це «+»: {exp}", oprec["is_plus"](t), exp)
codes = {s.code for steps_ in flow["FLOWS"].values() for s in steps_}
want("«+» закриває лише кроки, що існують", oprec["RECEIVED_STEPS"] <= codes, True)
want("«+» не закриває «выплачено/отправлено/подтверждение»",
     oprec["RECEIVED_STEPS"] & {"payout", "to_china", "proof", "pay", "payin"},
     set())

print("\nПІДСУМОК:", "усе зійшлося" if ok else "Є РОЗБІЖНОСТІ")
sys.exit(0 if ok else 1)
