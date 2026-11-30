"""Прийом PayPal: пачка платників і стан кожного з них.

Чим ця операція відрізняється від решти. Заявка тут — не одна сума, а
список людей: клієнт за день надсилає п'ять-десять блоків «ім'я, адреса,
телефон, пошта, сума», на кожного оператор робить окреме посилання
Payoneer, кожен платить окремо, і в кожного свій фінал — зайшло,
«на рассмотрении» або «отбило». Виплата USDT при цьому одна на день.

Тому картка — це таблиця платників, а позначки в ній бот ставить сам із
того, що люди й так пишуть у чаті клієнта:

    оператор відповів на блок посиланням        → 🔗
    клієнт надіслав підтвердження з посиланням   → ✅ оплатил
    бухгалтер відповів «2217,2 John Smith»    → 💰 зашло
    відповідь «на рассмотрении» / «отбило»       → ⏳ / ❌

Тут лише чисті функції: розбір тексту й підрахунки. Жодної бази й
жодного Telegram — щоб усе це можна було перевірити на справжніх фразах
із переписки без сервера.

Платник — звичайний словник, бо живе в deal.requisites (JSON):

    key       «<tg id повідомлення>:<номер блоку>» — щоб не завести двічі
    name      ім'я, як його написав клієнт
    amount    заявлена сума, рядком
    msg       tg id повідомлення з даними
    link      токен посилання Payoneer (t=…)
    link_msg  tg id повідомлення, яким посилання видали
    paid_msg  tg id підтвердження оплати від клієнта
    got       фактично зайшло, рядком
    got_msg   tg id повідомлення, яким це записали
    state     "" | "hold" | "failed"
"""

from __future__ import annotations

import difflib
import html
import re
from decimal import ROUND_DOWN, Decimal, InvalidOperation

# Тариф, коли на картці його немає. Узято з переписки: «10584.2-2%».
DEFAULT_TARIFF = Decimal("2")
# Ключ у requisites: тариф поставила людина (у чаті, на картці) або він
# узятий із попередньої пачки цього клієнта. Без нього стоять 2% «про
# всяк випадок», і картка прямо каже, що тариф не вказано.
TARIFF_SET = "_tariff_set"

# ── розбір тексту ─────────────────────────────────────────────────────

# Адресу в США пишуть по-різному, і всі варіанти є в переписці:
#   «Katy TX 77494», «Stockbridge,GA,30281», «| PA | 19330»,
#   «State: NJ / ZIP: 07103», «Birmingham , Alabama, 35211».
# Код штату — тільки великими: інакше «to 50000» стало б адресою.
_STATE_ZIP = re.compile(r"(?<![\w])[A-Z]{2}[ \t|,;]{1,4}\d{5}(?:-\d{4})?(?![\w])")
_ZIP_FIELD = re.compile(r"(?i)(?<![\w])zip\s*:?\s*\d{5}(?![\w])")
# Індекс у кінці рядка: «Birmingham , Alabama, 35211». Перед ним —
# назва з великої латинської літери, а в рядку немає кирилиці. Доти
# вистачало будь-якої латинської літери в рядку, і «нужно пополнить
# payoneer на 10000» ставало адресою: сума 10 000 зникала як «індекс».
_ZIP_AT_END = re.compile(
    r"(?m)^[^\nА-яЁёЇїІіЄєҐґ]*?\b(?!(?:Payoneer|Paypal|PayPal|Pioneer|Usdt|USDT|"
    r"Usd|Eur|Tether)\b)[A-Z][a-z]+\s*,?\s*(\d{5}(?:-\d{4})?)\s*$")

_LINK = re.compile(r"link\.payoneer\.com/Token\?t=([A-Za-z0-9]+)")

# Рядок-сума: «2291$», «$2 291,00», «- 870 $», «500», «1135.69».
_AMOUNT_LINE = re.compile(
    r"^\s*[-–—]?\s*(\$)?\s*(\d{1,3}(?:[   ]\d{3})+|\d+)"
    r"(?:[.,](\d{1,2}))?\s*(\$)?\s*$")

# Ім'я — латиницею, без цифр. «Доброе утро» сюди не потрапить.
_NAME_LINE = re.compile(r"^[A-Za-z][A-Za-z .,'\-]{1,60}$")

