"""Що клієнт віддає і що хоче отримати — за дієсловами й прийменниками.

Навіщо. Тип операції в замовника — це пара «що віддаємо → що отримуємо»:
USDT → готівка це «USDT CASH», готівка → USDT — «CASH USDT», Payoneer →
готівка — «Payoneer CASH» і так далі. Клієнти ж пишуть як завгодно:

    «есть 10000 usdt, нужны наличные в Киеве»
    «5000 usdt выдать кешем в Одессе»
    «поменять 5000 usdt на наличные»
    «обнал usdt 20000 в Киеве»
    «отдам тез 3000, нужен кеш»

Ловити кожну таку фразу окремим правилом — це нескінченний список, у
якому завжди бракуватиме саме тієї, яку напише наступний клієнт (так і
сталося на показі: «50к EUR будет у вас?»). Тому тут не фрази, а граматика:
кожну згадку активу (USDT, готівка, Payoneer, гривня, переказ, юань,
злотий) бот відносить до сторони «віддає» чи «отримує» за найближчим
дієсловом або прийменником у тій самій частині речення, а тип виходить
із пари сторін.

Чисті функції, без бази. Перевіряються на корпусі фраз у
scripts/check_recognition.py.
"""

from __future__ import annotations

import re

# ── що за актив ───────────────────────────────────────────────────────

_KINDS = (
    ("CNY", r"rmb|cny|юан\w*|юанів"),
    ("PLN", r"pln|zł|zl|злот\w*"),
    ("USDT", r"usdt|юсдт|тез|теза|тезом|тезу|тезе|тезер\w*|tether|трц\w*|"
             r"trc\w*|крипт\w*|usdtшк\w*"),
    ("CASH", r"налич\w*|нал|налом|налу|кеш\w*|кэш\w*|cash|готівк\w*|кешем|"
             r"купюр\w*"),
    ("PION", r"пион\w*|піонер\w*|пейон\w*|пейонир\w*|payoneer\w*|пеон\w*"),
    ("UAH", r"грн|гривн\w*|гривен\w*|гривень|uah|₴"),
    ("FIAT", r"eur|евро|евр|євро|usd|доллар\w*|долар\w*|бакс\w*|€|\$|дол"),
)
# Носії, а не валюти: «карта», «ФОП», «компания», «счёт». Вони кажуть,
# яким шляхом рухаються гроші, але прийменник біля них сторону не задає:
# «скину 50000 грн на карту» — карта ваша, а віддаю я.
_CARRIERS = (
    ("UAH", r"карт[уаыои]|картк\w*|карточк\w*|фоп\w*|приват\w*|моно\w*"),
    ("BANK", r"swift|свифт\w*|sepa|сепа|инвойс\w*|інвойс\w*|invoice\w*|"
             r"компани\w*|фирм\w*|счет\w*|счёт\w*|рахун\w*|переводом|"
             r"переказом|бн|безнал\w*|iban"),
)
_KIND_RX = [(k, re.compile(rf"^(?:{p})$")) for k, p in _KINDS]
_CARRIER_RX = [(k, re.compile(rf"^(?:{p})$")) for k, p in _CARRIERS]

# ── дієслова ──────────────────────────────────────────────────────────

GIVE = re.compile(
    r"^(?:отдам|отдаем|отдаём|отдаю|даю|дам|віддам|віддаємо|віддаю|"
    r"скину|скинем|скинемо|отправлю|отправим|відправлю|відправимо|"
    r"переведу|переведем|переведём|переведемо|оплатим|оплачу|оплатимо|"
    r"заплачу|заплатим|заплатимо|заплатить|заплатити|заплатим|"
    r"сдам|сдаем|сдаём|здам|принесу|принесем|принесём|продам|продаю|"
    r"продать|продаем|продаём|продамо|продати|продаємо|"
    r"примете|примите|принимаете|приймете|приймаєте|прийміть|принять|"
    r"прийняти|прийнять|приймите|принять|примете|"   # суржик теж
    r"поменять|обменять|поміняти|обміняти|сменять|меняю|міняю|поменяю|"
    r"маю|имею|имеем|маємо|отдадим|віддамо|заберете|заберёте|заберіть|"
    r"забирайте)$")
GET = re.compile(
    r"^(?:нужно|нужны|нужен|нужна|надо|треба|потрібно|потрібні|потрібен|"
    r"потрібна|купим|куплю|купить|купити|купимо|візьмемо|візьму|возьмем|"
    r"возьмём|возьму|получить|получу|получим|отримати|отримаю|пополнить|"
    r"поповнити|пополните|поповніть|пополним|закинуть|закиньте|закинути|"
    r"закиньте|скиньте|сбросьте|киньте|оплатить|оплатите|оплатіть|"
    r"оплатити|отправьте|отправить|відправте|відправити|переведите|"
    r"перевести|переказати|давайте|дайте|можете|сможете|зможете|"
    r"потребност\w*|потреба|потребу|примем|приймемо|"
    # «10к на юсдт и остальное кеш» — решту теж отримує клієнт.
    r"остальное|остальные|остаток|решту|решта|заберем|заберём|заберу|"
    r"заберемо)$")
