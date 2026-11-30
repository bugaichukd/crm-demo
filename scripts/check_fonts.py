#!/usr/bin/env python3
"""Чи працює вимірювання тексту без підготовки на старті.

Помилка, через яку зʼявилось: шрифти бланка реєструє запуск CRM. Новий
бот рахунків цього не робив, і перше ж вимірювання ширини падало з
«немає такого шрифта» — усередині обробника, тому зовні це виглядало як
«бот не відповідає»: людина вставила платника, і тиша.

Клас помилки гірший за саму помилку: щось працює тільки тому, що хтось
інший колись це підготував. Тому перевіряємо саме холодний старт.

Запуск: python3 scripts/check_fonts.py
"""

from __future__ import annotations

import importlib.util as u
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
_pkg = types.ModuleType("fxcore.invoices")
_pkg.__path__ = [str(ROOT / "packages/fxcore/invoices")]
sys.modules["fxcore.invoices"] = _pkg

ok = True


def want(label: str, got, exp) -> None:
    global ok
    good = got == exp
    ok = ok and good
    print(("✓ " if good else "✗ ") + label)
    if not good:
        print("   отримано:", got, "\n   очікували:", exp)


try:
    import reportlab  # noqa: F401
except ModuleNotFoundError:
    print("⚠ проверка пропущена: нет reportlab. "
          "Поставьте его: pip3 install reportlab")
    sys.exit(0)

spec = u.spec_from_file_location("fxcore.invoices.layout",
                                 ROOT / "packages/fxcore/invoices/layout.py")
layout = u.module_from_spec(spec)
sys.modules["fxcore.invoices.layout"] = layout
spec.loader.exec_module(layout)

# Жодного виклику fonts() вручну — саме так і буває в боті, який
# підняли без підготовки.
DATA = ("Company address: 100 Example Blvd Apt 1 Springfield, IL\n"
        "33301 United States")

try:
    lines = layout.bill_lines(DATA)
    want("перенесення працює з холодного старту", len(lines) >= 2, True)
except KeyError as exc:
    want(f"перенесення працює з холодного старту (упало на {exc})",
         False, True)

try:
    want("підбір кегля працює з холодного старту",
         layout.bill_fit(DATA) is not None, True)
except KeyError as exc:
    want(f"підбір кегля працює з холодного старту (упало на {exc})",
         False, True)

# І обидва боти все одно готують шрифти на старті: так підміна шрифта
# видно в лозі одразу, а не в першому рахунку.
for name in ("services/bot/main.py", "services/invoicebot/main.py"):
    want(f"{name}: шрифти готуються на старті",
         "invoices.layout.fonts" in (ROOT / name).read_text(encoding="utf-8"),
         True)

print("\nПІДСУМОК:", "усе зійшлося" if ok else "Є РОЗБІЖНОСТІ")
sys.exit(0 if ok else 1)