# Скільки зайшло — так це пишуть наші в чаті клієнта:
#   «2217,2  John Smith»            сума, потім ім'я (бухгалтер)
#   «Tina Test +1,151.63 usd»      ім'я, потім сума
#   «1656.73 +», «+834.80 usd»         лише сума — відповіддю на платника
_NUM = r"[+]?\s*(\d{1,3}(?:[ \u00a0\u202f,]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?)"
_USD = r"(?:\s*(?:usd|\$))?"
_WHO = r"([A-Za-z][A-Za-z .'\-]{1,60}?)"
_ARRIVED_AMOUNT_FIRST = re.compile(r"^\s*" + _NUM + _USD + r"\s+" + _WHO + r"\s*$", re.I)
_ARRIVED_NAME_FIRST = re.compile(r"^\s*" + _WHO + r"\s+" + _NUM + _USD + r"\s*$", re.I)
_ARRIVED_BARE = re.compile(r"^\s*" + _NUM + _USD + r"\s*\+?\s*$", re.I)

_HOLD = re.compile(r"(?i)рассмотрен|розгляд|review|pending|холд")
_FAILED = re.compile(r"(?i)отбил|отбило|отменил|скасува|вернул|повернул|"
                     r"не прош|reject|declin|refund")


def money(raw: str | None) -> Decimal | None:
    """Сума з тексту в будь-якому з написань, що трапляються в чатах.

    «2 291,00» і «2217,2» — кома десяткова. «1,151.63 usd» — американське
    написання, кома відділяє тисячі. «2,533» без крапки — теж тисячі:
    центів із трьох цифр не буває.
    """
    if raw is None:
        return None
    s = re.sub(r"[ \u00a0\u202f$+]|usd", "", str(raw), flags=re.I)
    if "," in s and "." in s:
        s = s.replace(",", "")
    elif "," in s:
        head, _, tail = s.rpartition(",")
        s = head.replace(",", "") + ("" if len(tail) == 3 else ".") + tail
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def has_address(text: str) -> bool:
    return bool(_STATE_ZIP.search(text) or _ZIP_FIELD.search(text)
                or _ZIP_AT_END.search(text))


def strip_addresses(text: str) -> str:
    """Прибрати поштові індекси США — для пошуку сум у тексті.

    «Springfield IL 62704» — це адреса, а не 62 704 долари. Звичайне
    розпізнавання бачило тут найбільше число в повідомленні й ставило
    його сумою заявки.
    """
    text = _STATE_ZIP.sub(" ", text)
    text = _ZIP_FIELD.sub(" ", text)
    return _ZIP_AT_END.sub(lambda m: m.group(0)[:m.start(1) - m.start(0)].rstrip()
                           , text)


def link_tokens(text: str | None) -> list[str]:
    return _LINK.findall(text or "")


def _amount(lines: list[str]) -> Decimal | None:
    """Сума блоку. Рядок із $ має перевагу; без $ — лише короткі числа.

    Телефон (десять цифр) і номер картки (шістнадцять) теж стоять окремим
    рядком із самих цифр. Відрізняє їх довжина: заявлена сума в цих
    чатах — чотири цифри, рідко п'ять.
    """
    plain = None
    for line in lines:
        m = _AMOUNT_LINE.match(line)
        if not m:
            continue
        whole = re.sub(r"\D", "", m.group(2))
        value = money(m.group(2) + ("." + m.group(3) if m.group(3) else ""))
        if m.group(1) or m.group(4):
            return value
        if len(whole) <= 6:
            plain = value
    return plain


def _name(lines: list[str]) -> str:
    first = last = ""
    for line in lines:
        low = line.lower()
        if low.startswith("first name"):
            first = line.split(":", 1)[-1].strip()
        elif low.startswith("last name"):
            last = line.split(":", 1)[-1].strip()
    if first or last:
        return f"{first} {last}".strip()
    for line in lines:
        s = line.strip()
        if _NAME_LINE.match(s) and not has_address(s):
            # «Lawrence , Kiernan ,» — так теж пишуть.
            return re.sub(r"\s+", " ", s.replace(",", " ")).strip()
    return ""