# «Есть / є / найдется / будет» — питання («есть 5к EUR?») означає «хочу
# отримати», розповідь («есть 10000 usdt, нужны наличные») — «віддаю».
ASK_OR_HAVE = re.compile(r"^(?:есть|є)$")
# «Найдется / будет / маєте» — лише в питанні. У розповіді («надо будет
# 20к USD», «на NWD не будет») вони нічого не кажуть про сторону.
ASK_ONLY = re.compile(
    r"^(?:найд\w*|знайд\w*|будет|будут|буде|будуть|имеется|имеются|маєте|"
    r"имеете)$")
# Дієслова, які самі по собі означають «отримати готівку». Сторону
# сусідам вони не задають: «обнал usdt» — usdt клієнт віддає.
CASH_VERB = re.compile(
    r"^(?:выдать|выдайте|видати|видайте|выдача|видача|выдаче|видачі|"
    r"обнал\w*|обналичить|снять|зняти|снимем|знімемо)$")
# Перестановка готівки між містами.
MOVE_CASH = re.compile(r"^(?:перестанов\w*|перекин\w*|перевезти|передать|"
                       r"передати|переслать|переправить)$")

_BOUNDARY = {",", ".", ";", "!", "?", "\n", "—", "–", "-", "/"}
_LOCATIVE = ("е", "і", "ах", "ях")
WINDOW = 4


def _locative(word: str) -> bool:
    """«на пионере», «на карте» — де лежить, а не куди. «На наличные» —
    куди: закінчення -ые/-ие не місцевий відмінок."""
    # Латиницею відмінка не видно: «на payoneer» — і «де лежить», і «куди».
    # Тоді вирішує дієслово, а не прийменник.
    if re.match(r"^[a-z$€]", word):
        return True
    return word.endswith(_LOCATIVE) and not word.endswith(("ые", "ие", "ое"))


def _kind(word: str) -> tuple[str, bool] | None:
    for kind, rx in _KIND_RX:
        if rx.match(word):
            return kind, False
    for kind, rx in _CARRIER_RX:
        if rx.match(word):
            return kind, True
    return None


# Хто приймає — важливо. «Примете / можете принять пионер?» — клієнт
# віддає, ми приймаємо. «Можем принять пионер», «примем» — приймає
# клієнт, тобто ми йому поповнюємо. Голе «Принять 15000 usdt» на початку
# — прохання до нас прийняти, тобто клієнт віддає.
_WE_TAKE = re.compile(r"(?i)\b(можем|можемо|готовы|готові|сможем|зможемо)\s+"
                      r"(принять|прийняти|прийнять)\b")
_YOU_TAKE = re.compile(r"(?i)\b(можете|сможете|зможете|готовы ли)\s+"
                       r"(принять|прийняти|прийнять)\b")


# «Отправить / оплатить / перевести вам» — платить нам буде клієнт.
_TO_US = re.compile(r"(?i)\b(отправить|оплатить|перевести|заплатить|скинуть|"
                    r"відправити|оплатити|переказати|заплатити|скинути)\s+"
                    r"(вам|вас)\b")


# «Готовы / можем / хотим отправить» — відправляє клієнт.
_WE_SEND = re.compile(r"(?i)\b(готовы|готові|можем|можемо|хотим|хочемо|хочу)\s+"
                      r"(отправить|перевести|оплатить|заплатить|скинуть|"
                      r"відправити|переказати|оплатити|скинути)\b")
# «кеш с Киева в Прагу» — з міста в місто.
_CITY_TO_CITY = re.compile(r"\b(с|з|из|із)\s+[А-ЯІЇЄA-Z]\w+\s+(в|до|на)\s+"
                           r"[А-ЯІЇЄA-Z]\w+")


# «Можем от орион 15к евро», «можем с KR» — клієнт пропонує відправити
# з (його) компанії, тобто платить нам він.
_WE_GIVE_FROM = re.compile(r"(?i)\b(можем|можемо|можу|могу|сможем|зможемо)\s+"
                           r"(?:от|с|з|із|из)\s+(?!вами|вас|тобой|тобою)\w+")


def _tokens(text: str) -> list[str]:
    t = (text or "").lower()
    # «15 с чем-то евро» — хвостик між сумою й валютою розриває їх.
    t = re.sub(r"(\d)\s+с\s+(?:чем[\s-]?то|хвостиком|копейками|копейкой)\b",
               r"\1", t)
    t = _WE_GIVE_FROM.sub(" отправлю ", t)
    t = _TO_US.sub(" отправлю ", t)
    t = _WE_SEND.sub(" отправлю ", t)
    t = _WE_TAKE.sub(" примем ", t)
    t = _YOU_TAKE.sub(" примете ", t)
    return re.findall(r"[\w]+|[€$₴]|[,.;!?\n—–/-]", t)


