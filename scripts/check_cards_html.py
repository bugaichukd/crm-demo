"""Картки збираються в правильний HTML.

Telegram не показує повідомлення з битою розміткою зовсім: «can't parse
entities». 15.10 одна змінна в _sections перезаписала шапку картки
рядком, шапка склеїлась по літері, і картку заявки не вдавалось ні
оновити, ні відкрити заново, а з нею й список. Компіляція такого не
ловить: код правильний, неправильний лише текст.

Тут картки збираються на кількох типових станах заявки й перевіряються
так само суворо, як це робить Telegram: лише відомі теги, усі закриті,
і в правильному порядку.

Без aiogram і бази: цього немає на хості, де йдуть перевірки, тому їх
підмінено найпростішими заглушками.
"""

from __future__ import annotations

import enum
import re
import sys
import types
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "packages"), str(ROOT)]

if not hasattr(enum, "StrEnum"):             # Python 3.10 на хості
    # Через метаклас, а не «class StrEnum»: check_imports не любить класи
    # всередині if.
    _meta, _bases = type(enum.Enum), (str, enum.Enum)
    setattr(enum, "StrEnum",
            _meta("StrEnum", _bases, _meta.__prepare__("StrEnum", _bases)))


class _Button:
    def __init__(self, **kw):
        self.__dict__.update(kw)


aiogram = types.ModuleType("aiogram")
aiogram.Bot = object
atypes = types.ModuleType("aiogram.types")
atypes.InlineKeyboardButton = atypes.InlineKeyboardMarkup = _Button
atypes.Message = atypes.CallbackQuery = object
sys.modules.setdefault("aiogram", aiogram)
sys.modules.setdefault("aiogram.types", atypes)
for name in ("sqlalchemy", "sqlalchemy.ext", "sqlalchemy.ext.asyncio"):
    mod = types.ModuleType(name)
    mod.AsyncSession = object
    sys.modules.setdefault(name, mod)
logmod = types.ModuleType("fxcore.logging")
logmod.get_logger = lambda *a, **k: types.SimpleNamespace(
    info=lambda *a, **k: None, warning=lambda *a, **k: None,
    error=lambda *a, **k: None, debug=lambda *a, **k: None)
sys.modules["fxcore.logging"] = logmod
cfg = types.ModuleType("fxcore.config")
cfg.settings = types.SimpleNamespace(invoice_bot_username="", invoice_bot_token="")
sys.modules["fxcore.config"] = cfg
inv = types.ModuleType("fxcore.invoices")
inv.enabled = lambda: False
sys.modules["fxcore.invoices"] = inv

from fxcore.enums import DealStatus, OperationType, StaffRole  # noqa: E402
from services.bot import cards  # noqa: E402

ok = True


def want(label: str, got, exp) -> None:
    global ok
    good = got == exp
    ok = ok and good
    print(("✓ " if good else "✗ ") + label)
    if not good:
        print("   отримано:", got, "\n   очікували:", exp)


ALLOWED = {"b", "i", "u", "s", "code", "pre", "a", "blockquote", "tg-spoiler"}
_TAG = re.compile(r"<(/?)([^\s>/]*)[^>]*>")


def html_problem(text: str) -> str | None:
    """Те, на що поскаржився б Telegram, або None."""
    stack: list[str] = []
    for m in _TAG.finditer(text):
        closing, name = m.group(1), m.group(2).lower()
        if name not in ALLOWED:
            return f"невідомий тег «{m.group(0)}» на байті {len(text[:m.start()].encode())}"
        if closing:
            if not stack or stack[-1] != name:
                return f"закриття </{name}> без відкриття"
            stack.pop()
        else:
            stack.append(name)
    if stack:
        return f"не закриті: {stack}"
    if re.search(r"<(?![/a-z])", text.replace("&lt;", "")):
        return "голий «<» поза тегом"
    return None


class Deal:
    def __getattr__(self, _):
        return None


def deal(op, step, **req) -> Deal:
    d = Deal()
    d.id, d.public_no, d.priority, d.revision = 27, "151026-27", 0, 1
    d.operation_type, d.status = op, DealStatus.IN_PROGRESS
    d.from_amount, d.from_currency = Decimal("10000"), "USD"
    d.to_amount, d.to_currency = Decimal("9850"), "USDT"
    d.tariff = Decimal("1.5")
    d.operator_task_text = "дайте реквизиты <на прием> & услуги"
    d.at_operator = True
    d.requisites = {"_step": step, **req}
    return d


