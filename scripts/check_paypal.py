#!/usr/bin/env python3
"""Прием PayPal: пачка платників за день.

Фрази нижче — переказ справжньої переписки своїми словами: імена,
адреси, телефони, пошти й посилання вигадані, звороти — ті, якими пишуть.

Перевіряємо три шари:
  • розбір тексту (fxcore/paypal.py) — блоки платників, підтвердження,
    «що зайшло» в усіх написаннях, «на рассмотрении» / «отбило»;
  • підрахунки й крок пачки;
  • живу обробку (services/bot/paypal_live.py) на вигаданому дні
    переписки — без бази й без Telegram, на підставних заглушках.

Запуск: python3 scripts/check_paypal.py
"""

from __future__ import annotations

import asyncio
import enum
import itertools
import sys
import types
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

class _StrEnum(str, enum.Enum):
    pass


if not hasattr(enum, "StrEnum"):          # Python 3.10 на хості
    enum.StrEnum = _StrEnum

sys.path.insert(0, str(ROOT / "packages"))
sys.path.insert(0, str(ROOT))

from fxcore import paypal  # noqa: E402

ok = True


def want(label: str, got, exp) -> None:
    global ok
    good = got == exp
    ok = ok and good
    print(("✓ " if good else "✗ ") + label)
    if not good:
        print("   отримано:", got, "\n   очікували:", exp)


D = Decimal

# ── блоки платників ───────────────────────────────────────────────────
want("ім'я, адреса рядком, пошта, телефон, сума",
     paypal.parse_payers("Anna B Sample\n12 Oak Ln  Katy TX 77001\n"
                         "anna.sample@example.com\n(555) 010-0101\n500"),
     [("Anna B Sample", D("500"))])
want("адреса через коми, сума з $",
     paypal.parse_payers("Mark Example\n5550100100\nmark@example.com\n"
                         "10 Hill Rd,Townville,GA,30001\n2291$"),
     [("Mark Example", D("2291"))])
want("ZIP+4 і крапка з комою",
     paypal.parse_payers("Lee Demo\n100 Main St, APT 3; Glendale, CA 90001-1234\n"
                         "5550100111\n2040$"),
     [("Lee Demo", D("2040"))])
want("штат повною назвою, ZIP у кінці рядка",
     paypal.parse_payers("Tina Test\n1 Elm street sw, Birmingham , Alabama, 35001\n"
                         "(555) 010-0199\ntina@example.com\n670"),
     [("Tina Test", D("670"))])
want("поля First Name / State / ZIP",
     paypal.parse_payers("First Name: Dana\nLast Name: Demo\nState: NJ\n"
                         "ZIP: 07001\ndana@example.com\n812"),
     [("Dana Demo", D("812"))])
want("ім'я з комами",
     paypal.parse_payers("Lars , Test ,\n5 Pine Dr ,Greens , IN , 47001\n"
                         "5550100122\n2520$"),
     [("Lars Test", D("2520"))])
want("номер картки й телефон не стають сумою",
     paypal.parse_payers("Leo Example\n4000000000000002\n1 Mesa Dr,Austin,TX,78701\n"
                         "leo@example.com\n2073$"),
     [("Leo Example", D("2073"))])
want("два платники в одному повідомленні через порожній рядок",
     [n for n, _ in paypal.parse_payers(
         "Amy One\n1 A St Austin TX 73301\n5550100133\n700$\n\n"
         "Ben Two\n2 B St Austin TX 73301\n5550100144\n800$")],
     ["Amy One", "Ben Two"])
want("привітання поруч не заважає",
     paypal.parse_payers("Доброе\nCara Demo\n9 Rock Rd Dallas TX 75001\n670"),
     [("Cara Demo", D("670"))])
want("підтвердження з посиланням — не новий платник",
     paypal.parse_payers("Lee Demo\n1 Main St Austin TX 73301\n"
                         "https://link.payoneer.com/Token?t=ABC123&src=pl\n- 870 $"),
     [])
