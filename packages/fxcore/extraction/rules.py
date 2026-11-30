"""Витягування угоди з вікна повідомлень на правилах.

Принцип: кожне повідомлення дає «сигнали» (валюта, спосіб, сума, курс...).
Сигнали накопичуються по вікну з урахуванням свіжості — пізніше повідомлення
перекриває раніше, бо люди уточнюють і виправляють себе.

Впевненість рахується від повноти набору, а не від «здогадки моделі»:
чим більше критичних полів заповнено узгоджено, тим вища.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from decimal import Decimal

from fxcore.enums import OPERATION_CHOICES
from fxcore.extraction import calc
from fxcore.extraction import patterns as pt
from fxcore.extraction import payouts
from fxcore.extraction.seed import SEED, Term

_WORD_SPLIT = re.compile(r"[^\wєїіґёъыэ'$€₴@.]+", re.IGNORECASE | re.UNICODE)
# те саме навиворіт: самі слова, а не роздільники — потрібні їхні позиції
_WORD_RE = re.compile(r"[\wєїіґёъыэ'$€₴@.]+", re.IGNORECASE | re.UNICODE)


def _tokenize(low: str) -> tuple[list[str], list[int]]:
    """Слова та їхні зміщення в рядку."""
    words, starts = [], []
    for m in _WORD_RE.finditer(low):
        w = m.group(0).strip(".").strip("'")
        if w:
            words.append(w)
            starts.append(m.start())
    return words, starts


# символи валют, які пишуть впритул до числа: «10000$», «500€»
_CURRENCY_SIGNS = "$€₴£¥"
_SIGN_SPLIT = re.compile(rf"([{_CURRENCY_SIGNS}])")

# Слово, приліплене до числа: «30000грн», «6000грн», «1000грн».
#
# Так пишуть постійно, і словник цього не бачив узагалі: «30000грн» це один
# токен, а в ньому шукається ціле слово «грн». Сума при цьому знаходилась
# окремим правилом у patterns, тому картка виходила з числом і без валюти —
# «30 000 ?» замість «30 000 UAH». Виглядало це так, ніби бот не бачить
# гривень, хоча не бачив він саме слова.
#
# Дві умови, обидві щоб не зламати те, що працює. Тільки кирилиця: латиною
# пишуть номери документів («04NWD»), і різати їх не можна. Від двох літер:
# «12к» це множник, він розбирається цілим токеном, і «12 к» зробило б із
# нього окреме слово «к».
_GLUED_WORD = re.compile(r"(\d)([а-яіїєґ]{2,})", re.IGNORECASE)
# Адреса гаманця: TRON (T + 33 знаки base58) або EVM (0x + 40 hex).
_WALLET = re.compile(r"\b(?:T[1-9A-HJ-NP-Za-km-z]{33}|0x[0-9a-fA-F]{40})\b")


def norm(text: str) -> str:
    """Єдина нормалізація для словника й для пошуку.

    ё→е        — у чатах пишуть і так, і так («зелёный» / «зеленый»)
    «10000$»   — символ валюти відділяємо пробілами, інакше він злипається
                 з числом в один токен і не знаходиться у словнику
    «30000грн» — те саме словами: без пробілу валюта не знаходиться
    """
    text = text.lower().replace("ё", "е").replace("Ё", "е")
    text = _GLUED_WORD.sub(r"\1 \2", text)
    return _SIGN_SPLIT.sub(r" \1 ", text).strip()


# ── Індекс словника ──────────────────────────────────────────────────────

class Lexicon:
    """Пошук термінів у тексті. Готується один раз, далі тільки читається."""

    def __init__(self, terms: list[Term] | None = None) -> None:
        self._by_word: dict[str, list[Term]] = {}
        self._phrases: list[Term] = []
        # Межі між заявками — окремим списком, бо їх треба шукати не як
        # усі інші терміни («є чи немає»), а разом із позицією в тексті:
        # саме по ній ріжеться повідомлення з двома заявками.
        #
        # Довші фрази першими: «и еще одна задача» має спрацювати раніше
        # за «и еще», інакше межа стане на два слова лівіше, ніж треба.
        self._splits: list[tuple[str, str]] = []
        for t in terms if terms is not None else SEED:
            key = norm(t.term)
            if " " in key:
                self._phrases.append(t)
            else:
                self._by_word.setdefault(key, []).append(t)
            if t.category == "MARKER" and t.maps_to in ("SPLIT", "SPLIT_WEAK"):
                self._splits.append((key, t.maps_to))
        self._splits.sort(key=lambda kv: -len(kv[0]))

    def split_terms(self) -> list[tuple[str, str]]:
        """Фрази-межі: (нормалізована фраза, SPLIT | SPLIT_WEAK)."""
        return self._splits

    def match_positions(self, text: str) -> list[tuple[Term, int]]:
        """Терміни разом з індексом слова — щоб дивитись прийменник перед ними.

        Обробляє і окремі слова, і багатослівні фрази («еще раз так же»,
        «хто дасть»). Фраза отримує індекс свого ПЕРШОГО слова — тоді
        прийменник перед нею шукається там, де й треба.
        """
        low = norm(text)
        words, starts = _tokenize(low)
        out: list[tuple[Term, int]] = []

        # багатослівні фрази — за позицією в рядку
        for t in self._phrases:
            phrase = norm(t.term)
            pos = low.find(phrase)
            if pos < 0:
                continue
            idx = next((i for i, s in enumerate(starts) if s >= pos), 0)
            out.append((t, idx))

        # окремі слова
        for i, w in enumerate(words):
            if not w:
                continue
            for t in self._by_word.get(w, ()):
                out.append((t, i))
            if len(w) > 4 and w not in self._by_word:
                for cut in (1, 2, 3):
                    if w[:-cut] in self._by_word:
                        for t in self._by_word[w[:-cut]]:
                            out.append((t, i))
                        break
        return out

    def words(self, text: str) -> list[str]:
        return _tokenize(norm(text))[0]

    def match(self, text: str) -> list[Term]:
        low = norm(text)
        hits: list[Term] = []

        for t in self._phrases:
            if norm(t.term) in low:
                hits.append(t)

        for raw in _WORD_SPLIT.split(low):
            w = raw.strip(".").strip("'")
            if not w:
                continue
            hits.extend(self._by_word.get(w, ()))
            # проста нормалізація закінчень: «баксів» → «бакс»
            if len(w) > 4 and w not in self._by_word:
                for cut in (1, 2, 3):
                    stem = w[:-cut]
                    if stem in self._by_word:
                        hits.extend(self._by_word[stem])
                        break
        return hits


def _currency_in(lex: "Lexicon", fragment: str) -> str | None:
    """Валюта в шматку тексту біля суми.

    Потрібна переліку виплат: «30000грн» і «1000 в юсдт» стоять в одному
    реченні, і без прив'язки до місця обидві суми дістали б одну валюту.

    «MONEY» пропускаємо: це узагальнене «гроші», яким позначені слова
    на кшталт «бабки». Для валюти виплати воно нічого не каже, а стоячи
    в переліку, виглядало б як справжній код.
    """
    for t in lex.match(fragment):
        if t.category == "CURRENCY" and t.maps_to != "MONEY":
            return t.maps_to
    return None


_DEFAULT_LEXICON = Lexicon()

# ── Прийменники напрямку ─────────────────────────────────────────────────
# «закинуть НА пионера» — Payoneer це куди, а не звідки.
# «12к зелени налом ЗА моно» — моно теж куди (що отримуємо навзамін).
TO_PREP = frozenset({
    "на", "в", "у", "за", "до", "через",
})

# Дієслова руху. Вони теж вказують «куди», але лише на слово одразу за
# собою: «скинь юсдт» — так, «закинь 3000 налом на пионера» — ні, бо нал
# тут те, що клієнт приносить, а «куди» сказано далі прийменником.
# Поки вони лежали в одному наборі з прийменниками, дієслово на початку
# речення фарбувало в «куди» все, що йшло за ним.
TO_VERB = frozenset({
    "переведи", "закинь", "закинуть", "скинь", "скинуть",
    "отправь", "отправить", "перекинь", "перекинуть",
})
FROM_PREP = frozenset({
    "с", "со", "из", "від", "од", "з", "зі", "маю", "есть", "є", "имею",
    # «принять ОТ МЕНЯ 5000 вайза», «поменять СВОИ 10000 пионера» — присвійні
    # слова так само надійно вказують сторону, як і прийменники: те, що
    # клієнт називає своїм, він віддає.
    "от", "меня", "мене", "мои", "мої", "свои", "свої", "мій", "мой",
})

# Дієслова видачі. «выдать юсдт» — юсдт це те, що отримує клієнт, тобто
# сторона «to». Без них фраза «принять от меня 5000 вайза и выдать юсдт»
# не мала жодного прийменника, сторони визначались за порядком слів — і
# USDT ставав тим, що клієнт приносить.
ISSUE_VERB = frozenset({
    "выдать", "выдай", "выдайте", "выдаем", "выдаём", "отдать", "отдай",
    "отдайте", "вернуть", "верните",
    "видати", "видай", "видайте", "віддати", "віддай", "віддайте",
    "повернути", "поверніть",
})


def _direction(words: list[str], idx: int,
               city_at: frozenset[int] = frozenset()) -> str | None:
    """Куди віднести метод чи валюту: 'to', 'from' або None (за порядком).

    Числа при погляді назад пропускаємо. «от меня 5000 вайза»: між
    вказівником сторони й самим словом стоїть сума, і без пропуску
    двох кроків назад не вистачало — прийменник лишався непоміченим,
    а сторона визначалась навмання.
    """
    # дієслово діє тільки впритул
    if idx > 0 and words[idx - 1] in TO_VERB:
        return "to"

    seen = 0
    j = idx - 1
    while j >= 0 and seen < 2:
        w = words[j]
        j -= 1
        if not w:
            continue
        if w.isdigit() or w.replace(".", "").replace(",", "").isdigit():
            continue                     # сума між прийменником і словом
        seen += 1
        if w in TO_PREP or w in ISSUE_VERB:
            # «в киеве 50000 евро» — тут «в» про місце, а не про напрямок.
            # Відрізняємо за тим, що йде одразу після нього: якщо назва
            # міста, це локація. Інакше євро ставало тим, що клієнт
            # отримує, хоча він його приносить.
            if (j + 2) in city_at:
                continue
            return "to"
        if w in FROM_PREP:
            return "from"
    return None


# ── Результат ────────────────────────────────────────────────────────────

@dataclass
class Extraction:
    operation_type: str = "UNKNOWN"
    from_currency: str | None = None
    from_amount: Decimal | None = None
    from_method: str = "UNKNOWN"
    from_bank_hint: str | None = None
    to_currency: str | None = None
    to_amount: Decimal | None = None
    to_method: str = "UNKNOWN"
    to_bank_hint: str | None = None
    rate: Decimal | None = None
    tariff: Decimal | None = None
    city: str | None = None
    city_from: str | None = None
    city_to: str | None = None
    requisites: dict = field(default_factory=dict)

    # Перелік виплат, коли в повідомленні їх кілька: «1000 в юсдт и
    # пополнить счета: Приват … Іваненко Олена -30000грн и 6000грн UA58…
    # Петренко Ірина». Це одна заявка, але переказів три, на три адреси —
    # і без переліку оператор ходив би за кожним номером у чат.
    #
    # Порожній список — звичайний випадок: одна виплата вже описана
    # сумами вгорі картки, і дублювати її переліком нема сенсу.
    payouts: list[dict] = field(default_factory=list)

    # Чи однозначний напрямок угоди. False означає: сторони визначені
    # за порядком слів, а не за прийменником чи назвою операції — тобто
    # система вгадала, і оператор має підтвердити.
    direction_certain: bool = True

    confidence: float = 0.0

    # Тип операції, названий самим клієнтом своїми словами: «куди
    # наступний?», «500 юаней», «есть 5к EUR?». Сильніший за пару способів
    # оплати, бо каже, ЩО людина хоче отримати, а не чим вона платить.
    intent: str = ""
    signals: list[str] = field(default_factory=list)
    unknown_terms: list[str] = field(default_factory=list)
    source_message_ids: list[int] = field(default_factory=list)
    # поля, заповнені за історією чату, а не витягнуті з тексту
    assumed: list[str] = field(default_factory=list)

    # Розрахунок із чату як його написали. Показуємо на картці, щоб
    # людина могла звірити наші числа з тим, що бачить у переписці, не
    # шукаючи те повідомлення.
    raw_calc: str | None = None
    # у розмові сказали «еще раз так же» — треба підтягнути минулу угоду
    repeat_previous: bool = False
    # «куди наступний платіж?» — клієнт просить реквізити. Сум і валют
    # у такій репліці немає, але це початок повноцінної задачі.
    new_request: bool = False
    # Адреса місця, яким клієнт оголосив цю задачу («есть еще одна
    # задача»): id повідомлення й зміщення в тексті, якщо заявок було дві
    # в одній репліці. Не прапорець, а саме адреса: з неї робиться ключ
    # гілки, тому повторний аналіз того самого вікна потрапляє в ту саму
    # задачу, а не створює нову копію щоразу.
    split_key: str | None = None
    # текст, з якого все почалось — показуємо на картці замість порожніх
    # сум, інакше картка виглядає зламаною
    trigger_text: str | None = None

    def critical_filled(self) -> int:
        return sum(
            1 for v in (self.from_currency, self.from_amount, self.to_currency)
            if v is not None
        )

    def is_empty_amounts(self) -> bool:
        """Чи немає в заявці жодної цифри — ні суми, ні курсу."""
        return (self.from_amount is None and self.to_amount is None
                and self.rate is None)

    def is_empty(self) -> bool:
        # Запит на реквізити цифр не містить, але задачею є: саме з нього
        # починається цикл. Без цієї перевірки він відсіється як порожній.
        if self.new_request:
            return False
        return (
            self.from_currency is None
            and self.to_currency is None
            and self.from_amount is None
            and self.rate is None
        )


# ── Оцінка одного повідомлення ───────────────────────────────────────────

def score_message(text: str | None, lex: Lexicon | None = None) -> tuple[float, list[str]]:
    """Наскільки повідомлення схоже на розмову про угоду. 0..1 + причини."""
    if not text or len(text.strip()) < 2:
        return 0.0, []

    lex = lex or _DEFAULT_LEXICON
    hits = lex.match(text)
    reasons: list[str] = []
    score = 0.0

    cats = {h.category for h in hits}
    if "CURRENCY" in cats:
        score += 0.35; reasons.append("HAS_CURRENCY")
    if "METHOD" in cats:
        score += 0.25; reasons.append("HAS_METHOD")
    if "OPERATION" in cats:
        score += 0.20; reasons.append("HAS_OPERATION")
    if "CITY" in cats:
        score += 0.10; reasons.append("HAS_CITY")
    if "MARKER" in cats:
        score += 0.10; reasons.append("HAS_MARKER")

    # «еще раз так же» — це повноцінна заявка, просто висловлена посиланням
    # на минулу угоду. Вага має бути як у суми, інакше фраза відсіється шумом.
    if any(h.category == "MARKER" and h.maps_to == "REPEAT" for h in hits):
        score += 0.35; reasons.append("HAS_REPEAT")

    # «Куди наступний платіж?» — заявка без жодної цифри. Вага як у суми:
    # це не уточнення до розмови, а її початок.
    if any(h.category == "MARKER" and h.maps_to == "NEW_REQUEST" for h in hits):
        score += 0.40; reasons.append("HAS_NEW_REQUEST")

    # «Гроші зайшли?», «Коли видача?», «Забрав» — питання клієнта про етап.
    # Цифр у них теж немає, але це не балаканина: вони вимагають відповіді,
    # і саме через такі запитання без відповіді цикл розтягується на тижні.
    if any(h.category == "MARKER" and h.maps_to in ("CREDITED", "ISSUE", "PICKED")
           for h in hits):
        score += 0.25; reasons.append("HAS_STAGE_QUESTION")

    if pt.find_amounts(text):
        score += 0.35; reasons.append("HAS_AMOUNT")
    if pt.find_rate(text) is not None:
        score += 0.20; reasons.append("HAS_RATE")
    if pt.find_requisites(text):
        score += 0.30; reasons.append("HAS_REQUISITES")

    # Штраф за флуд НЕ застосовуємо, якщо в повідомленні є тверда ознака угоди.
    # «не давайте лучше 10000» — це не балаканина: слово «давай» тут службове,
    # а сума реальна. Інакше одне ввічливе слово вбиває справжній сигнал.
    # HAS_REPEAT теж тут: у «так же» слово «так» числиться флудом і без цього
    # з'їдало б бали в самої конструкції повтору
    hard_signal = {"HAS_AMOUNT", "HAS_REQUISITES", "HAS_RATE",
                   "HAS_REPEAT", "HAS_NEW_REQUEST"} & set(reasons)
    noise = sum(h.weight for h in hits if h.category == "NOISE")
    if noise < 0 and not hard_signal:
        score += noise * 0.30
        reasons.append("NOISE")

    return max(0.0, min(1.0, score)), reasons


# Поріг для окремої репліки «з нуля»
THRESHOLD_COLD = 0.30
# Поріг усередині живої розмови: коли в чаті вже є відкрита угода, короткі
# уточнення на кшталт «в братиславе» чи «курс 43.12» — це її продовження,
# а не випадковий флуд.
#
# Значення 0.10 підібране не навмання: це вага одного доменного терміна
# (місто або маркер наміру). Тобто в розмові проходить усе, де є хоч одне
# знайоме слово, і не проходить чистий флуд — він дає рівно нуль.
THRESHOLD_WARM = 0.10


def is_noise(text: str | None, threshold: float = THRESHOLD_COLD) -> bool:
    score, _ = score_message(text)
    return score < threshold


# ── Витягування по вікну ─────────────────────────────────────────────────

@dataclass
class Msg:
    id: int
    text: str | None
    sender: str | None = None
    has_media: bool = False

    # Повідомлення наших людей: сапорта, оператора, бухгалтера.
    #
    # Розпізнавач отримує їх навмисно — розрахунок калькулятора, який
    # написав співробітник, є останнім словом про суму (див. calc нижче).
    # Але розбирати їх як заявку не можна. Процесор давно позначає їх
    # шумом, і в коментарі там написано, що «все, що написали свої, у
    # сигнал не йде», — тільки сам розпізнавач цієї позначки не бачив і
    # розбирав їх нарівні з клієнтськими. Шаблон видачі «Сума до видачі :
    # 12 970.00 USD» проходив поріг на максимальний бал.
    #
    # Для визначення типу це критично: назва нашої компанії в реквізитах,
    # які надіслав сапорт, читалась би як «клієнт хоче платіж із KR».
    staff: bool = False


# Пункт списку на початку рядка: «1)», «2.», «— », «• ». Двозначні номери
# й не більше: «2024 год» пунктом бути не має.
_LIST_ITEM = re.compile(r"^[ \t]*(?:\d{1,2}\s*[).]|[-–—•*])[ \t]+", re.MULTILINE)


class Piece:
    """Шматок повідомлення: усе з оригіналу, крім тексту.

    Клієнт часто вміщає дві заявки в одну репліку — «250к грн на карту,
    и еще 5000 долларов наличными в Одессе». Різати такий випадок можна
    лише всередині тексту, але все інше про повідомлення — хто написав,
    чи це шум, який у нього id — лишається тим самим. Проксі дає рівно
    це: копіювати поля не треба, а той, хто отримав шматок, працює з ним
    як зі звичайним повідомленням.
    """

    __slots__ = ("origin", "text", "at", "kind")

    def __init__(self, origin, text: str, at: int, kind: str | None = None) -> None:
        self.origin = origin
        self.text = text
        self.at = at            # зміщення в оригінальному тексті
        self.kind = kind        # чим шматок починається: SPLIT / SPLIT_WEAK / None

    def __getattr__(self, name):
        return getattr(self.origin, name)

    @property
    def key(self) -> str:
        """Стійка адреса шматка. Однакова при кожному розборі вікна."""
        return f"{self.origin.id}" if self.at == 0 else f"{self.origin.id}.{self.at}"


def _cut_text(text: str, lex: Lexicon) -> list[tuple[int, str, str | None]]:
    """Текст → шматки (зміщення, текст, вид межі, з якої шматок починається).

    Порівнюємо з lower(), а не з norm(): norm розсовує символи валют
    пробілами й зсуває всі зміщення, а різати треба оригінальний текст.
    Фраз-меж із символами валют не буває, тому lower() тут достатньо.
    """
    low = text.lower().replace("ё", "е")
    cuts: dict[int, str] = {}
    taken: list[tuple[int, int]] = []        # уже зайняті ділянки тексту

    for phrase, kind in lex.split_terms():
        start = 0
        while (i := low.find(phrase, start)) != -1:
            start = i + 1
            end = i + len(phrase)
            # тільки ціле слово: «и еще» всередині «поищем» — не межа
            if (i and low[i - 1].isalnum()) or low[end:end + 1].isalnum():
                continue
            # Довша фраза вже накрила це місце. Без перевірки «есть еще
            # одна задача» різалось би двічі: спершу цілком, потім ще раз
            # по вкладеному «еще одна задача» — і між двома різами
            # лишався б огризок «есть», приліплений до попередньої заявки.
            if any(i < t_end and end > t_start for t_start, t_end in taken):
                continue
            cuts[i] = kind
            taken.append((i, end))

    # Нумерований список — те, як замовник насправді пише кілька заявок:
    #
    #   1) mail@example.com … Сумма: 3000 дол
    #   2) mail@other.com   … Сумма: 1300 дол
    #
    # Жодного «еще одна задача» тут немає й не буде: межу видно очима, а
    # не словами. Слабкою вона лишається навмисно — нумерацією так само
    # оформлюють кроки інструкції, тому ділити будемо тільки там, де в
    # пункті є власна сума й власна валюта чи спосіб оплати.
    for m in _LIST_ITEM.finditer(low):
        i, end = m.start(), m.end()
        if any(i < t_end and end > t_start for t_start, t_end in taken):
            continue
        cuts[i] = "SPLIT_WEAK"
        taken.append((i, end))

    if not cuts:
        return [(0, text, None)]

    out: list[tuple[int, str, str | None]] = []
    edges = sorted(cuts)
    if edges[0] > 0:
        out.append((0, text[:edges[0]], None))
    for n, at in enumerate(edges):
        end = edges[n + 1] if n + 1 < len(edges) else len(text)
        out.append((at, text[at:end], cuts[at]))
    return [(at, part, kind) for at, part, kind in out if part.strip()]


def _pieces(messages: list[Msg], lex: Lexicon) -> list[Piece]:
    """Вікно → плаский список шматків у хронологічному порядку."""
    out: list[Piece] = []
    for m in messages:
        if not m.text:
            out.append(Piece(m, m.text or "", 0))
            continue
        for at, part, kind in _cut_text(m.text, lex):
            out.append(Piece(m, part, at, kind))
    return out


def _boundaries(pieces: list[Piece], lex: Lexicon) -> list[int]:
    """Індекси шматків, якими клієнт оголосив НАСТУПНУ задачу.

    Шукаємо ДО оцінювання шуму: сама фраза «есть еще одна задача» не має
    ні суми, ні валюти, тому шумовий фільтр відкинув би її раніше, ніж ми
    встигли б її помітити.
    """
    bounds: list[int] = []
    seen_amount = False          # чи була сума ДО цього шматка
    for idx, m in enumerate(pieces):
        if not m.text:
            continue
        marks = {(h.category, h.maps_to) for h in lex.match(m.text)}
        cats = {c for c, _ in marks}
        has_amount = bool(pt.find_amounts(m.text))

        # Межу міг поставити або словник («еще одна задача»), або сама
        # розмітка тексту — пункт списку. Друге в словнику не виразити:
        # це не слово, а форма запису.
        kind = getattr(m, "kind", None)

        if ("MARKER", "SPLIT") in marks or kind == "SPLIT":
            bounds.append(idx)
        elif ("MARKER", "SPLIT_WEAK") in marks or kind == "SPLIT_WEAK":
            # «а еще…» ділить вікно лише тоді, коли друга заявка описана
            # цілком: своя сума плюс валюта, спосіб оплати чи операція.
            # Інакше це доповнення до тієї самої угоди («и еще 500»), і
            # різати тут означало б плодити половинчасті картки.
            #
            # «еще раз так же» лишаємо осторонь: там своя гілка логіки,
            # яка бере зразком минулу угоду.
            complete = has_amount and bool(cats & {"CURRENCY", "METHOD", "OPERATION"})
            if seen_amount and complete and ("MARKER", "REPEAT") not in marks:
                bounds.append(idx)

        if has_amount:
            seen_amount = True

    return bounds


def split_windows(messages: list[Msg], lex: Lexicon | None = None
                  ) -> list[tuple[str | None, list]]:
    """Вікно → відрізки, по одному на заявку. Від старішого до новішого.

    Пара — (ключ межі, повідомлення). У першого відрізка ключа немає: він
    почався не з оголошення другої задачі, а просто з початку розмови.

    Ключ — це адреса шматка, з якого відрізок починається: id
    повідомлення й, якщо різали всередині тексту, зміщення в ньому. Він
    має бути стійким, бо з нього робиться ключ гілки, а вікно
    перечитується після кожної репліки — будь-що змінне породжувало б
    нову задачу щоразу.

    Коли меж немає — а це майже завжди — повертаємо вікно як є, тими
    самими об'єктами. Так найчастіший шлях лишається без жодних обгорток.

    Читаємо лише .id та .text, тому годяться і Msg, і рядки TgMessage.
    """
    lex = lex or _DEFAULT_LEXICON

    pieces = _pieces(messages, lex)
    bounds = _boundaries(pieces, lex)
    if not bounds:
        return [(None, messages)]

    starts = bounds if bounds[0] == 0 else [0, *bounds]
    at_bound = set(bounds)

    out: list[tuple[str | None, list]] = []
    for i, start in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else len(pieces)
        part = pieces[start:end]
        if part:
            out.append((pieces[start].key if start in at_bound else None, part))
    return out


def _no_zip(text: str) -> str:
    from fxcore.paypal import has_address, strip_addresses
    return strip_addresses(text) if has_address(text) else text


def extract(messages: list[Msg], lex: Lexicon | None = None,
            threshold: float = THRESHOLD_COLD) -> Extraction:
    """Головна функція. Пізніші повідомлення перекривають ранішні.

    threshold — нижчий, якщо в чаті вже йде розмова про відкриту угоду.

    Якщо у вікні кілька заявок, розбирається ОСТАННЯ. Це запасний шлях
    для викликів з одним результатом; хто хоче всі заявки, спершу ріже
    вікно через split_windows і кличе extract на кожен відрізок.
    """
    lex = lex or _DEFAULT_LEXICON
    out = Extraction()

    out.split_key, messages = split_windows(messages, lex)[-1]

    # Гаманець USDT у повідомленні — це валюта, яку клієнт хоче отримати.
    # «Можно еще 5000 сюда?» + адреса TRON (02.11, CL02) без цього лишалось
    # сумою без валюти, і заявка не заводилась.
    has_wallet = any(m.text and not m.staff and _WALLET.search(m.text)
                     for m in messages)
    messages = [replace(m, text=_WALLET.sub(" на usdt ", m.text))
                if m.text and not m.staff and _WALLET.search(m.text) else m
                for m in messages]

    # (індекс повідомлення, валюта, напрямок за прийменником)
    currencies: list[tuple[int, str, str | None]] = []
    methods: list[tuple[int, str, str, str | None]] = []  # (індекс, метод, банк, напрямок)
    amounts: list[tuple[int, Decimal]] = []
    cities: list[tuple[int, str]] = []
    op_from_text = False        # тип операції названо словом, а не виведено
    neutral_used = False        # сторону визначено за порядком, а не прийменником

    for idx, m in enumerate(messages):
        if not m.text or m.staff:
            continue
        score, reasons = score_message(m.text, lex)
        if score < threshold:
            continue

        out.source_message_ids.append(m.id)
        hits = lex.match(m.text)
        words = lex.words(m.text)

        positions = lex.match_positions(m.text)
        city_at = frozenset(wi for h, wi in positions if h.category == "CITY")

        for h, wi in positions:
            if h.category == "CURRENCY":
                currencies.append((idx, h.maps_to, _direction(words, wi, city_at)))
            elif h.category == "METHOD":
                methods.append((idx, h.maps_to, h.bank_hint,
                                _direction(words, wi, city_at)))
            elif h.category == "OPERATION":
                out.operation_type = h.maps_to
                op_from_text = True
            elif h.category == "CITY":
                cities.append((idx, h.maps_to))
            elif h.category == "MARKER" and h.maps_to == "REPEAT":
                out.repeat_previous = True
            elif h.category == "MARKER" and h.maps_to == "NEW_REQUEST":
                out.new_request = True
                out.trigger_text = (m.text or "").strip()[:200]

        # Індекс у американській адресі — не сума (див. paypal.strip_addresses).
        for a in pt.find_amounts(_no_zip(m.text)):
            amounts.append((idx, a))

        if (r := pt.find_rate(m.text)) is not None:
            out.rate = r

        if req := pt.find_requisites(m.text):
            out.requisites.update(req)

        # Кілька виплат в одному повідомленні. Шукаємо по кожному
        # повідомленню окремо й складаємо: клієнт часто дописує третій
        # рахунок наступною реплікою, і зв'язок «сума → рахунок» треба
        # шукати всередині тієї репліки, де обидва стоять поруч.
        if (rows := payouts.find(m.text, lambda frag: _currency_in(lex, frag))):
            out.payouts.extend(r.as_dict() for r in rows)

        out.unknown_terms.extend(_unknown(m.text, hits, lex))

    # Валюти розкладаємо за прийменником так само, як способи оплати.
    # «вы мне НА крипту» — крипта це куди, навіть якщо згадана першою.
    # Остання згадка перемагає — так само, як для суми. Раніше тут стояло
    # [0], тобто ПЕРША згадка у вікні, і виходила картка з двох різних
    # реплік: «давайте 20000 доларів» … «треба 45000 гривень» давало
    # «45 000 USD». Сума оновлювалась, валюта лишалась стара.
    def _latest(items):
        """Значення з найсвіжішого повідомлення, а в ньому — перше за порядком.

        Два різних правила навмисно. Між повідомленнями свіже перекриває
        старе: людина себе виправляє. Всередині одного речення виправлення
        немає — там працює порядок слів, тому в «на карту приватбанка»
        головне слово «карта», а не уточнення після нього.
        """
        if not items:
            return None
        idx = max(i for i, _ in items)
        return next(v for i, v in items if i == idx)

    cur_to = [(i, c) for i, c, d in currencies if d == "to"]
    cur_from = [(i, c) for i, c, d in currencies if d == "from"]

    # Валюти без прийменника беремо лише з ОСТАННЬОГО повідомлення, де вони
    # взагалі є. Складати їх через усе вікно не можна: «маю долари» п'ять
    # реплік тому й «треба гривні» зараз — це не дві сторони однієї угоди,
    # а стара репліка й нова. Але в межах одного повідомлення («20000
    # доларів на гривні») обидві сторони лишаються, як і були.
    neutral_idx = max((i for i, _, d in currencies if d is None), default=None)
    cur_neutral: list[str] = []
    for i, c, d in currencies:
        if d is None and i == neutral_idx and c not in cur_neutral:
            cur_neutral.append(c)

    out.to_currency = _latest(cur_to)
    out.from_currency = _latest(cur_from)

    cur_to_v = [c for _, c in cur_to]
    cur_from_v = [c for _, c in cur_from]
    for c in cur_neutral:
        if out.from_currency is None and c not in cur_to_v:
            out.from_currency = c
        elif out.to_currency is None and c not in cur_from_v and c != out.from_currency:
            out.to_currency = c

    # Спершу розкладаємо за прийменниками, решту — за порядком появи
    # Те саме правило, що й для валют: свіжіше перекриває старіше, а способи
    # без прийменника беруться лише з останнього повідомлення, де вони є.
    # Інакше «нал» із позаминулої репліки чіплявся до нової суми.
    explicit_to = [(i, (m, b)) for i, m, b, d in methods if d == "to"]
    explicit_from = [(i, (m, b)) for i, m, b, d in methods if d == "from"]

    m_neutral_idx = max((i for i, _, _, d in methods if d is None), default=None)
    neutral: list[tuple[str, str]] = []
    for i, meth, bank, d in methods:
        if d is None and i == m_neutral_idx and (meth, bank) not in neutral:
            neutral.append((meth, bank))

    if (pick := _latest(explicit_to)) is not None:
        out.to_method, out.to_bank_hint = pick[0], pick[1] or None
    if (pick := _latest(explicit_from)) is not None:
        out.from_method, out.from_bank_hint = pick[0], pick[1] or None

    explicit_to_v = [v for _, v in explicit_to]
    explicit_from_v = [v for _, v in explicit_from]

    for meth, bank in neutral:
        if out.from_method == "UNKNOWN" and (meth, bank) not in explicit_to_v:
            out.from_method, out.from_bank_hint = meth, bank or None
            neutral_used = True
        elif out.to_method == "UNKNOWN" and (meth, bank) not in explicit_from_v:
            out.to_method, out.to_bank_hint = meth, bank or None
            neutral_used = True

    if amounts:
        # беремо суму з НАЙСВІЖІШОГО повідомлення, а не максимум по вікну.
        # Люди уточнюють себе: «не 12, а 15к» — і остання цифра правильна.
        last_idx = max(i for i, _ in amounts)
        in_last = [v for i, v in amounts if i == last_idx]
        out.from_amount = max(in_last)

    # міста: одне — просто city; два — маршрут переказу
    seen_c: list[str] = []
    for _, c in cities:
        if c not in seen_c:
            seen_c.append(c)
    if seen_c:
        out.city = seen_c[0]
    if len(seen_c) > 1:
        out.city_from, out.city_to = seen_c[0], seen_c[1]
        # Два міста раніше давали тип «Перевод». Такого типу в замовника
        # немає — він наш, вигаданий, — а вигаданий тип гірший за
        # порожній: порожній сапорт заповнить, а заповнений пропустить.

    # Напрямок під сумнівом лише тоді, коли в тексті НЕМАЄ ні назви операції,
    # ні жодного прийменника — тобто сторони склеїлись суто за порядком слів
    # («5000 наличка пионер»). Один прийменник уже задає напрямок однозначно:
    # «за моно» чи «на пионера» не залишають простору для тлумачення.
    both_sides = out.from_method != "UNKNOWN" and out.to_method != "UNKNOWN"
    has_preposition = bool(explicit_to or explicit_from)
    out.direction_certain = op_from_text or has_preposition or not both_sides

    out.intent = _intent([m.text for m in messages if m.text and not m.staff],
                         lex)
    _orient(out)
    _infer(out)
    _payoneer_sides(out, [m.text for m in messages if m.text and not m.staff])

    # якщо є сума й курс, а другої суми немає — рахуємо
    if out.from_amount and out.rate and out.to_amount is None and out.to_currency:
        out.to_amount = (out.from_amount * out.rate).quantize(Decimal("0.01"))

    # Розрахунок, написаний у чаті співробітником, — останнє слово.
    #
    # Він іде після всього іншого навмисно: усе вище — здогадки по
    # тексту, а це цифра від людини, яка відповідає за гроші. Тому вона
    # не доповнює здогадки, а замінює їх.
    if (found := calc.find_in(m.text for m in messages)) is not None:
        _apply_calc(out, found)

    # «Можно еще 5000 сюда?» + гаманець: сума без валюти належить тому
    # боку, де валюта відома (USDT з адреси), — клієнт хоче отримати її.
    if (has_wallet and out.from_amount is not None and not out.from_currency
            and out.to_currency and out.to_amount is None):
        out.to_amount, out.from_amount = out.from_amount, None

    out.confidence, out.signals = _confidence(out)
    out.unknown_terms = sorted(set(out.unknown_terms))
    return out


def _apply_calc(e: Extraction, found) -> None:
    """Перекласти розрахунок із чату в поля заявки.

    Розкладка сторін не довільна, вона повторює саму операцію: ліва
    частина — це те, що клієнт вніс (кількома платежами або одним), а
    результат після «=» — те, що ми віддаємо. У прикладі замовника
    `(40000+20000+20590)/40.5 = 1989.877` вісімдесят тисяч гривень —
    отримання, а 1989,877 долара — відправка.

    Валюти звідси не беруться: у формулі їх немає, а вгадувати за
    величиною числа означало б плутати гривню з єнами. Вони лишаються
    тими, що розпізнались із тексту.
    """
    e.raw_calc = found.raw
    if found.rate is not None:
        e.rate = found.rate
    if found.tariff is not None:
        e.tariff = found.tariff

    if found.kind == "sum":
        # Без ділення це просто підсумок кількох платежів, одна сторона.
        e.from_amount = found.result
        return

    # Результат після «=» це те, що ми віддаємо, і він є завжди.
    e.to_amount = found.result

    # Ліва частина стає сумою отримання тільки тоді, коли розбір певен,
    # що вона однорідна. У формулі «(30000+6000)/40.5+1000/0.97» ліворуч
    # гривні й USDT разом, і їхня арифметична сума не означає нічого:
    # краще лишити поле порожнім, ніж поставити в нього безглузде число.
    if found.total is not None:
        e.from_amount = found.total


# банківські методи в Україні означають гривню — це не здогадка, а факт
_UAH_METHODS = {"BANK_UAH", "CARD", "IBAN"}

# Валюти, за наявності яких IBAN уже не означає гривню.
_FOREIGN_FIAT = {"EUR", "USD", "GBP", "PLN", "CNY"}

# усе безготівкове — потрібно, щоб відрізнити обнал від поповнення
_ELECTRONIC = {
    "BANK_UAH", "CARD", "IBAN", "SWIFT",
    "USDT_TRC20", "USDT_ERC20", "USDT_BEP20", "BTC", "OTHER_CRYPTO",
    "PAYONEER", "WISE", "REVOLUT", "PAYPAL", "EXCHANGE_ACC",
}


# Що клієнт ОТРИМУЄ в операціях, де ми платимо назовні.
#
# «50к EUR найдется у вас?» — клієнт хоче отримати євро. Розпізнавач же
# ставить першу названу валюту в бік «клієнт платить», і картка
# показувала «50 000 EUR → ?»: ніби клієнт приносить нам євро. Сума та
# сама, напрямок протилежний — і оператор рахував би тариф не з того
# боку.
_RECEIVES = {
    "OUT_BANK": frozenset({"EUR", "USD"}),
    "OUT_CNY": frozenset({"CNY"}),
    "OUT_ZL": frozenset({"PLN"}),
}

# Чим клієнт платить, коли сам цього не назвав. Тільки для «Продажи БН»:
# її ланцюжок кроків побудований на USDT («USDT зашли»), тож це не
# здогадка, а умова операції. Для злотого такої умови немає, і там бік
# лишається порожнім — сапорт допише.
_PAYS_WITH = {"OUT_BANK": "USDT",
              # Оплата CNY: у всій переписці клієнт платить Payoneer у
              # доларах («отдаем пион»), курс Китай дає саме до долара.
              # Без цього картка питала «в какой валюте он платит» на
              # кожній заявці, хоча відповідь завжди одна.
              "OUT_CNY": "USD"}

# Способи, якими ми ВИПЛАЧУЄМО в цих операціях: переказ на рахунок.
_PAYOUT_METHODS = frozenset({"SWIFT", "IBAN"})


def _has_amount(e) -> bool:
    """Чи є в заявці хоч одна сума з валютою — з будь-якого боку."""
    return ((e.from_amount is not None and e.from_currency is not None)
            or (e.to_amount is not None and e.to_currency is not None))


def _orient(e: Extraction) -> None:
    """Поставити валюту, яку клієнт отримує, на бік «отримує»."""
    want = _RECEIVES.get(e.intent)
    if not want:
        return
    if e.from_currency in want and e.to_currency not in want:
        e.from_currency, e.to_currency = e.to_currency, e.from_currency
        e.from_amount, e.to_amount = e.to_amount, e.from_amount
        # Спосіб міняємо цілком, лише коли відомі обидва. Якщо відомий
        # один, то переказ на рахунок стосується того, що клієнт
        # отримує («12000 zł на счет», «30000 евро сепа»), а решта —
        # того, чим він платить («юань, отдаём пион»).
        if e.from_method != "UNKNOWN" and e.to_method != "UNKNOWN":
            e.from_method, e.to_method = e.to_method, e.from_method
        else:
            known = e.to_method if e.to_method != "UNKNOWN" else e.from_method
            if known in _PAYOUT_METHODS:
                e.from_method, e.to_method = "UNKNOWN", known
            else:
                e.from_method, e.to_method = known, "UNKNOWN"
    # «будет у вас 50000 долларов?» — валюта стала на бік «отримує», а
    # сума лишилась на боці «платить» без валюти. Сума належить тій
    # валюті, яку назвали поруч із нею, тож переносимо й її.
    if (e.to_currency in want and e.to_amount is None
            and e.from_amount is not None and e.from_currency is None):
        e.from_amount, e.to_amount = None, e.from_amount
    if e.to_currency in want and e.from_currency is None:
        e.from_currency = _PAYS_WITH.get(e.intent)


def _infer(e: Extraction) -> None:
    """Достроює те, що в чатах не проговорюють уголос.

    «12к зелені налом за моно» — ніхто не пише «за гривні на моно»,
    бо це очевидно з контексту. Для картки в базі це має бути явно.
    """
    # спосіб оплати визначає валюту сторони
    #
    # Окрім IBAN, коли поруч названо іншу валюту. «Банківські методи в
    # Україні означають гривню» — правда для моно, привату, картки. Але
    # IBAN буває литовський, словацький, німецький, і «отправить 5000 EUR
    # на IBAN» давало на картці EUR → UAH. Порожнє поле тут чесніше за
    # вигадку: сапорт його заповнить, а вигадане пропустить.
    foreign = {e.from_currency, e.to_currency} & _FOREIGN_FIAT
    if e.to_currency is None and e.to_method in _UAH_METHODS and not (
            e.to_method == "IBAN" and foreign):
        e.to_currency = "UAH"
    if e.from_currency is None and e.from_method in _UAH_METHODS and not (
            e.from_method == "IBAN" and foreign):
        e.from_currency = "UAH"

    # крипто-метод означає USDT
    if e.to_currency is None and e.to_method.startswith("USDT_"):
        e.to_currency = "USDT"
    if e.from_currency is None and e.from_method.startswith("USDT_"):
        e.from_currency = "USDT"

    # Тип операції визначаємо за комбінацією способів — так, як його
    # розуміє бізнес, а не за наявністю слова «обмін» у тексті.
    # Успадковані узагальнення теж переглядаємо: «поменять» дає EXCHANGE,
    # але для звіту замовника потрібен конкретний рядок 1С, а пара
    # способів оплати каже про операцію більше, ніж дієслово в тексті.
    #
    # Намір клієнта сильніший за окреме слово. «Подскажите, там 2 вчерашние
    # линки» давало тип від слова «линк», той не входив у список 1С, і
    # брама нижче обнуляла його в «не задан» — хоча вище в тому ж вікні
    # стояли адреса покупця, пошта й сума в доларах.
    if e.intent and e.intent in _CLIENT_OPS:
        e.operation_type = e.intent
    elif e.operation_type in _GENERIC_OPS:
        two_currencies = e.from_currency and e.to_currency and e.from_currency != e.to_currency
        two_methods = e.from_method != "UNKNOWN" and e.to_method != "UNKNOWN"

        # Коди 1С, а не власні узагальнення: тип із картки потім лягає
        # у звіт замовника, і будь-яке «майже те саме» довелося б
        # перекладати руками щомісяця.
        #
        # Це припущення, а не висновок — сапорт бачить тип на картці й
        # може переставити його зі списку. Тому тут дозволено помилятись
        # у бік найчастішого варіанту, і не дозволено вигадувати новий.
        pair = (e.from_method, e.to_method)
        guess = (e.intent or _OPERATION_BY_PAIR.get(pair)
                 or _op_fallback(e, two_currencies, two_methods))
        # Якщо коду 1С не вивели — лишаємо те, що дало слово в тексті.
        # Порожнє поле там, де раніше було хоч щось, виглядало б як регрес.
        if guess != "UNKNOWN" or e.operation_type == "UNKNOWN":
            e.operation_type = guess

    # Остання перевірка, і вона ж єдина, що має силу: класифікує операцію
    # тільки тип, і тип буває виключно той, який дав замовник. Усе інше —
    # успадковані узагальнення на кшталт «Обмен» — прирівнюється до
    # «не задан», щоб сапорт обрав рядок зі списку 1С сам.
    #
    # Брама стоїть тут, а не в кожному місці, де тип проставляється:
    # місць таких кілька, і рано чи пізно з'явиться ще одне.
    if e.operation_type not in _CLIENT_OPS:
        e.operation_type = "UNKNOWN"


# Пара «звідки → куди» → код 1С. Складено за списком замовника
# (docs/12_OPERATION_TYPES.md): «Прием» — гроші заходять до нас,
# «Продажа» — виходять від нас.
_GENERIC_OPS = frozenset({"UNKNOWN", "EXCHANGE", "CASHOUT",
                          "TRANSFER", "DEPOSIT", "WITHDRAW"})

# Коди зі списку замовника — і більше нічого. Береться з того самого
# переліку, що малює кнопки вибору: два списки розійшлись би, і бот
# проставляв би тип, якого сапорт не бачить у меню.
_CLIENT_OPS = frozenset(op.value for op in OPERATION_CHOICES)

_OPERATION_BY_PAIR = {
    ("PAYONEER", "CASH"): "IN_PAYONEER_CASH",
    ("PAYONEER", "UNKNOWN"): "IN_PAYONEER",
    ("PAYPAL", "CASH"): "IN_PAYPAL",
    ("PAYPAL", "UNKNOWN"): "IN_PAYPAL",
    ("BANK_UAH", "CASH"): "IN_BANK_CASH",
    ("IBAN", "CASH"): "IN_BANK_CASH",
    ("SWIFT", "CASH"): "IN_BANK_CASH",
    ("BANK_UAH", "UNKNOWN"): "IN_BANK",
    ("IBAN", "UNKNOWN"): "IN_BANK",
    ("SWIFT", "UNKNOWN"): "IN_BANK",
    ("USDT_TRC20", "CASH"): "IN_USDT_CASH",
    ("USDT_ERC20", "CASH"): "IN_USDT_CASH",
    ("USDT_BEP20", "CASH"): "IN_USDT_CASH",
    ("CASH", "CASH"): "IN_CASH_CASH",
    # у зворотний бік — продаж
    ("CASH", "PAYONEER"): "OUT_PAYONEER",
    ("UNKNOWN", "PAYONEER"): "OUT_PAYONEER",
    ("CASH", "USDT_TRC20"): "OUT_CASH_USDT",
    ("CASH", "USDT_ERC20"): "OUT_CASH_USDT",
    ("CASH", "USDT_BEP20"): "OUT_CASH_USDT",
    ("CASH", "BANK_UAH"): "OUT_BANK",
    ("CASH", "IBAN"): "OUT_BANK",
    ("CASH", "SWIFT"): "OUT_BANK",
    ("UNKNOWN", "BANK_UAH"): "OUT_BANK",
    # Тезер проти банківського переказу — найчастіша пара в переписці з
    # OTC, і її тут не було зовсім: «Продажа БН» описувалась лише як
    # готівка → банк. Хто віддає тезер, той купує в нас переказ.
    ("USDT_TRC20", "SWIFT"): "OUT_BANK",
    ("USDT_TRC20", "IBAN"): "OUT_BANK",
    ("USDT_ERC20", "SWIFT"): "OUT_BANK",
    ("USDT_ERC20", "IBAN"): "OUT_BANK",
    ("SWIFT", "USDT_TRC20"): "IN_BANK",
    ("IBAN", "USDT_TRC20"): "IN_BANK",
    ("SWIFT", "USDT_ERC20"): "IN_BANK",
    ("IBAN", "USDT_ERC20"): "IN_BANK",
}


# ── Намір клієнта ────────────────────────────────────────────────────
#
# Пара «звідки → куди» добре працює, коли клієнт пише повним реченням.
# Справжні запити в переписці — це стиснений жаргон, і пара в них або
# порожня, або оманлива:
#
#   «5375 rmb | отдаем пион»          — пара каже «Прием Payoneer», а це
#                                       оплата в юанях, пион — лише засіб;
#   «есть 5к EUR?»  «50 евро надо»    — жодного способу оплати;
#   «Куди наступний?»                 — взагалі жодного слова про гроші.
#
# На вісімдесяти одному справжньому запиті тип правильно визначався у
# двох. Тому тут правила за тим, що клієнт хоче ОТРИМАТИ, і кожне взяте
# з живої фрази. Порядок — від найоднозначнішого.
#
# Це припущення, як і все виведення типу: сапорт бачить тип на картці й
# може його змінити. Але припущення має бути правильним частіше, ніж ні.

# Наші компанії так, як їх пишуть клієнти. Короткі коди DA, BLN, OBS сюди
# свідомо не входять: «da» в чаті — це «так», а не ORBITAL.
_OUR_COMPANY = re.compile(
    r"(?<![\w])(kr|nwd|arc|solaris|vertex|meridian|meridian|obsidian|"
    r"LUMEN|northwind|orbital|brightline)(?![\w])",
    re.IGNORECASE)

# «Куди наступний?» — клієнт питає, куди слати наступний переказ.
_NEXT_PAYMENT = re.compile(
    r"(?<![\w])(куди|куда)\s+(наступн|следующ|некст|дальше|далі)",
    re.IGNORECASE)

# Клієнт просить наші реквізити, щоб заплатити: «дайте реки», «скиньте
# инвойс», «куда слать оплату?», «реквизиты?». Це прийом переказу.
_REQ_ASK = re.compile(
    r"(?<![\w])(дайте|дасте|скиньте|скинете|киньте|пришлите|надішліть|"
    r"нужны|нужен|потрібні|треба)\s+(\w+\s+)?"
    r"(реквизит\w*|реки|рекв\w*|инвойс\w*|інвойс\w*|счет\w*|рахун\w*)"
    r"|(?<![\w])(куда|куди)\s+(слать|отправлять|платить|слати|відправляти|"
    r"платити|кидать|кидати|скидывать|переводить)"
    r"|(?<![\w])(реквизит\w*|реки|реквізит\w*)\s*\?",
    re.IGNORECASE)

# Потреба у валюті без жодного слова про спосіб: «50 евро надо»,
# «есть потребность в долларе».
_NEED = re.compile(
    r"(?<![\w])(надо|нужно|нужен|нужна|нужны|потребност\w*|треба|потрібно)"
    r"(?![\w])", re.IGNORECASE)

# Питання про наявність: «есть 5к EUR?», «доллар есть у вас?».
#
# «Есть» стоїть саме перед валютою, а не будь-де поруч. Спершу тут був
# будь-який знак питання — і «сегодня сможете закрыть?» поруч із «+5 036
# USD есть» давало продаж переказу. А «USD есть» означає «прийшло», це
# підтвердження зарахування, не запит.
_FIAT_WORD = r"(eur|usd|евро|евр|євро|доллар\w*|долар\w*|бакс\w*)"
#
# І обовʼязково питання. «Есть 1171 евро» без знака питання — це «у мене
# є», клієнт сам віддає євро; читати це як «у вас є?» означало
# переплутати напрямок операції. Різниця в одному знаку.
#
# Дієслова — ті, якими питають у переписці: «есть», «найдется», «будет»
# («50к EUR будет у вас?» — на показі замовнику саме ця фраза лишилась
# без типу), «имеется», українські «є», «буде», «знайдеться», «маєте».
_HAVE_VERB = (r"(есть|є|найд\w*|знайд\w*|будет|будут|буде|будуть|"
              r"имеется|имеются|маєте|имеете)")
_HAVE = re.compile(
    r"(?<![\w])" + _HAVE_VERB + r"(?![\w])[^\n]{0,25}?" + _FIAT_WORD
    + r"[^\n]*\?"
    + r"|" + _FIAT_WORD + r"[^\n]{0,15}?(?<![\w])" + _HAVE_VERB
    + r"(?![\w])[^\n]{0,10}\?"
    + r"|" + _FIAT_WORD + r"[^\n]{0,15}?(?<![\w])(есть|є)\s+у\s+вас"
    # «у вас 50к EUR?», «в вас є 20к євро?» — питання з «у вас» без дієслова.
    + r"|(?<![\w])[ув]\s+вас(?![\w])[^\n]{0,25}?" + _FIAT_WORD + r"[^\n]*\?",
    re.IGNORECASE)

# «Забрать у Виктории 3900000 и выдать в Варшаве» — готівка з рук у
# руки між містами.
_TAKE = re.compile(r"(?<![\w])(забрать|забрати|заберите|заберіть)(?![\w])",
                   re.IGNORECASE)
_GIVE = re.compile(r"(?<![\w])(выдать|видати|выдайте|видайте)(?![\w])",
                   re.IGNORECASE)

# Payoneer із дієсловом. «Принять/пополнить пион» — клієнт отримує на
# свій Payoneer, тобто ми поповнюємо. «Отдаем/даю пион» — клієнт віддає.
_PION = r"(пион\w*|піонер\w*|пейон\w*|payoneer|пеон\w*)"
_PION_OUT = re.compile(
    r"(?<![\w])(принять|прийнять|примем|приймемо|прийняти|пополнить|пополнение|"
    r"поповнити|поповнення|сменять)(?![\w])[^\n]{0,20}" + _PION,
    re.IGNORECASE)
_PION_IN = re.compile(
    r"(?<![\w])(отдаем|отдаём|отдам|отдаю|даю|дам|віддаємо|віддам)(?![\w])"
    r"[^\n]{0,20}" + _PION, re.IGNORECASE)

_PION_YOU_TAKE = re.compile(
    r"(?i)(?<![\w])(можете|сможете|зможете|примете|приймете|примите|прийміть|"
    r"принимаете|приймаєте)(?![\w])[^\n]{0,40}" + _PION
    + r"|" + _PION + r"[^\n]{0,40}(?<![\w])(можете|сможете|зможете|примете|"
    r"приймете|принимаете)(?![\w])")
_PION_I_SEND = re.compile(
    r"(?i)(?<![\w])(скину|скинем|скинемо|отправлю|отправим|відправлю|"
    r"переведу|переведем|переведу|закину|закинем|оплачу|оплатим)(?![\w])"
    r"[^\n]{0,15}(?:на|в|с|з)\s+" + _PION)


def _payoneer_sides(e: "Extraction", texts: list[str]) -> None:
    """Payoneer — завжди долари, з одного боку; USDT — з другого.

    «отдаем пион 5000, нужны usdt» давало USDT на боці «платить» і губило
    суму, «приймете пейоннер 3000?» — суму без валюти. Тут сторони
    ставляться за самою операцією, а не за порядком слів.
    """
    if e.operation_type == "IN_PAYONEER_CASH":
        # Payoneer → готівка: платить клієнт доларами Payoneer.
        if e.from_currency is None:
            e.from_currency = "USD"
        if e.from_method in (None, "UNKNOWN"):
            e.from_method = "PAYONEER"
        return
    if e.operation_type not in ("IN_PAYONEER", "OUT_PAYONEER"):
        return
    nums = [a for t in texts for a in pt.find_amounts(_no_zip(t))]
    # Сума Payoneer: та, що вже біля USD/без валюти, інакше перше число.
    pion_amount = None
    for amt, cur in ((e.from_amount, e.from_currency), (e.to_amount, e.to_currency)):
        if amt is not None and cur in (None, "USD"):
            pion_amount = amt
            break
    if pion_amount is None and nums:
        first = nums[0]
        pion_amount = getattr(first, "value", first)
    usdt_amount = next((amt for amt, cur in ((e.from_amount, e.from_currency),
                                             (e.to_amount, e.to_currency))
                        if cur == "USDT" and amt is not None
                        and amt != pion_amount), None)
    if e.operation_type == "IN_PAYONEER":
        e.from_amount, e.from_currency, e.from_method = pion_amount, "USD", "PAYONEER"
        e.to_amount, e.to_currency = usdt_amount, "USDT"
        if e.to_method == "PAYONEER":
            e.to_method = "UNKNOWN"
    else:
        e.to_amount, e.to_currency, e.to_method = pion_amount, "USD", "PAYONEER"
        e.from_amount, e.from_currency = usdt_amount, "USDT"
        if e.from_method == "PAYONEER":
            e.from_method = "UNKNOWN"


# Дані платника PayPal: пошта й американська адреса зі штатом та
# індексом. Так клієнт присилає кожен платіж — блоком, без жодного слова
# про те, що це PayPal.
#
# Адресу пишуть трьома способами, і всі три є в переписці:
# «Springfield OH 44100», «Riverton | PA | 19000» і полями
# «State: NJ / ZIP: 07103».
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
#
# Код штату — тільки великими літерами. Без цього «to 50000» чи «us 15000»
# читались би як адреса, і будь-яка сума латиницею ставала б PayPal.
_US_ADDRESS = re.compile(
    r"(?<![\w])[A-Z]{2}[ \t|,]{1,4}\d{5}(?![\w])"
    r"|(?<![\w])(?i:zip)\s*:?\s*\d{5}(?![\w])")
# Поруч з адресою покупця клієнт завжди дає ще щось про нього: пошту,
# телефон або суму в доларах. Сама адреса без цього — може бути чим
# завгодно, хоч реквізитами компанії.
_PHONE = re.compile(r"(?<![\w])\+?1?[\s(.-]*\d{3}[\s).-]*\d{3}[\s.-]*\d{4}(?![\w])")
_WIRE = re.compile(r"(?i)\b(routing|aba|account\s+(number|no)|bank\s+(name|address)|beneficiary)\b")
_DOLLARS = re.compile(r"\d\s*\$|\$\s*\d")


# Відмова, а не запит: «как будет потребность в пионере — вернусь»,
# «на сегодня нет потребности», «пока нет, спасибо». Без жодної цифри —
# це ввічлива відповідь, і заявкою вона ставати не має: такі зайві заявки
# потім висіли в сапорта й плутали.
_DECLINE = re.compile(
    r"(?i)(вернусь|вернемся|вернёмся|повернусь|повернемось|нет потребност\w*|"
    r"немає потреби|нет необходимост\w*|пока нет|поки ні|поки немає|"
    r"не нужн\w*|не треба|не надо|не актуальн\w*|нет,?\s*спасибо|"
    r"сегодня нет|сьогодні ні|отбой|отменяем|скасовуємо)")


def is_decline(text: str) -> bool:
    return bool(_DECLINE.search(text or "")) and not re.search(r"\d", text or "")


def _intent(texts: list[str], lex: "Lexicon") -> str:
    """Тип операції за тим, що клієнт хоче отримати. Порожньо — не ясно."""
    texts = [t for t in texts if not is_decline(t)]
    if not texts:
        return ""
    text = "\n".join(texts)
    hits = lex.match(text)
    cur = {h.maps_to for h in hits if h.category == "CURRENCY"}
    meth = {h.maps_to for h in hits if h.category == "METHOD"}

    # Валюта, у якій платимо назовні, — найсильніший сигнал. «Отдаем
    # пион» поруч — це лише засіб оплати, тип від нього не залежить.
    if "CNY" in cur:
        return "OUT_CNY"
    if "PLN" in cur:
        return "OUT_ZL"

    if _TAKE.search(text) and _GIVE.search(text):
        return "IN_CASH_CASH"

    # Банківські реквізити теж містять американську адресу — банку
    # («111 Wall Street New York, NY 10043»). Тоді це переказ, а не
    # покупець PayPal.
    wire = bool(meth & {"SWIFT", "IBAN"}) or bool(_WIRE.search(text))
    if not wire and _US_ADDRESS.search(text) and (
            _EMAIL.search(text) or _PHONE.search(text) or _DOLLARS.search(text)):
        return "IN_PAYPAL"

    if _NEXT_PAYMENT.search(text) or _REQ_ASK.search(text):
        return "IN_BANK_CASH" if "CASH" in meth else "IN_BANK"

    # Сторони: що клієнт віддає і що хоче отримати (див. sides.py). По
    # одному повідомленню, від найсвіжішого: у вікні за день «нужны» з
    # однієї репліки й «usdt» з іншої не мають складатись у заявку.
    from fxcore.extraction import sides
    # Payoneer, де напрямок каже дієслово, а не прийменник: «сможете
    # принять … пионера» — просять НАС прийняти, тобто клієнт віддає;
    # «скину на пионер» — клієнт платить сам. Без цього обидва ставали
    # «Пополнением Payoneer», тобто навпаки.
    if _PION_YOU_TAKE.search(text) or _PION_I_SEND.search(text):
        return "IN_PAYONEER"

    for one in reversed(texts):
        if (found := sides.classify(one)):
            return found

    if _PION_OUT.search(text):
        return "OUT_PAYONEER"
    if _PION_IN.search(text):
        return "IN_PAYONEER"

    fiat = bool(cur & {"EUR", "USD"})
    bank = bool(meth & {"SWIFT", "IBAN"})
    uah_side = "UAH" in cur or bool(meth & {"CARD", "BANK_UAH"})

    # Наша компанія поруч із євро, доларом чи переказом — клієнт обирає,
    # з якої компанії ми йому платимо.
    if _OUR_COMPANY.search(text) and (fiat or bank) and not uah_side:
        return "OUT_BANK"

    # «50 евро надо», «есть потребность в долларе», «есть 5к EUR?» —
    # клієнт хоче отримати валюту переказом.
    #
    # Перевіряємо кожне повідомлення окремо, а не вікно цілком. У вікні
    # за день «нужно» з однієї репліки й «USD» з іншої складались у запит,
    # якого ніхто не робив. Готівку й гривню в тому ж повідомленні
    # виключаємо: «надо 5000 долларов наличными» — це вже не продаж
    # переказу.
    for one in texts:
        own = lex.match(one)
        c1 = {h.maps_to for h in own if h.category == "CURRENCY"}
        m1 = {h.maps_to for h in own if h.category == "METHOD"}
        if not c1 & {"EUR", "USD"}:
            continue
        if "UAH" in c1 or m1 & {"CARD", "BANK_UAH", "CASH"}:
            continue
        if _NEED.search(one) or _HAVE.search(one):
            return "OUT_BANK"

    return ""


def _op_fallback(e: Extraction, two_currencies: bool, two_methods: bool) -> str:
    """Коли пара способів нічого не каже — дивимось на валюту.

    Гривня майже завжди означає внутрішній платіж, і в 1С для нього є
    окремі рядки. Якщо й це не спрацювало, лишаємо UNKNOWN: порожнє поле
    чесніше за вигадку, бо порожнє сапорт заповнить, а вигадане пропустить.
    """
    if e.to_currency == "UAH" and e.from_currency != "UAH":
        return "OUT_UAH"
    if e.from_currency == "UAH" and e.to_currency != "UAH" and two_methods:
        return "IN_UAH"
    if e.to_currency == "CNY":
        return "OUT_CNY"
    if e.to_currency == "PLN":
        return "OUT_ZL"
    return "UNKNOWN"


# службові слова — у чергу на поповнення словника не потрапляють,
# інакше список кандидатів забивається займенниками й прийменниками
STOPWORDS = frozenset("""
мне мені меня тебе тебя його ії нам вам это этот эта эти цей ця ції
нужно надо треба хочу буду может можно можу маю
для про при над под без через после после перед между між після
что чтобы щоб который какой який яка яке які кто хто где де куда куди
когда коли там тут вот ось так как як если якщо или або тоже також
себе собі кого кому чем чим тем тим все всё усе весь вся
""".split())


def _unknown(text: str, hits: list[Term], lex: Lexicon) -> list[str]:
    """Слова, яких немає в словнику — кандидати на поповнення."""
    known = {norm(h.term) for h in hits}
    out = []
    for raw in _WORD_SPLIT.split(norm(text)):
        w = raw.strip(".").strip("'")
        if len(w) < 3 or w.isdigit() or w in known or w in STOPWORDS:
            continue
        if w in lex._by_word:
            continue
        if any(ch.isdigit() for ch in w):
            continue
        out.append(w)
    return out


def _confidence(e: Extraction) -> tuple[float, list[str]]:
    """Впевненість = повнота набору. Ніяких здогадок, лише перелік фактів."""
    score = 0.0
    signals: list[str] = []

    if e.from_currency:
        score += 0.20; signals.append("FROM_CURRENCY")
    if e.to_currency:
        score += 0.20; signals.append("TO_CURRENCY")
    if e.from_amount or e.to_amount:
        # Сума з будь-якого боку: «50к EUR найдется?» називає, скільки
        # клієнт хоче отримати, і це така сама заявка, як «отдам 50к».
        score += 0.25; signals.append("AMOUNT")
    if e.rate:
        score += 0.15; signals.append("RATE")
    if e.from_method != "UNKNOWN":
        score += 0.10; signals.append("FROM_METHOD")
    if e.to_method != "UNKNOWN":
        score += 0.05; signals.append("TO_METHOD")
    if e.city:
        score += 0.05; signals.append("CITY")
    if e.operation_type != "UNKNOWN":
        score += 0.05; signals.append("OPERATION")
    if e.requisites:
        score += 0.05; signals.append("REQUISITES")

    # Запит на реквізити цифр не містить у принципі, тому за шкалою повноти
    # він завжди отримає нуль. Але як заявка він однозначний: у переписці
    # це початок кожного циклу. Даємо фіксовану впевненість — достатню,
    # щоб задача створилась, і не більшу, бо деталей у ній справді немає.
    if e.new_request:
        score = max(score, 0.35)
        signals.append("NEW_REQUEST")

    # без суми або без жодної валюти це не угода, хоч би скільки решти зібралось
    #
    # Сума може стояти й на боці «отримує»: «50к EUR найдется?» — клієнт
    # називає, скільки хоче отримати, а скільки заплатить, порахує тариф.
    if not _has_amount(e):
        score = min(score, 0.55)
        signals.append("INCOMPLETE")

    return round(min(1.0, score), 3), signals