PAYIN = [{"body": "MERIDIAN LIMITED\nE-mail: a<b>@x.com & Co", "by": "demo",
          "at": "15.10 12:43", "label": ""}]
CASES = {
    "Прием БН · інвойс": deal(OperationType.IN_BANK, "our_invoice"),
    "Прием БН · реквізити відправлені": deal(
        OperationType.IN_BANK, "await_money", _payin=PAYIN,
        _to_client=[{"msg": 5, "what": "реквизиты"}],
        _files=[{"id": "x", "kind": "document", "name": "Invoice.pdf",
                 "purpose": "invoice"}]),
    "Прием БН · борг": deal(
        OperationType.IN_BANK, "client_req", _payin=PAYIN, _debt=True,
        _credits=[{"body": "5000"}]),
    "Продажа БН · гаманець": deal(OperationType.OUT_BANK, "wallet"),
    "PayPal · платники": deal(
        OperationType.IN_PAYPAL, "await",
        _payers=[{"key": "1:0", "name": "John <Sample>", "amount": "1500",
                  "msg": 1, "link": "T1", "state": ""}]),
}

for label, d in CASES.items():
    for who, render in (("сапорт", cards.render_support),
                        ("оператор", cards.render_operator)):
        try:
            text = render(d, "CL999 <test> & co", [])
        except Exception as exc:  # noqa: BLE001
            want(f"{label} · {who}: картка збирається", repr(exc), None)
            continue
        want(f"{label} · {who}: розмітка ціла", html_problem(text), None)
        want(f"{label} · {who}: шапка — назва чату й номер",
             text.startswith("<b>") and "151026-27" in text.split("\n")[0],
             True)
    for role in (StaffRole.SUPPORT, StaffRole.OPERATOR):
        try:
            cards.card_actions(d, role)
            fine = True
        except Exception as exc:  # noqa: BLE001
            fine = repr(exc)
        want(f"{label} · кнопки ({role.value})", fine, True)

want("борг видно на картці",
     "Долг клиента" in cards.render_support(CASES["Прием БН · борг"], "SC", []),
     True)

# ── хто що бачить на кроках грошей і виплати ──
def texts(d, role):
    kb = cards.card_actions(d, role)
    return [b.text for row in kb.inline_keyboard for b in row]


money = deal(OperationType.IN_BANK, "await_money", _credits=[{"body": "3000"}])
want("гроші: сапорт не бачить «Деньги зашли»",
     "✅ Деньги зашли" in texts(money, StaffRole.SUPPORT), False)
want("гроші: сапорт бачить «Вписать реквизиты клиента»",
     "💳 Вписать реквизиты клиента" in texts(money, StaffRole.SUPPORT), True)
want("гроші: сапорт «в долг» не бачить",
     any("долг" in t for t in texts(money, StaffRole.SUPPORT)), False)
want("гроші: оператор бачить «💸 Выплачено в долг» одразу",
     "💸 Выплачено в долг" in texts(money, StaffRole.OPERATOR), True)
want("гроші зайшли всі — «в долг» немає",
     "💸 Выплачено в долг" in texts(
         deal(OperationType.IN_BANK, "await_money", _credits=[{"body": "10000"}]),
         StaffRole.OPERATOR), False)
want("гроші: оператор бачить «Деньги зашли»",
     "✅ Деньги зашли" in texts(money, StaffRole.OPERATOR), True)
given = deal(OperationType.IN_BANK, "await_money",
             _client_req=[{"body": "IBAN"}])
want("реквізити вже дані — сапорт кнопки реквізитів не бачить",
     "💳 Вписать реквизиты клиента" in texts(given, StaffRole.SUPPORT), False)
part = deal(OperationType.IN_BANK, "payout", _credits=[{"body": "3000"}])
want("виплата, зайшла частина: оператор бачить «Выплачено в долг»",
     "💸 Выплачено в долг" in texts(part, StaffRole.OPERATOR), True)
want("виплата: сапорт не бачить ні виплати, ні боргу",
     any("Выплачено" in t for t in texts(part, StaffRole.SUPPORT)), False)
full = deal(OperationType.IN_BANK, "payout", _credits=[{"body": "10000"}])
want("виплата, зайшло все: звичайне «Выплачено»",
     ("💸 Выплачено" in texts(full, StaffRole.OPERATOR),
      "💸 Выплачено в долг" in texts(full, StaffRole.OPERATOR)), (True, False))