want("банківські реквізити без імені — не платник",
     paypal.parse_payers("Bank address:\n1 Wall Street New York, NY 10005"), [])

# ── підтвердження й посилання ─────────────────────────────────────────
want("токен із підтвердження клієнта",
     paypal.parse_confirmation("10.10.2026\nMark Example\n$2 291,00\n"
                               "https://link.payoneer.com/Token?t=7E7A1E15F3&src=pl"),
     "7E7A1E15F3")
want("звичайний текст — не підтвердження",
     paypal.parse_confirmation("Добрый день, линки готовы?"), None)

# ── що зайшло ────────────────────────────────────────────────────────
want("сума, потім ім'я",
     paypal.parse_arrived("2217,2  Mark Example"), [(D("2217.2"), "Mark Example")])
want("ім'я, потім сума з американськими тисячами",
     paypal.parse_arrived("Tina Test +1,151.63 usd"), [(D("1151.63"), "Tina Test")])
want("лише сума — для відповіді на платника",
     paypal.parse_arrived("1656.73 +"), [(D("1656.73"), "")])
want("«+834.80 usd»", paypal.parse_arrived("+834.80 usd"), [(D("834.80"), "")])
want("розрахунок дня — не «зайшло»",
     paypal.parse_arrived("1806.77+1362.45+1656.73 =\n4825.95"), [])
want("привітання — не «зайшло»", paypal.parse_arrived("Добрый день"), [])

want("суми в усіх написаннях",
     [paypal.money(x) for x in ("2 291,00", "2217,2", "1,151.63", "2,533", "$1 408,00")],
     [D("2291.00"), D("2217.2"), D("1151.63"), D("2533"), D("1408.00")])

# ── стан ─────────────────────────────────────────────────────────────
want("«на рассмотрении» → hold", paypal.parse_state("на рассмотрении еще"), "hold")
want("«отбило» → failed", paypal.parse_state("вот эту отбило"), "failed")
want("«отменился, вернулся на баланс» → failed",
     paypal.parse_state("Добрый, отменился, вернулся на баланс"), "failed")
want("питання — не стан", paypal.parse_state("А этот опять отменился ?"), "")

# ── зіставлення імен ─────────────────────────────────────────────────
crowd = [{"name": "Mia Sample", "amount": "2150", "got": "2000"},
         {"name": "Mia Sample", "amount": "1712"},
         {"name": "Tina Test Test", "amount": "670"}]
want("обрізане ім'я знаходиться",
     paypal.by_name(crowd, "ia Sample") is crowd[1], True)
want("із тезок — той, у кого ще не зайшло",
     paypal.by_name(crowd, "Mia Sample") is crowd[1], True)
want("подвоєне прізвище не заважає",
     paypal.by_name(crowd, "Tina Test") is crowd[2], True)
want("чуже ім'я не підтягується", paypal.by_name(crowd, "John Other"), None)

# ── крок пачки ───────────────────────────────────────────────────────
P = lambda **kw: {"name": "x", "amount": "100", **kw}  # noqa: E731
want("без посилання — крок посилань",
     paypal.target_step([P(link="a"), P()]), "links")
want("усім видали, ніхто не платив — чекаємо",
     paypal.target_step([P(link="a"), P(link="b")]), "await")
want("щось зайшло, у дорозі нічого — можна платити",
     paypal.target_step([P(link="a", got="98"), P(link="b")]), "payout")
want("гроші в дорозі тримають виплату",
     paypal.target_step([P(link="a", got="98"), P(link="b", paid_msg=5)]), "await")
want("«на рассмотрении» виплату не тримає",
     paypal.target_step([P(link="a", got="98"),
                         P(link="b", paid_msg=5, state="hold")]), "payout")
want("відбитий без посилання не вимагає посилання",
     paypal.target_step([P(link="a", got="98"), P(state="failed")]), "payout")

pay = [P(link="a", got="1092.1"), P(link="b", got="988.41"),
       P(link="c", amount="500", state="failed")]
want("заявлено — без відбитих", paypal.claimed(pay), D("200"))
want("до виплати — мінус 2%, центи вниз",
     paypal.payout([P(got="10584.2")], None), D("10372.51"))
