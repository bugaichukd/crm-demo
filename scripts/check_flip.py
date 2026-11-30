#!/usr/bin/env python3
"""Чи повний обмін сторін заявки.

«🔄 Поменять местами» має переставити все, що описує напрямок: суми,
валюти, способи, міста. І — головне — замкнути переставлене.

Помилка, через яку зʼявилось: обмін міняв значення, але лишав їх
«розпізнаними». Резолвер рахує суму отримання з курсу, щойно вона не
замкнена, тож обмін скасовувався сам собою з наступним повідомленням у
чаті. Людина бачила: переставив — а через хвилину знову як було.

Запуск: python3 scripts/check_flip.py
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "packages/fxcore/repositories/deal.py"
src = SRC.read_text(encoding="utf-8")
body = src.split("async def flip_direction")[1].split("\nasync def ")[0]

ok = True


def want(label: str, got, exp) -> None:
    global ok
    good = got == exp
    ok = ok and good
    print(("✓ " if good else "✗ ") + label)
    if not good:
        print("   отримано:", got, "\n   очікували:", exp)


PAIRS = [("from_currency", "to_currency"), ("from_amount", "to_amount"),
         ("from_method", "to_method"), ("city_from", "city_to"),
         ("from_bank_hint", "to_bank_hint")]
for a, b in PAIRS:
    want(f"міняються місцями: {a} ↔ {b}",
         f"(deal.{a}, deal.{b}) = (deal.{b}, deal.{a})" in body, True)

# Замки — друга половина справи, і саме її бракувало.
tree = ast.parse(src)
fn = next(n for n in ast.walk(tree)
          if isinstance(n, ast.AsyncFunctionDef) and n.name == "flip_direction")
locked = set()
for node in ast.walk(fn):
    if isinstance(node, (ast.For,)):
        for sub in ast.walk(node.iter):
            if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                locked.add(sub.value)

for field in ("from_currency", "to_currency", "from_amount", "to_amount"):
    want(f"замикається після обміну: {field}", field in locked, True)

want("сума отримання замкнена — інакше резолвер її перерахує",
     "to_amount" in locked, True)
want("напрямок позначається підтвердженим",
     '"direction_certain": True' in body, True)

# ── і те, на чому я вже спіткнувся ──
#
# actor_id у deal_field_sources — зовнішній ключ на внутрішню таблицю
# users, а не Telegram-id. Телеграмний проходить перевірку типів і падає
# вже в базі: ламається не рядок, а вся дія.
for name in ("services/bot/handlers/callbacks.py",
             "services/bot/handlers/prompts.py",
             "services/bot/handlers/private.py"):
    text = (ROOT / name).read_text(encoding="utf-8")
    for call in ("flip_direction(", "set_field("):
        head = text.split(call)
        for piece in head[1:]:
            chunk = piece[:240]
            want(f"{name}: {call[:-1]} без Telegram-id",
                 "from_user.id" in chunk, False)

print("\nПІДСУМОК:", "усе зійшлося" if ok else "Є РОЗБІЖНОСТІ")
sys.exit(0 if ok else 1)
