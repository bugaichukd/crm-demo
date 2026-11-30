#!/usr/bin/env python3
"""Чи правильно бот кладе рахунки в таблицю замовника.

Навіщо окрема перевірка. Формат таблиці не наш: два блоки по три
колонки на аркуш, шапка з контрагентами зверху, заголовки на різних
рядках у обліку й в архіві. Помилка тут не падає й нічого не ламає —
вона тихо пише не в ту колонку, стирає чужу шапку або заводить
двійника номера. Побачать це в кінці місяця, коли зводитимуть.

Google тут підроблений: справжня таблиця для перевірки не потрібна, а
ходити в неї на кожній збірці означало б залежати від мережі й від
того, що зараз у ній лежить.

Запуск: python3 scripts/check_sheet.py
"""

from __future__ import annotations

import re
from collections import defaultdict

# Google приймає діапазон параметром з іменем `range`, і всередині
# методів він затуляє вбудований. Псевдонім знімає питання.
_seq = range


def col(name):                       # "A" -> 0
    n = 0
    for ch in name:
        n = n * 26 + (ord(ch) - 64)
    return n - 1

RANGE = re.compile(r"^'(?P<tab>[^']+)'!(?P<c1>[A-Z]+)(?P<r1>\d+):(?P<c2>[A-Z]+)(?P<r2>\d*)$")

class Values:
    def __init__(self, book): self.book = book
    def get(self, spreadsheetId=None, range=None, **kw):
        m = RANGE.match(range); assert m, range
        tab, c1, r1, c2, r2 = m["tab"], col(m["c1"]), int(m["r1"]), col(m["c2"]), m["r2"]
        if tab not in self.book: raise KeyError(f"Unable to parse range: {range}")
        grid = self.book[tab]
        last = int(r2) if r2 else max([r for (r, _) in grid] or [0])
        out = []
        for r in _seq(r1, last + 1):
            row = [grid.get((r, c), "") for c in _seq(c1, c2 + 1)]
            out.append(row)
        while out and not any(x.strip() for x in out[-1]): out.pop()
        return Exec({"values": out})
    def update(self, spreadsheetId=None, range=None, body=None, **kw):
        m = RANGE.match(range); assert m, range
        tab, c1, r1 = m["tab"], col(m["c1"]), int(m["r1"])
        for dr, line in enumerate(body["values"]):
            for dc, val in enumerate(line):
                self.book[tab][(r1 + dr, c1 + dc)] = val
        return Exec({})
    def clear(self, spreadsheetId=None, range=None, body=None, **kw):
        m = RANGE.match(range); assert m, range
        tab, c1, r1, c2 = m["tab"], col(m["c1"]), int(m["r1"]), col(m["c2"])
        for (r, c) in list(self.book[tab]):
            if r >= r1 and c1 <= c <= c2: del self.book[tab][(r, c)]
        return Exec({})


class Exec:
    def __init__(self, data): self.data = data
    def execute(self): return self.data

class Sheets:
    def __init__(self, book): self.book = book
    def values(self): return Values(self.book)
    def get(self, spreadsheetId=None, fields=None, **kw):
        return Exec({"sheets": [{"properties": {"title": t}} for t in self.book]})

class Service:
    def __init__(self, book): self.book = book
    def spreadsheets(self): return Sheets(self.book)

def book():
    b = {"Учёт инвойсов": defaultdict(str), "Архив": defaultdict(str)}
    # NWD у A–C (код у B), BLN у E–G (код у F) — як у реальній таблиці Alex
    for tab, header in (("Учёт инвойсов", 7), ("Архив", 2)):
        for code, mid in (("NWD", 1), ("BLN", 5)):
            b[tab][(1, mid)] = code
            b[tab][(header, mid - 1)] = "№ чата"
            b[tab][(header, mid)] = "№ инвойса"
            b[tab][(header, mid + 1)] = "Комментарий"
    return b


# ─────────────────────────── перевірка ───────────────────────────

import sys, types, importlib.util as u
from pathlib import Path
from datetime import date
from decimal import Decimal