want("тариф із картки", paypal.payout([P(got="1000")], D("1.5")), D("985.00"))
card = "\n".join(paypal.card_lines(pay, None))
want("картка: рядок на платника й підсумок",
     ("💰 зашло 1 092,10" in card, "<s>" in card, "К выплате (−2%):</b>" in card),
     (True, True, True))

# ── кроки операції ────────────────────────────────────────────────────
from fxcore import flow  # noqa: E402
from fxcore.enums import OperationType  # noqa: E402


class _Deal:
    def __init__(self, req):
        self.operation_type = OperationType.IN_PAYPAL
        self.requisites = req


want("пачка має кроки PayPal",
     [s.code for s in flow.steps(_Deal({"_payers": []}))],
     ["check", "links", "await", "payout", "proof"])
want("PayPal без пачки кроків не має (не зависне на автоматі)",
     flow.steps(_Deal({})), ())
want("перші два кроки рухає бот",
     [s.auto for s in flow.FLOWS[OperationType.IN_PAYPAL]],
     [False, True, True, False, False])
for s in flow.FLOWS[OperationType.IN_PAYPAL]:
    want(f"«{s.code}» закривається рівно одним способом",
         [bool(s.button), bool(s.writes), s.auto].count(True), 1)

# ── жива обробка на вигаданому дні ───────────────────────────────────
#
# Заглушки замість бази й Telegram. Перевіряємо саму логіку: що з
# повідомлень чату виходить правильна таблиця й правильний крок.


def _mod(name, **kw):
    m = types.ModuleType(name)
    m.__dict__.update(kw)
    sys.modules.setdefault(name, m)
    return sys.modules[name]


def _stubs():
    if "sqlalchemy" not in sys.modules:
        _mod("sqlalchemy", select=lambda *a, **k: None)
        _mod("sqlalchemy.ext")
        _mod("sqlalchemy.ext.asyncio", AsyncSession=object)
    if "aiogram" not in sys.modules:
        _mod("aiogram", Bot=object)
    _mod("fxcore.logging", get_logger=lambda *a, **k: types.SimpleNamespace(
        info=lambda *a, **k: None, error=lambda *a, **k: None,
        warning=lambda *a, **k: None))
    _mod("fxcore.models")
    _mod("fxcore.models.chat", TgChat=object)
    _mod("fxcore.models.deal", Deal=object)


def _load_live():
    import importlib.util
    _stubs()
    from fxcore.enums import DealStatus
    ids = itertools.count(1)

    class FakeDeal:
        def __init__(self, **kw):
            CREATED.append(dict(kw))
            self.__dict__.update(kw)
            self.id = next(ids)
            self.public_no = f"T{self.id}"
            self.status = DealStatus.NEW

    async def create(session, **kw):
        return FakeDeal(**kw)

    async def noop(*a, **k):
        return None

    repo = types.ModuleType("fxcore.repositories.deal")
    repo.create, repo.add_revision, repo.hand_to_operator = create, noop, noop
    saved = (sys.modules.get("fxcore.repositories"),
             sys.modules.get("fxcore.repositories.deal"))
    sys.modules["fxcore.repositories"] = types.ModuleType("fxcore.repositories")
    sys.modules["fxcore.repositories"].deal = repo
    sys.modules["fxcore.repositories.deal"] = repo
    try:
        spec = importlib.util.spec_from_file_location(
            "paypal_live_check", ROOT / "services/bot/paypal_live.py")
        live = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(live)
    finally:
        for name, mod in zip(("fxcore.repositories", "fxcore.repositories.deal"),
                             saved):
            if mod is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = mod
    return live


live = _load_live()
DEALS: list = []
TODAY = ["2026-10-10"]


async def _recent(session, chat_id):
    return list(DEALS)


async def _replied(session, chat_id, tg_id):
    return TEXTS.get(tg_id, "")


