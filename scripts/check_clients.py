#!/usr/bin/env python3
"""Чи знаходить пошук саме того клієнта, якого просили.

Назва чату — рядок на зразок «Demo Exchange | CL313 🟢 Антон», і цифр у ній
буває багато: код клієнта, цифри в імені, номер у назві обмінки. Поки
пошук порівнював запит з усією назвою, запит «35» повертав сорок сім
заявок і не знаходив нічого.

Запуск: python3 scripts/check_clients.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "packages"))

from fxcore import clients  # noqa: E402

TITLES = [
    "Demo Exchange | CL35 🟢 Ivan",
    "Demo Exchange | CL235 🟠 Anton",
    "Demo Exchange | CL313 🟢 Юлия 35 лет",
    "Demo Exchange | CL05 🟢 Alona",
    "Demo Exchange | CL5",
    "Demo Exchange | CL673 🟢 B",
    "Обменка Одесса",
]

ok = True


def want(label: str, got, exp) -> None:
    global ok
    good = got == exp
    ok = ok and good
    print(("✓ " if good else "✗ ") + label)
    if not good:
        print("   отримано:", got, "\n   очікували:", exp)


def found(query: str) -> list[str]:
    code = clients.as_code(query)
    if code is None:
        return [t for t in TITLES if query.lower() in t.lower()]
    return [t for t in TITLES if clients.matches(t, *code)]


want("«35» знаходить тільки CL35", found("35"),
     ["Demo Exchange | CL35 🟢 Ivan"])
want("«235» знаходить тільки CL235", found("235"),
     ["Demo Exchange | CL235 🟠 Anton"])
want("«cl35» те саме, що «35»", found("cl35"), found("35"))
want("«CL-35» те саме", found("CL-35"), found("35"))
want("«05» і «5» — один клієнт у двох написаннях", found("05"),
     ["Demo Exchange | CL05 🟢 Alona", "Demo Exchange | CL5"])
want("цифри в імені не вважаються кодом",
     "Demo Exchange | CL313 🟢 Юлия 35 лет" in found("35"), False)
want("ім'я шукається як раніше, по назві", found("Alona"),
     ["Demo Exchange | CL05 🟢 Alona"])
# Чат без коду: беремо назву, обрізану по слову. «Обменка Одес»
# читалось би як помилка, «Обменка» — як назва.
want("чат без коду не ламає розбір",
     clients.client_code("Обменка Одесса"), "Обменка")
want("«35» не збігається з чатом без коду",
     "Обменка Одесса" in found("35"), False)

print("\nПІДСУМОК:", "усе зійшлося" if ok else "Є РОЗБІЖНОСТІ")
sys.exit(0 if ok else 1)