fake = types.ModuleType("fxcore.logging")
fake.get_logger = lambda *a, **k: types.SimpleNamespace(
    info=lambda *a, **k: None, warning=lambda *a, **k: None,
    error=lambda *a, **k: None, debug=lambda *a, **k: None)
sys.modules["fxcore.logging"] = fake

ROOT = Path(__file__).resolve().parent.parent
spec = u.spec_from_file_location("sheet", str(ROOT / "packages/fxcore/invoices/sheet.py"))
sh = u.module_from_spec(spec); sys.modules["sheet"] = sh; spec.loader.exec_module(sh)


BOOK = book()
# Ключ підробляємо теж: enabled() дивиться, чи лежить файл на диску, а
# для перевірки логіки він не потрібен.
sh._settings = lambda: (Path(__file__), "ID", "Учёт инвойсов", "Архив")
sh._service = lambda: Service(BOOK)

def row(number, code="NWD", total=1000, chat="CL01"):
    return sh.Row(company_code=code, chat_code=chat, number=number,
                  issued_on=date(2026, 9, 24), client_name="X",
                  total=Decimal(total), currency="USD", author="a")

HEADER = {"Учёт инвойсов": 7, "Архив": 2}

def dump(tab, mid):
    """Тільки записи блоку — без помаранчевої шапки й рядка заголовків."""
    g = BOOK[tab]
    rows = sorted({r for (r, c) in g
                   if c in (mid - 1, mid, mid + 1) and g[(r, c)]
                   and r > HEADER[tab]})
    return [(r, [g.get((r, c), "") for c in (mid - 1, mid, mid + 1)]) for r in rows]

ok = True
def want(label, got, exp):
    global ok
    good = got == exp
    ok = ok and good
    print(("✓ " if good else "✗ ") + label)
    if not good: print("   отримано:", got, "\n   очікували:", exp)

# 1. новий рахунок лягає під заголовки
sh._put(row("240924/01NWD"))
want("новий рахунок у рядку 8",
     dump("Учёт инвойсов", 1), [(8, ["CL01", "240924/01NWD", "1 000,00 USD"])])

# 2. той самий номер із новою сумою — оновлення на місці, без двійника
sh._put(row("240924/01NWD", total=2000))
want("переробка оновлює той самий рядок",
     dump("Учёт инвойсов", 1), [(8, ["CL01", "240924/01NWD", "2 000,00 USD"])])

# 3. другий рахунок — наступний рядок
sh._put(row("240924/02NWD", total=500))
want("другий рахунок у рядку 9",
     [r for r, _ in dump("Учёт инвойсов", 1)], [8, 9])

# 4. сусідній блок не зачеплено
want("блок BLN порожній", dump("Учёт инвойсов", 5), [])

# 5. згортання дня
moved = sh._archive(["NWD", "BLN"])
want("згорнуто два рядки", moved, 2)
want("облік чистий", dump("Учёт инвойсов", 1), [])
want("архів отримав обидва",
     [c[1] for _, c in dump("Архив", 1)], ["240924/01NWD", "240924/02NWD"])

# 6. ГОЛОВНЕ: переливання після згортання не тягне архів назад
sh._put(row("240924/01NWD", total=2000))
want("архівний номер не воскрес в обліку", dump("Учёт инвойсов", 1), [])

# 7. переробка архівного рахунка виправляє його на місці, в архіві
sh._put(row("240924/01NWD", total=7777))
want("архівний рядок виправлено на місці",
     [c[2] for _, c in dump("Архив", 1)], ["7 777,00 USD", "500,00 USD"])

# 8. шапка й заголовки цілі
want("код компанії на місці", BOOK["Учёт инвойсов"][(1, 1)], "NWD")
want("заголовки на місці", BOOK["Учёт инвойсов"][(7, 1)], "№ инвойса")

# ─────────── чужа таблиця: пропуски всередині записів ───────────
#
# Три роки ручного ведення лишають у блоці порожні рядки: роздільник
# між місяцями, стертий запис, відступ перед підсумком. Якщо рахувати
# місце під новий запис по кількості ЗАПОВНЕНИХ рядків, воно припадає
# рівно на чужий рахунок — і той зникає без сліду.