# ── правила таблиці deals — з самої моделі, а не з пам'яті ────────────
#
# Перший запуск на сервері впав на ck_to_amount: «до виплати» дорівнювало
# нулю, а база приймає лише NULL або більше нуля. Підставна копія
# збереження в цій перевірці стан не писала — тому й не впала.
#
# Тепер перевірка проганяє СПРАВЖНЮ функцію, яка переносить стан на
# заявку (paypal_live.apply), і звіряє результат із обмеженнями, які
# прочитані з моделі. Додасться нове обмеження в модель — перевірка
# почне його враховувати сама.
import json  # noqa: E402
import re  # noqa: E402

MODEL = (ROOT / "packages/fxcore/models/deal.py").read_text(encoding="utf-8")
COLUMNS = set(re.findall(r"^    (\w+): Mapped\[", MODEL, re.M)) | {"id"}
POSITIVE = re.findall(r'CheckConstraint\("(\w+) IS NULL OR \1 > 0"', MODEL)
LENGTHS = {n: int(k) for n, k in re.findall(
    r"^    (\w+): Mapped\[[^\]]+\] = mapped_column\(\s*String\((\d+)\)",
    MODEL, re.M)}
CREATED: list[dict] = []
BROKEN: list[str] = []


def _db_rules(d) -> None:
    for col in POSITIVE:
        v = getattr(d, col, None)
        if v is not None and not v > 0:
            BROKEN.append(f"{d.public_no}: {col}={v} (ck_{col})")
    for col, size in LENGTHS.items():
        v = getattr(d, col, None)
        if isinstance(v, str) and len(v) > size:
            BROKEN.append(f"{d.public_no}: {col} длиннее {size}")
    if not Decimal(0) <= Decimal(getattr(d, "confidence_score", 1)) <= 1:
        BROKEN.append(f"{d.public_no}: confidence_score")
    try:
        json.dumps(d.requisites)
    except TypeError as exc:
        BROKEN.append(f"{d.public_no}: requisites не JSON ({exc})")


async def _save(bot, session, chat, work):
    for d in work.deals:
        if d not in DEALS:
            DEALS.append(d)
        if d.id in work.changed:
            live.apply(d, work.payers[d.id])
            _db_rules(d)


live._recent, live._replied_text, live._save = _recent, _replied, _save
live._today = lambda: TODAY[0]
TEXTS: dict[int, str] = {}
chat = types.SimpleNamespace(id=1, tg_chat_id=-100, title="Test")

L1 = "https://link.payoneer.com/Token?t=AAA111&src=pl"
L2 = "https://link.payoneer.com/Token?t=BBB222&src=pl"
L3 = "https://link.payoneer.com/Token?t=CCC333&src=pl"
DAY = [
    # (tg id, staff?, reply to, text)
    (1, False, None, "Доброе утро"),
    (2, False, None, "Mark Example\n10 Hill Rd,Townville,GA,30001\n5550100100\n2291$"),
    (3, False, None, "Amy One\n1 A St Austin TX 73301\namy@example.com\n700$"),
    (4, False, None, "Ben Two\n2 B St Austin TX 73301\n5550100144\n800$"),
    (5, True, 2, L1),
    (6, True, 3, L2),
    (7, True, 4, L3),
    (8, False, None, f"10.10.2026\nMark Example\n$2 291,00\n{L1}"),
    (9, False, None, f"10.10.2026\nAmy One\n$700,00\n{L2}"),
    (10, True, 8, "2217,2  Mark Example"),
    (11, True, 9, "на рассмотрении"),
]
mine: dict[int, bool] = {}


async def _run(rows):
    for tg, staff, reply, text in rows:
        TEXTS[tg] = text
        row = types.SimpleNamespace(id=tg, tg_message_id=tg, reply_to_tg_id=reply,
                                    text=text)
        mine[tg] = await live.on_message(None, None, chat, row, staff=staff)


def approve(d):
    """Що робить кнопка «✅ Всё верно, передать оператору» без бази й Telegram:
    hand_over ставить крок посилань і переносить стан (apply)."""
    d.operator_task_text = live.TASK_TEXT
    flow.jump(d, "links")
    live.apply(d, d.requisites["_payers"])