def parse_payers(text: str | None) -> list[tuple[str, Decimal]]:
    """Платники з повідомлення клієнта: [(ім'я, сума)].

    Блок — це платник, якщо в ньому є американська адреса, ім'я й сума.
    Повідомлення з посиланням Payoneer сюди не підходить: це вже
    підтвердження оплати, навіть якщо клієнт повторив у ньому адресу.
    """
    if not text or link_tokens(text):
        return []
    chunks = [c for c in re.split(r"\n\s*\n", text) if c.strip()]
    if len(chunks) > 1 and not all(has_address(c) for c in chunks):
        chunks = [text]
    out = []
    for chunk in chunks:
        if not has_address(chunk):
            continue
        lines = [ln.strip() for ln in chunk.splitlines() if ln.strip()]
        name, amount = _name(lines), _amount(lines)
        if name and amount and amount > 0:
            out.append((name, amount))
    return out


def parse_confirmation(text: str | None) -> str | None:
    """Токен посилання з підтвердження оплати клієнта, або None."""
    tokens = link_tokens(text)
    return tokens[0] if tokens else None


def parse_arrived(text: str | None) -> list[tuple[Decimal, str]]:
    """Що зайшло: [(сума, ім'я)]. Ім'я порожнє — лише сума, без імені.

    Порожнє ім'я бот приймає тільки у відповідь на повідомлення платника:
    «1656.73 +» саме по собі нічого не каже, а відповіддю на підтвердження
    клієнта — однозначне.

    Розрахунки на кшталт «1806.77+1362.45 =» сюди не підходять: у них
    кілька чисел, а рядок «зайшло» — це одна сума.
    """
    out = []
    if "=" in (text or ""):
        # Розрахунок цілком, разом із результатом на наступному рядку.
        return out
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        m = _ARRIVED_AMOUNT_FIRST.match(line)
        if m:
            value, name = money(m.group(1)), m.group(2)
        elif (m := _ARRIVED_NAME_FIRST.match(line)):
            value, name = money(m.group(2)), m.group(1)
        elif (m := _ARRIVED_BARE.match(line)):
            value, name = money(m.group(1)), ""
        else:
            continue
        if name.strip().lower() in ("usd", "usdt"):
            name = ""
        if value and value > 0:
            out.append((value, re.sub(r"\s+", " ", name).strip()))
    return out


def parse_state(text: str | None) -> str:
    """«на рассмотрении» → hold, «отбило» → failed. Питання — не стан.

    «А этот опять отменился?» — клієнт питає, а не повідомляє, і
    ставити хрестик з його питання означало б вирішити за бухгалтера.
    """
    t = (text or "").strip()
    if not t or t.endswith("?"):
        return ""
    if _FAILED.search(t):
        return "failed"
    if _HOLD.search(t):
        return "hold"
    return ""


# ── зіставлення ───────────────────────────────────────────────────────

def _norm(name: str) -> str:
    return " ".join(re.findall(r"[a-z]+", (name or "").lower()))


def same_person(a: str, b: str) -> float:
    """Наскільки два написання — та сама людина. 1.0 — однаково.

    Клієнт пише ім'я щоразу трохи по-різному: «Mia Sample» і
    «ia Sample» в тому самому чаті, «Tina Test Test» з подвоєним
    прізвищем. Точний збіг тут пропускав би половину.
    """
    x, y = _norm(a), _norm(b)
    if not x or not y:
        return 0.0
    if x == y:
        return 1.0
    tx, ty = set(x.split()), set(y.split())
    if tx <= ty or ty <= tx:
        return 0.95
    return difflib.SequenceMatcher(None, x, y).ratio()


NAME_MATCH = 0.82


def by_name(payers: list[dict], name: str, *, prefer_open: bool = True
            ) -> dict | None:
    """Платник за ім'ям. Із кількох — той, у кого ще нічого не зайшло.

    Той самий платник трапляється в різні дні (John Smith платив і
    27.08, і 01.09), тому «ще не зайшло» важливіше за точність імені.
    Серед однаково схожих — найсвіжіший: суму пишуть про сьогоднішніх.
    Зовсім не схоже ім'я (нижче NAME_MATCH) — None: краще не поставити
    позначку, ніж поставити її не тому.
    """
    scored = [(same_person(p["name"], name), p) for p in payers]
    scored = [(s, p) for s, p in scored if s >= NAME_MATCH]
    if not scored:
        return None
    if prefer_open:
        open_ = [(s, p) for s, p in scored if not p.get("got")
                 and p.get("state") != "failed"]
        if open_:
            scored = open_
    best = max(s for s, _ in scored)
    top = [p for s, p in scored if s == best]
    return top[-1]


