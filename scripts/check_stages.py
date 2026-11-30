#!/usr/bin/env python3
"""Чи узгоджені етапи задачі між кодом і базою.

Етап живе у трьох місцях одразу: у типі DealStatus, у частковому індексі
«одна відкрита задача на гілку» й у констрейнті ck_closed_consistency.
Розбіжність між ними не падає й не логується — вона проявляється як
друга відкрита заявка в тому самому чаті або як відмова вставки на
рівному місці, причому через тижні після правки.

Тому перевіряємо механічно: списки в міграції мають збігатися зі
списками в типі, кожен етап мусить мати підпис і значок, а кроки дошок —
вести в етапи, які існують.

Запуск: python3 scripts/check_stages.py
"""

from __future__ import annotations

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent

ok = True


def want(label: str, got, exp) -> None:
    global ok
    good = got == exp
    ok = ok and good
    print(("✓ " if good else "✗ ") + label)
    if not good:
        print("   отримано:", got, "\n   очікували:", exp)


def load(path: pathlib.Path, name: str) -> dict:
    """Виконати модуль без його залежностей.

    StrEnum з'явився в Python 3.11, а перевірка має працювати всюди, де
    є інтерпретатор: інакше нею просто не користуватимуться.
    """
    src = path.read_text()
    src = src.replace(
        "from enum import StrEnum",
        "from enum import Enum\n\n\nclass StrEnum(str, Enum):\n    pass\n")
    # Міграція тягне alembic, якого в перевірці немає й не має бути: нас
    # цікавлять списки етапів у ній, а не вміння ходити в базу.
    src = src.replace("from alembic import op", "op = None")
    ns: dict = {"__name__": name}
    exec(compile(src, str(path), "exec"), ns)
    return ns


enums = load(ROOT / "packages/fxcore/enums.py", "enums")
mig = load(ROOT / "migrations/versions/034_paid_stage.py", "mig")

D = enums["DealStatus"]
open_now = tuple(s.value for s in D.open_statuses())
terminal_now = tuple(s.value for s in D.terminal())

# Порівнюємо наборами: у SQL це списки для IN, порядок там нічого не
# означає, а вимагати його означало б ламати перевірку на перестановці.
want("відкриті етапи в міграції збігаються з типом",
     set(mig["OPEN"]), set(open_now))
want("закриті етапи в міграції збігаються з типом",
     set(mig["TERMINAL"]), set(terminal_now))
want("«Оплачено» — відкритий етап", "PAID" in open_now, True)
want("«Оплачено» — не закритий", "PAID" in terminal_now, False)

want("кожен етап має повний підпис",
     [s.value for s in D if s not in enums["STATUS_LABEL"]], [])
want("кожен етап має короткий підпис",
     [s.value for s in D if s not in enums["STATUS_SHORT"]], [])
want("кожен етап має значок",
     [s.value for s in D if s not in enums["STATUS_ICON"]], [])

want("сапорт закриває заявку прямо з «Оплачено»",
     enums["next_stage"]("SUPPORT", D.PAID), ("✅ Подтвердить и закрыть", D.DONE))
want("оператору з «Оплачено» робити більше нічого",
     enums["next_stage"]("OPERATOR", D.PAID), None)

for board in ("SUPPORT", "OPERATOR"):
    table = enums["SUPPORT_NEXT"] if board == "SUPPORT" else enums["OPERATOR_NEXT"]
    want(f"кроки дошки {board} ведуть у наявні етапи",
         [t[1].value for t in table.values() if t[1] not in list(D)], [])

print("\nПІДСУМОК:", "усе зійшлося" if ok else "Є РОЗБІЖНОСТІ")
sys.exit(0 if ok else 1)