def _clauses(tokens: list[str]) -> list[tuple[list[str], bool]]:
    """Частини речення між розділовими знаками. Друге — чи це питання."""
    out, cur = [], []
    for t in tokens:
        if t in _BOUNDARY:
            if cur:
                out.append((cur, t == "?"))
            cur = []
        else:
            cur.append(t)
    if cur:
        out.append((cur, False))
    return out


def sides(text: str) -> tuple[set[str], set[str]]:
    """(що віддає, що отримує) — набори видів активів."""
    give: set[str] = set()
    get: set[str] = set()
    loose: set[str] = set()
    for words, question in _clauses(_tokens(text)):
        clause_side = None
        for w in words:
            if GIVE.match(w):
                clause_side = clause_side or "give"
            elif GET.match(w):
                clause_side = clause_side or "get"
            elif ASK_OR_HAVE.match(w):
                clause_side = clause_side or ("get" if question else "give")
            elif question and ASK_ONLY.match(w):
                clause_side = clause_side or "get"
        for i, w in enumerate(words):
            if CASH_VERB.match(w):
                get.add("CASH")
                continue
            found = _kind(w)
            if found is None:
                continue
            kind, carrier = found
            side = None
            prev = words[i - 1] if i else ""
            if not carrier and prev in ("на", "в", "у") \
                    and not _locative(w):
                side = "get"
            elif not carrier and prev in ("с", "з", "со", "из", "із"):
                side = "give"
            elif not carrier and prev == "за":
                # «Продам пион за наличку» — за неї отримують; «куплю usdt
                # за наличные», «за наличные хочу usdt» — нею платять.
                side = "get" if clause_side == "give" else "give"
            if side is None:
                for back in range(i - 1, max(-1, i - 1 - WINDOW), -1):
                    v = words[back]
                    if GIVE.match(v):
                        side = "give"
                    elif GET.match(v):
                        side = "get"
                    elif ASK_OR_HAVE.match(v):
                        side = "get" if question else "give"
                    elif question and ASK_ONLY.match(v):
                        side = "get"
                    if side:
                        break
            if side == "give":
                give.add(kind)
            elif side == "get":
                get.add(kind)
            else:
                loose.add(kind if not carrier else f"{kind}*")
    # Те, що лишилось без сторони, — на протилежну, якщо відома лише одна.
    # Порівнюємо вже зведені види: «долари» й «з компанії» — той самий
    # переказ, і віддати його й отримати одночасно клієнт не може.
    # Валюта без сторони поруч із готівкою, яку клієнт отримує, — це
    # валюта тієї готівки: «$600 баксов выдать» — долари видаємо, а не
    # приймаємо переказом. Носій («бн», «компания») — інша річ: це спосіб,
    # яким клієнт платить.
    if "CASH" in get:
        loose -= {"FIAT", "UAH"}
    loose = {k.rstrip("*") for k in loose}
    give, get, loose = _reduce(give), _reduce(get), _reduce(loose)
    if give and not get:
        get = loose - give
    elif get and not give:
        give = loose - get
    return give, get


def _reduce(side: set[str]) -> set[str]:
    """Готівка поруч із валютою — це готівка в цій валюті, а не переказ."""
    out = set(side)
    if "CASH" in out:
        out -= {"FIAT", "UAH", "BANK"}
    if "FIAT" in out:
        out.discard("FIAT")
        out.add("BANK")
    return out


def classify(text: str) -> str:
    """Тип операції за сторонами. Порожньо — сторони не склались."""
    tokens = _tokens(text)
    cash_mentions = sum(1 for t in tokens if (_kind(t) or ("",))[0] == "CASH")
    if cash_mentions and (any(MOVE_CASH.match(t) for t in tokens)
                          or _CITY_TO_CITY.search(text or "")):
        return "IN_CASH_CASH"

    give, get = sides(text)
    if "CNY" in get:
        return "OUT_CNY"
    if "PLN" in get:
        return "OUT_ZL"
    if "CASH" in get:
        if "CASH" in give:
            return "IN_CASH_CASH"
        if "USDT" in give:
            return "IN_USDT_CASH"
        if "PION" in give:
            return "IN_PAYONEER_CASH"
        if "BANK" in give:
            return "IN_BANK_CASH"
        return ""
    if "CASH" in give and "USDT" in get:
        return "OUT_CASH_USDT"
    if "PION" in get:
        return "OUT_PAYONEER"
    if "PION" in give:
        return "IN_PAYONEER"
    if "UAH" in get and "UAH" not in give:
        return "OUT_UAH"
    if "UAH" in give and not get - {"USDT"}:
        return "IN_UAH"
    if "BANK" in get and "BANK" not in give:
        return "OUT_BANK"
    if "BANK" in give and not get - {"USDT"}:
        return "IN_BANK"
    # Дві готівки без дієслів: «кеш в Киеве — кеш в Вене».
    if cash_mentions >= 2 and not give and not get:
        return "IN_CASH_CASH"
    return ""