def by_message(payers: list[dict], tg_id: int | None) -> dict | None:
    """Платник, до якого належить повідомлення: дані, посилання чи оплата."""
    if tg_id is None:
        return None
    for p in reversed(payers):
        if tg_id in (p.get("msg"), p.get("link_msg"), p.get("paid_msg"),
                     p.get("got_msg")):
            return p
    return None


def by_link(payers: list[dict], token: str | None) -> dict | None:
    if not token:
        return None
    return next((p for p in reversed(payers) if p.get("link") == token), None)


# ── підрахунки ────────────────────────────────────────────────────────

def active(payers: list[dict]) -> list[dict]:
    """Без тих, що відбило: їхні гроші не прийдуть."""
    return [p for p in payers if p.get("state") != "failed"]


def claimed(payers: list[dict]) -> Decimal:
    return sum((money(p["amount"]) or Decimal(0) for p in active(payers)),
               Decimal(0))


def arrived(payers: list[dict]) -> Decimal:
    return sum((money(p.get("got")) or Decimal(0) for p in payers), Decimal(0))


def payout(payers: list[dict], tariff: Decimal | None) -> Decimal:
    """Скільки USDT виплатити: зайшло мінус тариф, до центів униз.

    Униз, а не за правилами округлення: «10584.2−2% = 10372.516» — і
    переплатити цент клієнту гірше, ніж недоплатити його.
    """
    t = DEFAULT_TARIFF if tariff is None else Decimal(tariff)
    total = arrived(payers) * (Decimal(100) - t) / Decimal(100)
    return total.quantize(Decimal("0.01"), rounding=ROUND_DOWN)


# Кроки пачки.
#
# check — сапорт звіряє, чи бот правильно розібрав платників. Доти
#         пачка в операторів не з'являється: спершу людина дивиться, що
#         саме прочитав бот, і лише тоді оператор робить посилання.
# links, await, payout — бот рухає між ними сам, за станом платників.
AUTO_STEPS = ("links", "await")
MOVABLE = ("links", "await", "payout")
BEFORE_PAYOUT = ("check", "links", "await", "payout")


def in_flight(p: dict) -> bool:
    """Клієнт сказав, що оплатив, а грошей ще немає й «рассмотрения» теж."""
    return bool(p.get("paid_msg")) and not p.get("got") \
        and p.get("state") not in ("hold", "failed")


def target_step(payers: list[dict]) -> str:
    """Де має стояти пачка, судячи з платників.

    Посилання — поки хоч комусь його не видали.

    Платити можна, щойно щось зайшло й більше немає грошей «у дорозі»
    (клієнт підтвердив оплату, а зарахування ще не було). Чекати тих,
    хто посилання отримав, але так і не заплатив, не можна: у переписці
    таких щодня один-два («линк не действителен, переделайте»), і пачка
    з ними не закрилась би ніколи. «На рассмотрении» теж не тримає — це
    буває тиждень. Якщо такий платник потім таки зайде, він піде в пачку
    того дня, коли гроші реально прийшли.
    """
    live = active(payers)
    if any(not p.get("link") for p in live):
        return "links"
    if any(p.get("got") for p in payers) and not any(in_flight(p) for p in live):
        return "payout"
    return "await"


# ── правка списку сапортом ────────────────────────────────────────────

_FIX_LINE = re.compile(
    r"^\s*(?:\d+\s*[.)]\s*)?([A-Za-z][A-Za-z .,'\-]*?)\s*[·:—–\-]?\s*\$?\s*"
    r"(\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?)"
    r"\s*\$?\s*(?:·.*)?$")