asyncio.run(_run(DAY[:4]))
want("одна пачка на день", len(DEALS), 1)
batch = DEALS[0]
want("нова пачка спершу на перевірці в сапорта", batch.requisites["_step"], "check")
want("поки сапорт перевіряє, бот крок не рухає",
     (live.apply(batch, batch.requisites["_payers"]), batch.requisites["_step"]),
     (("check", "check"), "check"))
approve(batch)
want("після «Всё верно» — потрібні посилання", batch.requisites["_step"], "links")
asyncio.run(_run(DAY[4:]))
payers = batch.requisites["_payers"]
want("троє платників", [p["name"] for p in payers],
     ["Mark Example", "Amy One", "Ben Two"])
want("посилання лягли за відповідями", [p.get("link") for p in payers],
     ["AAA111", "BBB222", "CCC333"])
want("оплату відмічено за посиланням", [bool(p.get("paid_msg")) for p in payers],
     [True, True, False])
want("зайшло в того, кому відповіли", payers[0].get("got"), "2217.2")
want("«на рассмотрении» відповіддю на підтвердження", payers[1].get("state"), "hold")
want("усе це — повідомлення пачки, не окремі заявки",
     [mine[t] for t in (2, 3, 4, 5, 8, 10, 11)], [True] * 7)
want("привітання — не пачки", mine[1], False)
want("Ben не платив, Amy на розгляді, гроші не в дорозі — можна платити",
     batch.requisites["_step"], "payout")

# Повторна обробка того самого повідомлення нічого не дублює.
asyncio.run(_run([DAY[1], DAY[4], DAY[9]]))
want("повтор не дублює платників", len(DEALS[0].requisites["_payers"]), 3)

# Пачку виплатили; наступного дня Amy таки зайшла — гроші йдуть у нову
# пачку того дня, коли прийшли.
batch.requisites["_step"] = "_done"
TODAY[0] = "2026-10-11"
asyncio.run(_run([(12, True, 9, "690,5  Amy One")]))
want("зайшло пізніше — у пачку дня зарахування", len(DEALS), 2)
moved = DEALS[1].requisites["_payers"]
want("переїхав саме той платник", [(p["name"], p.get("got"), p.get("moved_from"))
                                   for p in moved],
     [("Amy One", "690.5", "T1")])
want("зі старої пачки він пішов", len(DEALS[0].requisites["_payers"]), 2)

# Новий платник у пачці, що вже чекає оплату, повертає крок посилань.
approve(DEALS[1])
want("пачка, де вже зайшло, після перевірки — до виплати",
     DEALS[1].requisites["_step"], "payout")
asyncio.run(_run([(13, False, None,
                   "Cid Three\n3 C St Austin TX 73301\n5550100155\n900$")]))
want("новий платник того ж дня — у ту саму пачку", len(DEALS), 2)
want("і пачка знову просить посилання", DEALS[1].requisites["_step"], "links")

# ── підключення ──────────────────────────────────────────────────────
groups = (ROOT / "services/bot/handlers/groups.py").read_text(encoding="utf-8")
proc = (ROOT / "services/bot/processor.py").read_text(encoding="utf-8")
repo_src = (ROOT / "packages/fxcore/repositories/deal.py").read_text(encoding="utf-8")
want("кожне повідомлення чату клієнта проходить через пачки",
     "await _paypal(message, session, db_chat, saved)" in groups, True)
want("підписи до скрінів оплати теж читаються",
     "@router.message(F.caption)" in groups, True)
want("повідомлення пачки не йдуть у звичайне розпізнавання",
     'SET_ASIDE = {"PAYPAL", "MEDIA", "PROOF"}' in proc
     and "& SET_ASIDE)]" in proc, True)
want("відкрита пачка не пом'якшує поріг розпізнавання",
     '~Deal.thread_key.startswith("paypal:")' in repo_src, True)

