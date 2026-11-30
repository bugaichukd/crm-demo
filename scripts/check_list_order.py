#!/usr/bin/env python3
"""Чи видно в списку свіжі заявки.

Помилка, через яку зʼявилось: список сортувався найстарішими вперед і
обрізався на шістдесяти. У замовника чотири сотні відкритих заявок —
вересневі заповнювали список цілком, і все, що створювалось після, не
було видно взагалі. Збоку це читалось як «бот перестав помічати нові
заявки», хоча він їх створював.

Перевіряємо напрямок сортування в запиті. Поведінку списку без бази не
відтворити, але саме напрямок і був помилкою.

Запуск: python3 scripts/check_list_order.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
src = (ROOT / "packages/fxcore/repositories/deal.py").read_text(encoding="utf-8")
ok = True


def want(label: str, got, exp) -> None:
    global ok
    good = got == exp
    ok = ok and good
    print(("✓ " if good else "✗ ") + label)
    if not good:
        print("   отримано:", got, "\n   очікували:", exp)


body = src.split("async def list_active")[1].split("async def ")[0]
want("список відкритих — найсвіжіші зверху",
     "order_by(Deal.priority.desc(), Deal.id.desc())" in body, True)
want("найстаріші вперед більше не вживаються",
     "Deal.id.asc()" in body, False)

# Номер заявки як рядок упорядковується неправильно: «010926» стало б
# раніше за «260826». Це вже було враховано, і має лишитись так.
want("сортування не по тексту номера",
     bool(re.search(r"order_by\([^)]*public_no", body)), False)

want("стеля списку названа в підказці",
     "самых свежих заявок" in
     (ROOT / "services/bot/desk.py").read_text(encoding="utf-8"), True)

# ── Рядок списку (20.11): короткий номер, коментар, значок справа ──
desk_src = (ROOT / "services/bot/desk.py").read_text(encoding="utf-8")
ns: dict = {"re": re}
exec(desk_src.split("def short_no")[0][:0] + "def short_no"
     + desk_src.split("def short_no")[1].split("\n\n\n")[0], ns)
want("номер «061126-03» → «06-03»", ns["short_no"]("061126-03"), "06-03")
want("незвичний номер лишається як є", ns["short_no"]("X-1"), "X-1")
lab = desk_src.split("def _label(")[1].split("\n\n\n")[0]
want("значок статусу стоїть після слова", "{word} {_status_icon(deal)}" in lab, True)
want("коментар додається в кінець рядка", '| {note}' in lab, True)
want("коментар береться лише людський (:H)",
     "deal_repo.HUMAN" in desk_src.split("async def last_notes")[1].split("\n\n\n")[0], True)
want("оператор — 🧑‍💻", "🧑‍💻" in desk_src and "👨‍💻" not in desk_src, True)

print("\nПІДСУМОК:", "усе зійшлося" if ok else "Є РОЗБІЖНОСТІ")
sys.exit(0 if ok else 1)
