"""Розрахунок, який співробітник пише прямо в чаті.

У цьому бізнесі остаточну цифру рахують не в голові й не в CRM, а в
самому чаті, калькулятором, якого викликають через @нік прямо в рядку
введення. Виглядає це так:

    (40000+20000+20590)/40.5 = 1989.877
    561000/43.3 = 12956.12
    65472.56/0.9945 = 65834.651
    115873.605+65834.651+68164.907 = 249873.163
    (30000+6000)/40.5+1000/0.97 = 1919.817

Це найнадійніше джерело чисел, яке в нас узагалі є, і причина проста:
його написала людина, яка відповідає за гроші, а не розпізнавач, який
вгадував по тексту. Тому розрахунок має пріоритет над усім, що бот
витягнув із розмови.

**Чому тут повноцінний обчислювач, а не регулярка.** Перша версія читала
рівно одну форму: сума в дужках, ділення на одне число, знак рівності.
На п'ятому прикладі вище вона мовчки не спрацювала, і картка лишилась із
числами, які розпізнавач вигадав із сусіднього тексту. Формула з двома
доданками, кожен зі своїм дільником, у цьому бізнесі звичайна справа:
частину клієнт приносить гривнею за курсом, частину в USDT за
коефіцієнтом. Регулярка на кожну таку форму це нова регулярка, а
обчислювач на сорок рядків покриває їх усі одразу.

**Курс чи тариф.** Розрізняються дільником, і це не здогадка, а те, як
влаштована сама операція:

    /40.5     курс, бо гривня ділиться на курс і стає доларом
    /0.9945   тариф, бо валюта та сама, просто сума менша на 0,55%

Дільник біля одиниці валюту не міняє, він і є комісією. Тариф у
відсотках рахується як (1 − дільник) × 100: 0.9945 дає 0,55%, а 1.0055
дає −0,55%, тобто відсоток, який платимо ми, а не клієнт.

Межу проведено по 0.5–2.0. Курси нижче двох у цьому бізнесі не
трапляються (гривня, злотий, юань усі значно більші), а комісія більша
за половину суми не буває комісією.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, DivisionByZero, InvalidOperation

# Дільник, який ще вважається комісією, а не курсом.
COEFF_LOW = Decimal("0.5")
COEFF_HIGH = Decimal("2")

# Символи, з яких може складатись вираз. Усе інше обриває його ліву межу.
_ALLOWED = set("0123456789.,+-*/()%  ")

# Числа й дужки в самому виразі.
#
# Згруповане число («40 000») першим варіантом: інакше воно розпадається
# на «40» і «000», вираз перестає сходитись, і розрахунок мовчки не
# застосовується. Пробіл тут звичайний і нерозривний, у чатах бувають
# обидва.
_TOKEN = re.compile(r"\d{1,3}(?:[  ]\d{3})+(?:[.,]\d+)?"
                    r"|\d+(?:[.,]\d+)?|[+\-*/()%]")


@dataclass(frozen=True)
class Calc:
    """Розібраний розрахунок."""

    raw: str                       # як було написано
    result: Decimal                # число після «=»
    total: Decimal | None = None   # ліва частина, якщо вона однорідна
    rate: Decimal | None = None    # курс, якщо ділили на курс
    tariff: Decimal | None = None  # тариф у відсотках
    terms: int = 1                 # скільки доданків у виразі

    @property
    def kind(self) -> str:
        if self.rate is not None:
            return "rate"
        return "tariff" if self.tariff is not None else "sum"


def _num(raw: str) -> Decimal | None:
    try:
        return Decimal(raw.replace(" ", "").replace(" ", "").replace(",", "."))
    except (InvalidOperation, ValueError):
        return None


class _Eval:
    """Обчислювач виразу з чотирьох дій і дужок.

    Написаний руками, а не через `eval`: `eval` на тексті з чату це
    виконання чужого коду, і жодна перевірка «схоже на число» цього не
    виправдовує. Рекурсивний спуск на три правила коротший за таку
    перевірку й не має її ризиків.

    Побічно збирає те, заради чого все й затіяне: дільники та множники.
    Саме з них виводяться курс і тариф.
    """

    def __init__(self, tokens: list[str]) -> None:
        self.t = tokens
        self.i = 0
        self.divisors: list[Decimal] = []
        self.percents: list[Decimal] = []
        self.top_terms = 1     # скільки доданків на верхньому рівні
        self.base: Decimal | None = None   # значення до віднімання відсотка

    def peek(self) -> str | None:
        return self.t[self.i] if self.i < len(self.t) else None

    def expr(self, top: bool = False) -> Decimal:
        value = self.term()
        while (op := self.peek()) in ("+", "-"):
            self.i += 1
            right = self.term()

            # «…-2%» це не доданок, а комісія від усього, що ліворуч.
            # Саме так її й пишуть у чаті: спершу складають усі платежі,
            # потім одним рухом знімають відсоток. Без цієї гілки вираз
            # не розбирався зовсім, і на картку йшли числа з тексту
            # поруч: у заявці 040926-09 туди потрапило 540, один із
            # восьми доданків.
            if self.peek() == "%":
                self.i += 1
                self.base = value
                delta = value * right / 100
                value = value + delta if op == "+" else value - delta
                # Мінус зменшує суму, тобто відсоток платить клієнт, і
                # тариф додатний. Плюс навпаки.
                self.percents.append(-right if op == "+" else right)
                continue

            value = value + right if op == "+" else value - right
            if top:
                self.top_terms += 1
        return value

    def term(self) -> Decimal:
        value = self.factor()
        while (op := self.peek()) in ("*", "/"):
            self.i += 1
            right = self.factor()
            if op == "/":
                if right == 0:
                    raise DivisionByZero
                self.divisors.append(right)
                value = value / right
            else:
                self.divisors.append(1 / right if right else Decimal(1))
                value = value * right
        return value

    def factor(self) -> Decimal:
        tok = self.peek()
        if tok is None:
            raise InvalidOperation
        if tok == "(":
            self.i += 1
            value = self.expr()
            if self.peek() != ")":
                raise InvalidOperation
            self.i += 1
            return value
        if tok == "-":
            self.i += 1
            return -self.factor()
        value = _num(tok)
        if value is None:
            raise InvalidOperation
        self.i += 1
        return value


def _left_side(text: str, eq: int) -> str:
    """Текст виразу ліворуч від «=». Обрізається на першому чужому символі."""
    start = eq
    while start > 0 and text[start - 1] in _ALLOWED:
        start -= 1
    return text[start:eq].strip()


def find(text: str | None) -> Calc | None:
    """Останній розрахунок у тексті. None, якщо його там немає.

    Саме останній: у чаті перераховують по кілька разів, і чинним є те,
    чим закінчили, а не те, з чого почали.
    """
    if not text or "=" not in text:
        return None

    best: Calc | None = None
    for m in re.finditer(r"=\s*(\d[\d\s ]*(?:[.,]\d+)?)", text):
        result = _num(m.group(1))
        if result is None:
            continue

        body = _left_side(text, m.start())
        if not body or not any(ch.isdigit() for ch in body):
            continue

        tokens = _TOKEN.findall(body)
        if not tokens:
            continue

        parser = _Eval(tokens)
        try:
            value = parser.expr(top=True)
        except (InvalidOperation, DivisionByZero, IndexError, ValueError):
            continue
        if parser.i != len(tokens):
            continue          # хвіст не розібрався, отже це не наш вираз

        # Арифметика має сходитись. Це не педантизм: якщо наші числа між
        # собою не б'ються, значить ми прочитали не те, а мовчки взяти
        # таку суму на картку гірше, ніж не взяти нічого.
        if value == 0 or abs(value - result) / abs(value) > Decimal("0.01"):
            continue

        rate = next((d for d in parser.divisors if d > COEFF_HIGH), None)
        coeff = next((d for d in parser.divisors
                      if COEFF_LOW <= d <= COEFF_HIGH), None)
        tariff = (Decimal(1) - coeff) * 100 if coeff is not None else None
        if tariff is None and parser.percents:
            tariff = parser.percents[0]

        # Ліву частину беремо як суму отримання лише тоді, коли вона
        # однорідна: один доданок, тобто одна валюта. У виразі
        # «(30000+6000)/40.5+1000/0.97» ліворуч гривні й USDT разом, і
        # їхня арифметична сума не означає нічого.
        total = None
        if parser.base is not None and not parser.divisors:
            # Відсоток зняли з готової суми: та сума й є отриманням.
            total = parser.base
        elif not parser.divisors:
            # Чистий підсумок кількох платежів. Валюта одна, тому сума
            # ліворуч і є тим, що ми отримали, скільки б доданків не було.
            total = value
        elif parser.top_terms == 1 and len(parser.divisors) == 1:
            total = _Eval(tokens[:_first_div(tokens)]).expr()

        return_calc = Calc(raw=_snippet(text, body, m), result=result,
                           total=total, rate=rate, tariff=tariff,
                           terms=parser.top_terms)
        best = return_calc
    return best


def _first_div(tokens: list[str]) -> int:
    return tokens.index("/") if "/" in tokens else len(tokens)


def _snippet(text: str, body: str, m: re.Match) -> str:
    return f"{body} {text[m.start():m.end()].strip()}".strip()


def find_in(texts) -> Calc | None:
    """Останній розрахунок у кількох повідомленнях, у порядку читання."""
    found = None
    for text in texts:
        if (calc := find(text)) is not None:
            found = calc
    return found