# ── збій пачки не має ні ховатись, ні плодити заявку з індексу ───────
#
# Перший запуск на сервері впав, і впав двічі: спершу сама пачка, а
# потім рядок логу про це — він звернувся до чату після відкату сесії й
# отримав MissingGreenlet. Адміністратор побачив лише другу помилку, а
# блок платника тим часом пішов у звичайне розпізнавання, і індекс
# «IL 62704» став заявкою на 62 704 $.
want("справжня помилка йде адміністраторам",
     "errors.report(message.bot, exc" in groups, True)
want("блок платника не стає заявкою навіть при збої",
     "paypal.parse_payers(row.text)" in groups and "set_gate(" in groups, True)
want("індекс адреси не стає сумою",
     paypal.strip_addresses("John Sample\n12 Oak St Springfield IL 62704\n1500$")
     .count("62704"), 0)

# ── правила бази на всіх кроках ──────────────────────────────────────
want("до правил моделі дістались обмеження сум",
     set(POSITIVE) >= {"from_amount", "to_amount"}, True)
want("заявки заводяться лише з колонками, які є в таблиці",
     sorted({k for kw in CREATED for k in kw} - COLUMNS), [])

# Пачка, де ще нічого не зайшло, і пачка, де все відбило: саме тут
# «до виплати» й «заявлено» дорівнюють нулю.
TODAY[0] = "2026-10-12"
asyncio.run(_run([
    (20, False, None, "Zed Four\n4 D St Austin TX 73301\n5550100166\n500$"),
]))
fresh = DEALS[-1]
want("щойно заведена пачка: «до виплати» порожньо, не нуль",
     (fresh.to_amount, fresh.from_amount), (None, D("500")))
TEXTS[21] = "https://link.payoneer.com/Token?t=DDD444&src=pl"
asyncio.run(_run([(21, True, 20, TEXTS[21]), (22, True, 21, "отбило")]))
want("усіх відбило: «заявлено» теж порожньо, не нуль",
     (fresh.from_amount, fresh.to_amount), (None, None))
want("жодна заявка не порушила правил таблиці deals", BROKEN, [])

# Той самий текст, яким перевіряли на сервері.
TODAY[0] = "2026-10-13"
asyncio.run(_run([(30, False, None, "John Sample\n12 Oak Street Springfield "
                                    "IL 62704\n5550100100\n1500$")]))
want("тестове повідомлення з сервера проходить",
     (DEALS[-1].from_amount, DEALS[-1].to_amount,
      [p["name"] for p in DEALS[-1].requisites["_payers"]]),
     (D("1500"), None, ["John Sample"]))
want("і після нього правила не порушено", BROKEN, [])

# ── пачка не ділить сесію з обробником повідомлення ──────────────────
para = groups[groups.index("async def _paypal("):
              groups.index("@router.message(F.photo | F.document)")]
want("пачка працює у власній сесії бази",
     "async with SessionFactory() as own:" in para
     and "paypal_live.on_message(message.bot, own," in para, True)
want("сесію обробника пачка не відкочує", "session.rollback()" in para, False)
want("у пачку передаються прості значення, не об'єкти сесії",
     "types.SimpleNamespace(id=db_chat.id" in para, True)

# ── правка платників сапортом ────────────────────────────────────────
rows, bad = paypal.parse_fix("1. Mark Example · 2 291 $ · 🔗 ссылка выдана\n"
                             "Ben Two — 850\nNew Person 300$\nкакая-то фигня")
want("список сапорта: копія рядків картки, «—», «$»",
     rows, [("Mark Example", D("2291")), ("Ben Two", D("850")),
            ("New Person", D("300"))])
want("незрозумілий рядок — названо, не проковтнуто", bad, ["какая-то фигня"])
old = [{"key": "a", "name": "Mark Example", "amount": "2291", "link": "L1",
        "got": "2217.2"},
       {"key": "b", "name": "Amy One", "amount": "700", "link": "L2"},
       {"key": "c", "name": "Ben Two", "amount": "800", "link": "L3"}]
