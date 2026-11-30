#!/usr/bin/env python3
"""Чи не ламає привʼязка повідомлень обробку заявки.

Помилка, через яку зʼявилось: розпізнавач віддав список, у якому те саме
повідомлення стояло двічі — воно й підказало суму, і стало приводом для
аналізу. Дві однакові пари в одній вставці порушують первинний ключ, і
падає не рядок, а вся обробка вікна: заявка не оновлюється, картка не
зʼявляється, у лог іде трейс.

Перевіряємо саме відбір — єдину частину, яку видно без бази.

Запуск: python3 scripts/check_links.py
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "packages/fxcore/repositories/deal.py"

# Беремо саму функцію з файла, не тягнучи sqlalchemy: вона чиста й
# самодостатня, а решта модуля вимагала б бази й драйвера.
tree = ast.parse(SRC.read_text(encoding="utf-8"))
node = next(n for n in tree.body
            if isinstance(n, ast.FunctionDef) and n.name == "fresh_ids")
ns: dict = {}
exec(compile(ast.Module(body=[node], type_ignores=[]), str(SRC), "exec"), ns)
fresh_ids = ns["fresh_ids"]

ok = True


def want(label: str, got, exp) -> None:
    global ok
    good = got == exp
    ok = ok and good
    print(("✓ " if good else "✗ ") + label)
    if not good:
        print("   отримано:", got, "\n   очікували:", exp)


want("повтор усередині списку відкидається",
     fresh_ids([9268, 9268, 9295], set()), [9268, 9295])
want("уже привʼязане не вставляється вдруге",
     fresh_ids([9268, 9295], {9268}), [9295])
want("порядок зберігається",
     fresh_ids([9330, 9268, 9295], set()), [9330, 9268, 9295])
want("порожній список", fresh_ids([], set()), [])
want("усе вже привʼязане", fresh_ids([1, 1, 2], {1, 2}), [])
want("той самий випадок із логу",
     fresh_ids([9268, 9268, 9295, 9296, 9328, 9330], set()),
     [9268, 9295, 9296, 9328, 9330])

# І друга половина захисту: база має пробачати гонку.
want("вставка з ON CONFLICT DO NOTHING",
     "on_conflict_do_nothing" in SRC.read_text(encoding="utf-8"), True)

print("\nПІДСУМОК:", "усе зійшлося" if ok else "Є РОЗБІЖНОСТІ")
sys.exit(0 if ok else 1)