BOOK = book()
BOOK["Учёт инвойсов"][(8, 0)] = "CL90"
BOOK["Учёт инвойсов"][(8, 1)] = "010924/01NWD"
BOOK["Учёт инвойсов"][(8, 2)] = "старый счёт 1"
# рядок 9 порожній — так у них розділяють місяці
BOOK["Учёт инвойсов"][(10, 0)] = "CL91"
BOOK["Учёт инвойсов"][(10, 1)] = "020924/01NWD"
BOOK["Учёт инвойсов"][(10, 2)] = "старый счёт 2"

sh._put(row("240924/03NWD", total=300))
want("новий запис став ПІСЛЯ пропуску, а не поверх чужого",
     [c[1] for _, c in dump("Учёт инвойсов", 1)],
     ["010924/01NWD", "020924/01NWD", "240924/03NWD"])
want("чужий рахунок цілий",
     BOOK["Учёт инвойсов"][(10, 2)], "старый счёт 2")

# те саме в архіві: пропуск не повинен зсувати точку дописування
BOOK["Архив"][(3, 0)] = "CL80"
BOOK["Архив"][(3, 1)] = "010823/01NWD"
BOOK["Архив"][(3, 2)] = "позапрошлый год"
BOOK["Архив"][(5, 0)] = "CL81"
BOOK["Архив"][(5, 1)] = "020823/01NWD"
BOOK["Архив"][(5, 2)] = "тоже старый"

sh._archive(["NWD", "BLN"])
want("архів дописано в хвіст, старі записи на місці",
     [c[1] for _, c in dump("Архив", 1)],
     ["010823/01NWD", "020823/01NWD",
      "010924/01NWD", "020924/01NWD", "240924/03NWD"])
want("найстаріший запис архіву не зачеплено",
     BOOK["Архив"][(3, 2)], "позапрошлый год")


# ─────────── номери, зайняті руками повз бота ───────────
#
# Лічильник живе в нашій базі й знає лише те, що зробив бот. Рахунок,
# виставлений руками й записаний у таблицю, для нього не існує — і
# наступний бот видасть під тим самим номером.

FORMAT = "{date:%d%m%y}/{seq:02d}{code}"
DAY = date(2026, 9, 25)

BOOK = book()
# в обліку другий і четвертий, у архіві перший — разом максимум 4
for r, num in ((8, "250926/02NWD"), (9, "250926/04NWD")):
    BOOK["Учёт инвойсов"][(r, 1)] = num
BOOK["Архив"][(3, 1)] = "250926/01NWD"
# чуже: інша компанія, інший день, зовсім не номер
BOOK["Архив"][(4, 1)] = "250926/09BLN"
BOOK["Архив"][(5, 1)] = "240926/77NWD"
BOOK["Архив"][(6, 1)] = "оплачено наличными"

import asyncio
seen, warn = asyncio.run(sh.max_seq("NWD", FORMAT, DAY))
want("видно максимальный номер дня в обоих листах", seen, 4)
want("предупреждения нет, таблица доступна", warn, "")

# У блоці NWD лежать рядки, які номером цієї компанії не є: чужий код,
# чужий день і просто текст. Максимум 4, а не 77 і не 9 — отже, вони
# відкинуті. А в блоці BLN записів немає взагалі.
want("в пустом блоке BLN номеров нет",
     asyncio.run(sh.max_seq("BLN", FORMAT, DAY))[0], 0)

# Google лежить — номер усе одно видається, але із застереженням
def boom():
    raise RuntimeError("Google недоступен")
was, sh._service = sh._service, boom
seen, warn = asyncio.run(sh.max_seq("NWD", FORMAT, DAY))
sh._service = was
want("при недоступной таблице ноль, а не исключение", seen, 0)
want("и текст предупреждения", bool(warn), True)


print("\nПІДСУМОК:", "усе зійшлося" if ok else "Є РОЗБІЖНОСТІ")
sys.exit(0 if ok else 1)
