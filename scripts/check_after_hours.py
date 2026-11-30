#!/usr/bin/env python3
"""Відповідь клієнту в неробочий час (26.11): коли й що бот пише.

Час за поясом BUSINESS_TZ (тут Київ). Будні 09:00–21:00 робочі, решта ні.

Запуск: python3 scripts/check_after_hours.py
"""

from __future__ import annotations

import sys
import types
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "packages"))
sys.path.insert(0, str(ROOT))
_log = types.ModuleType("fxcore.logging")
_log.get_logger = lambda *a, **k: types.SimpleNamespace(
    info=lambda *a, **k: None, warning=lambda *a, **k: None)
sys.modules.setdefault("fxcore.logging", _log)

import os  # noqa: E402
os.environ["BUSINESS_TZ"] = "Europe/Kyiv"
import importlib.util  # noqa: E402

spec = importlib.util.spec_from_file_location(
    "after_hours", ROOT / "services/bot/after_hours.py")
ah = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ah)

SK = ZoneInfo("Europe/Kyiv")
ok = True


def want(label, got, exp):
    global ok
    good = got == exp
    ok = ok and good
    print(("✓ " if good else "✗ ") + label)
    if not good:
        print("   отримано:", got, "\n   очікували:", exp)


def at(y, m, d, hh, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=SK)


# 23.11.2026 — понеділок
want("вівторок 12:00 — робочий", ah.is_open(at(2026, 11, 24, 12)), True)
want("вівторок 20:59 — робочий", ah.is_open(at(2026, 11, 24, 20, 59)), True)
want("вівторок 21:00 — неробочий", ah.is_open(at(2026, 11, 24, 21)), False)
want("середа 08:59 — неробочий", ah.is_open(at(2026, 11, 25, 8, 59)), False)
want("субота 12:00 — неробочий", ah.is_open(at(2026, 11, 28, 12)), False)
want("інший пояс переводиться в робочий",
     ah.is_open(datetime(2026, 11, 24, 20, 30, tzinfo=ZoneInfo("Europe/Warsaw"))),
     False)

want("вівторок 22:00 → «завтра»",
     "ответим завтра с 9:00" in ah.reply_text(at(2026, 11, 24, 22), "ru"), True)
want("середа 03:00 → «сегодня»",
     "ответим сегодня с 9:00" in ah.reply_text(at(2026, 11, 25, 3), "ru"), True)
want("п'ятниця 22:00 → «в понедельник»",
     "в понедельник" in ah.reply_text(at(2026, 11, 27, 22), "ru"), True)
want("субота → «в понедельник»",
     "в понедельник" in ah.reply_text(at(2026, 11, 28, 14), "ru"), True)
want("неділя → «в понедельник»",
     "в понедельник" in ah.reply_text(at(2026, 11, 29, 20), "ru"), True)
want("неділя українською → «в понеділок»",
     "відповімо в понеділок з 9:00" in ah.reply_text(at(2026, 11, 29, 20), "uk"),
     True)
want("понеділок 07:00 → «сегодня»",
     "сегодня" in ah.reply_text(at(2026, 11, 30, 7), "ru"), True)

want("мова: «Привіт, є питання» — укр", ah.language("Привіт, є питання"), "uk")
want("мова: «Привет, есть вопрос» — рус", ah.language("Привет, есть вопрос"), "ru")
want("той самий проміжок — той самий ключ (відповідь одна)",
     ah.next_open(at(2026, 11, 27, 22)) == ah.next_open(at(2026, 11, 29, 20)), True)

src = (ROOT / "services/bot/handlers/groups.py").read_text(encoding="utf-8")
want("викликається з обробника повідомлень клієнта",
     "after_hours.maybe_reply" in src, True)

print("\nПІДСУМОК:", "усе зійшлося" if ok else "Є РОЗБІЖНОСТІ")
sys.exit(0 if ok else 1)