new = paypal.apply_fix(old, rows[:2] + [("Cid Three", D("900"))], "t")
want("правка зберігає посилання й «зайшло» за ім'ям, а не за рядком",
     [(p["name"], p["amount"], p.get("link"), p.get("got")) for p in new],
     [("Mark Example", "2291", "L1", "2217.2"), ("Ben Two", "850", "L3", None),
      ("Cid Three", "900", None, None)])
want("кого немає в новому списку — вибув",
     "Amy One" in [p["name"] for p in new], False)

fx = types.SimpleNamespace(id=99, public_no="F1", tariff=None,
                           operation_type=OperationType.IN_PAYPAL,
                           confidence_score=1, revision=1, operator_task_text="x",
                           requisites={"_step": "links", "_payers": [dict(p) for p in old]})
want("правка з помилкою не чіпає заявку",
     (bool(live.fix(fx, "щось незрозуміле")), len(fx.requisites["_payers"])),
     (True, 3))
want("правка без помилки", live.fix(fx, "Mark Example — 2291\nBen Two — 850"), None)
want("і заявка після неї в межах правил бази",
     (fx.from_amount, [p["name"] for p in fx.requisites["_payers"]]),
     (D("3141"), ["Mark Example", "Ben Two"]))

# ── посилання в картку замість чату клієнта ──────────────────────────
lk = types.SimpleNamespace(id=98, public_no="F2", tariff=None,
                           operation_type=OperationType.IN_PAYPAL,
                           confidence_score=1, revision=1, operator_task_text="x",
                           requisites={"_step": "links", "_payers": [
                               {"key": "x", "name": "A B", "amount": "100"},
                               {"key": "y", "name": "C D", "amount": "200"}]})
want("два посилання в картку — двом платникам по черзі",
     (live.links_from_card(lk, "https://link.payoneer.com/Token?t=Q1&src=pl\n"
                               "https://link.payoneer.com/Token?t=Q2&src=pl", None),
      [p.get("link") for p in lk.requisites["_payers"]], lk.requisites["_step"]),
     (2, ["Q1", "Q2"], "await"))
want("просто адреса сайту — не посилання платнику",
     live.links_from_card(lk, "payoneer.com", None), 0)

# Сапорт віддав пачку звичайною «Задача оператору», не кнопкою кроку.
tk = types.SimpleNamespace(id=97, public_no="F3", tariff=None,
                           operation_type=OperationType.IN_PAYPAL,
                           confidence_score=1, revision=1, operator_task_text="ссылки",
                           requisites={"_step": "check", "_payers": [
                               {"key": "z", "name": "E F", "amount": "100"}]})
live.apply(tk, tk.requisites["_payers"])
want("задача оператору звичайною кнопкою теж знімає з перевірки",
     tk.requisites["_step"], "links")

# ── підключення кнопок ───────────────────────────────────────────────
cards_src = (ROOT / "services/bot/cards.py").read_text(encoding="utf-8")
op_src = (ROOT / "services/bot/handlers/opflow.py").read_text(encoding="utf-8")
priv = (ROOT / "services/bot/handlers/private.py").read_text(encoding="utf-8")
want("кнопка кроку перевірки передає пачку оператору",
     'step.asks == "pp_handover"' in op_src
     and "paypal_live.hand_over(" in op_src, True)
want("у сапорта є «Исправить плательщиков»",
     'callback_data=f"d:a:ppfix:{d}"' in cards_src
     and 'action == "ppfix"' in priv and 'state.kind == "pp_fix"' in priv, True)
want("посилання в картку з групи й з привату йдуть платникам",
     "paypal_live.links_from_card(deal, body" in op_src
     and "paypal_live.links_from_card(deal, body" in priv, True)
want("нова пачка йде сапорту, а не одразу оператору",
     "StaffRole.SUPPORT," in (ROOT / "services/bot/paypal_live.py").read_text(
         encoding="utf-8")
     and "_step\": \"check\"" in (ROOT / "services/bot/paypal_live.py").read_text(
         encoding="utf-8"), True)

print("\nПІДСУМОК:", "усе зійшлося" if ok else "Є РОЗБІЖНОСТІ")
sys.exit(0 if ok else 1)