def parse_fix(text: str | None) -> tuple[list[tuple[str, Decimal]], list[str]]:
    """Список від сапорта: «Ім'я — сума» по рядку. Повертає (рядки, помилки).

    Номер на початку («1.») і хвіст після «·» допускаються: так сапорт може
    просто скопіювати рядки з картки й поправити в них що треба.
    """
    rows, bad = [], []
    for line in (text or "").splitlines():
        if not line.strip():
            continue
        m = _FIX_LINE.match(line)
        value = money(m.group(2)) if m else None
        name = re.sub(r"\s+", " ", m.group(1).replace(",", " ")).strip() if m else ""
        if not m or not name or not value or value <= 0:
            bad.append(line.strip()[:60])
            continue
        rows.append((name, value))
    return rows, bad


def apply_fix(payers: list[dict], rows: list[tuple[str, Decimal]],
              stamp: str) -> list[dict]:
    """Новий список платників зі списку сапорта.

    Кожен рядок шукає «свого» платника за ім'ям — і забирає його разом із
    посиланням, оплатою й сумою, що зайшла. Хто зі старих не знайшовся —
    вибуває. Новий рядок — новий платник.

    За ім'ям, а не за номером рядка: прибравши другого з п'яти, сапорт
    зсунув би решту, і посилання третього дісталось би четвертому.
    """
    left = list(payers)
    out = []
    for i, (name, amount) in enumerate(rows):
        match = None
        scored = [(same_person(p["name"], name), p) for p in left]
        scored = [x for x in scored if x[0] >= NAME_MATCH]
        if scored:
            match = max(scored, key=lambda x: x[0])[1]
            left.remove(match)
        if match is not None:
            out.append({**match, "name": name, "amount": str(amount)})
        else:
            out.append({"key": f"fix:{stamp}:{i}", "name": name,
                        "amount": str(amount), "state": ""})
    return out


# ── картка ───────────────────────────────────────────────────────────

def fmt(v: Decimal | None) -> str:
    """2291 → «2 291»; 2217.2 → «2 217,20»."""
    if v is None:
        return "?"
    q = v.quantize(Decimal("0.01"))
    whole, _, cents = f"{q:.2f}".partition(".")
    out = f"{int(whole):,}".replace(",", " ")
    return out if cents == "00" else f"{out},{cents}"


def _state_word(p: dict) -> str:
    if p.get("state") == "failed":
        return "❌ отбило"
    if p.get("got"):
        return f"💰 зашло {fmt(money(p['got']))}"
    if p.get("state") == "hold":
        return "⏳ на рассмотрении"
    if p.get("paid_msg"):
        return "✅ оплатил, ждём зачисления"
    if p.get("link"):
        return "🔗 ссылка отправлена, ждём оплату"
    return "нужна ссылка"


def card_lines(payers: list[dict], tariff: Decimal | None,
               cut: int = 40, known: bool = True) -> list[str]:
    """Таблиця платників для картки й підсумок під нею."""
    if not payers:
        return []
    out = [f"💳 <b>Плательщики PayPal ({len(payers)})</b>"]
    for i, p in enumerate(payers[:cut], 1):
        name = html.escape(p["name"][:28], quote=False)
        line = f"{i}. {name} · {fmt(money(p['amount']))} $ · {_state_word(p)}"
        if p.get("moved_from"):
            line += f" <i>(из {p['moved_from']})</i>"
        if p.get("state") == "failed":
            line = f"<s>{line}</s>"
        out.append(line)
    if len(payers) > cut:
        out.append(f"<i>…и ещё {len(payers) - cut}</i>")
    t = DEFAULT_TARIFF if tariff is None else Decimal(tariff)
    pct = format(t.normalize(), "f").replace(".", ",")
    if not known:
        pct += "%, тариф не указан"
    else:
        pct += "%"
    out.append(f"<b>Заявлено:</b> {fmt(claimed(payers))} $ · "
               f"<b>Зашло:</b> {fmt(arrived(payers))} $")
    if arrived(payers) > 0:
        out.append(f"<b>К выплате (−{pct}):</b> {fmt(payout(payers, tariff))} USDT")
    else:
        # «0 USDT» читалось як посчитанная сумма. Её ещё нет.
        out.append(f"<i>К выплате (−{pct}): появится, когда зайдут деньги</i>")
    return out