owe = deal(OperationType.IN_BANK, "proof", _credits=[{"body": "3000"}], _debt=True)
want("борг висить: «Пришёл остаток» бачать обидва",
     all("➕ Пришёл остаток" in texts(owe, r)
         for r in (StaffRole.SUPPORT, StaffRole.OPERATOR)), True)

# ── шапка, згортання картки оператора, підсумок ──
d = deal(OperationType.IN_BANK, "await_money")
first = cards.render_support(d, "Demo Exchange | CL999 🟡 Test", []).split("\n")[0]
want("шапка: номер · чат · тип · сума одним рядком",
     first, "<b>151026-27</b> · CL999 · Прием БН · <b>10 000 USD → 9 850 USDT</b>")
want("рядок «Тип сделки» лишився і в картці",
     "Тип сделки: Прием БН" in cards.render_support(d, "CL999", []), True)
want("оператор ще має кроки — картка не згортається",
     cards.operator_finished(deal(OperationType.OUT_BANK, "payout")), False)
want("лишився лише крок сапорта — картка оператора згортається",
     cards.operator_finished(deal(OperationType.OUT_BANK, "client_ok")), True)
want("усі кроки пройдено — згортається",
     cards.operator_finished(deal(OperationType.IN_BANK, "_done")), True)
want("згорнутий рядок",
     cards.render_operator_collapsed(deal(OperationType.OUT_BANK, "client_ok"),
                                     "Demo Exchange | CL999 Test"),
     "✅ <b>151026-27</b> · CL999 · Продажа БН · Выполнено")
summ = cards.operator_summary(CASES["Прием БН · реквізити відправлені"],
                              "CL999 <x>", [])
want("підсумок: розмітка ціла", html_problem(summ), None)
want("підсумок: без рядка «Задача», реквізити й файли на місці",
     ("Задача" in summ, "Отправлено клиенту" in summ, "Invoice.pdf" in summ),
     (False, True, True))

owed_done = deal(OperationType.IN_BANK, "_done", _credits=[{"body": "0"}], _debt=True)
want("кроки пройдено, борг висить: оператор бачить «➕ Пришёл остаток»",
     "➕ Пришёл остаток" in [b.text for row in
                            cards.operator_keyboard(owed_done).inline_keyboard
                            for b in row], True)
want("борг висить — картка оператора не згортається",
     cards.operator_finished(owed_done), False)

# ── тариф: пропуск кнопкою й читання з чату клієнта ──
from fxcore import opmath  # noqa: E402
co = deal(OperationType.OUT_BANK, "company")
want("крок «компания, сумма, тариф»: «⏭ Следующий шаг» у сапорта й оператора",
     all("⏭ Следующий шаг" in texts(co, r)
         for r in (StaffRole.SUPPORT, StaffRole.OPERATOR)), True)
want("на інших кроках «Пропустить» немає",
     "⏭ Следующий шаг" in texts(deal(OperationType.OUT_BANK, "wallet"),
                                 StaffRole.OPERATOR), False)
for t, exp in (("KR - 95к дол / ARC - 68к дол", True),
               ("5671.04/0.9945 = 5702.403", True), ("тариф 0,7%", True),
               ("курс 6,62", True), ("ждём", False), ("ок, подготовлю инв", False),
               ("Добрый день", False)):
    want(f"з чату клієнта «{t}» — умови: {exp}", opmath.looks_like_terms(t), exp)

# ── гроші раніше черги (Продажа БН: USDT до інвойсу) ──
inv = deal(OperationType.OUT_BANK, "client_invoice")
want("чекаємо інвойс: оператор може відмітити «✅ USDT зашли» заздалегідь",
     "✅ USDT зашли" in texts(inv, StaffRole.OPERATOR), True)
want("сапорт цієї кнопки не бачить",
     "✅ USDT зашли" in texts(inv, StaffRole.SUPPORT), False)
want("на кроці-записі (тариф) гроші заздалегідь не пропонуються",
     "✅ USDT зашли" in texts(deal(OperationType.OUT_BANK, "company"),
                             StaffRole.OPERATOR), False)
want("суми на картці — до копійок, без «,4700»",
     cards.money(Decimal("50352.4700")), "50 352,47")

# ── Пополнение Payoneer: куди платимо й оплата до USDT ──
pay = deal(OperationType.OUT_PAYONEER, "await_usdt",
           _invoices=[{"email": "a<b>@x.com", "purpose": "marketing", "number": "ABC-1"},
                      {"email": "c@y.com", "purpose": "design", "number": "ABC-2"}],
           _payments=["814"])
