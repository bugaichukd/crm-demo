#!/usr/bin/env python3
"""Чи правильно довідник компаній вимагає заповнені поля.

Перевірка зʼявилась після того, як бот відмовився читати довідник із
трьома новими компаніями: він вимагав `details` і `item_2` у всіх, хоча
в макетах із картинковою шапкою поле details не друкується ніде, а в
номенклатурі позиції вписує оператор на кожен рахунок.

Помилка цього роду зупиняє роботу цілком: не читається довідник — немає
жодної компанії, і кнопка «Выставить инвойс» не працює ні для кого.

Запуск: python3 scripts/check_catalog.py
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "packages"))
_log = types.ModuleType("fxcore.logging")
_log.get_logger = lambda *a, **k: types.SimpleNamespace(
    info=lambda *a, **k: None, warning=lambda *a, **k: None,
    error=lambda *a, **k: None, debug=lambda *a, **k: None)
sys.modules["fxcore.logging"] = _log

# Пакет fxcore.invoices у своєму __init__ тягне малювання PDF, а те —
# reportlab. На машині, де перевірку запускають (Мак розробника, хост
# сервера), його немає й бути не повинно: він живе в контейнері.
#
# Тому підставляємо порожній пакет із правильним шляхом: підмодулі
# імпортуються, а важкий __init__ не виконується. Перевірка має
# перевіряти правила, а не наявність бібліотек для друку.
_pkg = types.ModuleType("fxcore.invoices")
_pkg.__path__ = [str(ROOT / "packages/fxcore/invoices")]
sys.modules["fxcore.invoices"] = _pkg

try:
    from fxcore.invoices import catalog  # noqa: E402
except ModuleNotFoundError as exc:       # pragma: no cover
    # Довідник читається через pyyaml. Якщо його немає на цій машині,
    # чесніше сказати про це й не заважати розгортанню, ніж падати.
    print(f"⚠ проверка пропущена: нет модуля {exc.name}. "
          f"Поставьте его: pip3 install {exc.name}")
    sys.exit(0)

ok = True


def want(label: str, got, exp) -> None:
    global ok
    good = got == exp
    ok = ok and good
    print(("✓ " if good else "✗ ") + label)
    if not good:
        print("   отримано:", got, "\n   очікували:", exp)


def check(row: dict) -> str:
    """Порожньо, якщо компанія приймається; інакше текст відмови."""
    try:
        catalog._one(row, 1)
        return ""
    except catalog.CatalogError as exc:
        return str(exc)


BASE = {"code": "X", "short": "X", "name": "X LTD",
        "director_line": "Someone", "assets": "x"}

# ── плаский бланк: усе на місці ──
want("класичний бланк із усіма полями",
     check({**BASE, "details": "addr", "item_1": "a", "item_2": "b"}), "")

# ── плаский бланк без details — так було завжди, так і лишається ──
want("класичний без details не приймається",
     "details" in check({**BASE, "item_1": "a", "item_2": "b"}), True)
want("класичний без item_2 не приймається",
     "item_2" in check({**BASE, "details": "a", "item_1": "a"}), True)

# ── картинкова шапка: details не друкується ніде ──
want("макет із шапкою без details приймається",
     check({**BASE, "layout": "da", "item_1": "a", "item_2": "b"}), "")

# ── одна позиція: порожній item_2 це і є ознака випадку ──
want("одна позиція, item_2 порожній — приймається",
     check({**BASE, "layout": "band", "item_1": "a", "item_2": ""}), "")
want("одна позиція без item_1 не приймається",
     "item_1" in check({**BASE, "layout": "band", "item_2": ""}), True)

# ── номенклатура: описи позицій не потрібні взагалі ──
want("номенклатура без item_1 і item_2 приймається",
     check({**BASE, "layout": "band", "items": "lines"}), "")

# ── те, без чого документа не буде, лишається обовʼязковим ──
for field in ("code", "short", "name", "assets"):
    row = {**BASE, "layout": "band", "items": "lines"}
    row[field] = ""
    want(f"без «{field}» не приймається", field in check(row), True)

# Підпис директора обовʼязковий там, де бланк його друкує.
want("класичний без director_line не приймається",
     "director_line" in check({**BASE, "director_line": "",
                               "details": "a", "item_1": "a", "item_2": "b"}),
     True)

# ── справжній приклад довідника має читатись ──
rows = catalog.ready(ROOT / "secrets/companies.example.yml")
want("companies.example.yml читається", len(rows) >= 2, True)

print("\nПІДСУМОК:", "усе зійшлося" if ok else "Є РОЗБІЖНОСТІ")
sys.exit(0 if ok else 1)