txt = cards.render_operator(pay, "CL999", [])
want("Payoneer: на картці інвойси клієнта з поштою й номером",
     ("Оплатить по инвойсам клиента" in txt, "ABC-2" in txt), (True, True))
want("Payoneer: перший інвойс позначено оплаченим", "ABC-1</code> · ✅ 814" in txt, True)
want("Payoneer: оплата до USDT видна", "Оплачено до поступления USDT" in txt, True)
want("Payoneer: розмітка ціла", html_problem(txt), None)
for t, n in (("abc.x@gmail.com\nmarketing services\nABC-1673-082026\n\n"
              "abc.x@gmail.com\nmarketing services\nABC-1674-082026", 2),
             ("abc@x.com / marketing / ABC-1 / def@y.com / design / INV 2045", 2),
             ("просто текст 814", 0)):
    want(f"інвойси з тексту: {n}", len(opmath.parse_invoices(t)), n)

# ── Прием Payoneer: борг так само, як у Прием БН ──
pin_money = deal(OperationType.IN_PAYONEER, "await_money", _credits=[{"body": "3000"}],
                 _client_req=[{"body": "T..."}])
want("Прием Payoneer: «💸 Выплачено в долг» в оператора на кроці грошей",
     "💸 Выплачено в долг" in texts(pin_money, StaffRole.OPERATOR), True)
want("Прием Payoneer: сапорт «в долг» не бачить",
     any("долг" in t for t in texts(pin_money, StaffRole.SUPPORT)), False)
pin_owe = deal(OperationType.IN_PAYONEER, "proof", _credits=[{"body": "3000"}], _debt=True)
want("Прием Payoneer: борг на картці й «➕ Пришёл остаток»",
     ("Долг клиента" in cards.render_support(pin_owe, "CL999", []),
      "➕ Пришёл остаток" in texts(pin_owe, StaffRole.OPERATOR)), (True, True))

# ── PayPal: «оплатил» → «зашло» кнопкою ──
pp1 = deal(OperationType.IN_PAYPAL, "await",
           _payers=[{"key": "1:0", "name": "John Sample", "amount": "1500",
                     "msg": 1, "link": "T1", "state": "", "paid_msg": -1}])
kb = [b.text for row in cards.operator_keyboard(pp1).inline_keyboard for b in row]
want("PayPal: оплатил → на картці «💰 John Sample · 1 500 $ зашло»",
     any(t.startswith("💰 John Sample") and t.endswith("зашло") for t in kb), True)
pp2 = deal(OperationType.IN_PAYPAL, "await",
           _payers=[{"key": "1:0", "name": "John Sample", "amount": "1500",
                     "msg": 1, "link": "T1", "state": ""}])
kb2 = [b.text for row in cards.operator_keyboard(pp2).inline_keyboard for b in row]
want("PayPal: ще не оплатив → «✅ … оплатил», «зашло» немає",
     (any("оплатил" in t for t in kb2), any("зашло" in t for t in kb2)), (True, False))

# ── PayPal: виплата лише з гаманцем клієнта ──
ppw = deal(OperationType.IN_PAYPAL, "payout",
           _payers=[{"key": "1:0", "name": "John", "amount": "1500", "msg": 1,
                     "link": "T1", "got": "1500"}])
want("PayPal без гаманця: замість «Отправлено» — «💳 Вписать кошелёк клиента»",
     ("💳 Вписать кошелёк клиента" in texts(ppw, StaffRole.OPERATOR),
      "💸 Отправлено" in texts(ppw, StaffRole.OPERATOR)), (True, False))
want("PayPal без гаманця: сапорт теж може вписати", 
     "💳 Вписать кошелёк клиента" in texts(ppw, StaffRole.SUPPORT), True)
ppw2 = deal(OperationType.IN_PAYPAL, "payout", _client_req=[{"body": "T..."}],
            _payers=[{"key": "1:0", "name": "John", "amount": "1500", "msg": 1,
                      "link": "T1", "got": "1500"}])
want("PayPal з гаманцем: «💸 Отправлено»",
     "💸 Отправлено" in texts(ppw2, StaffRole.OPERATOR), True)

print("\nПІДСУМОК:", "усе зійшлося" if ok else "Є РОЗБІЖНОСТІ")
sys.exit(0 if ok else 1)
