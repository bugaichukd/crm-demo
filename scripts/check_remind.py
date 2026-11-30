#!/usr/bin/env python3
"""Чи не надсилає сторож нагадування частіше, ніж домовлено.

Помилка, через яку це зʼявилось: цикл сторожа робить обхід і аж потім
засинає. Отже, кожен перезапуск бота починає з повного обходу — і в
день, коли оновлення виходять десятками, людина отримує нагадування
десятками. Зовні це виглядає як зламаний таймер.

Лікується не таймером, а памʼяттю: час останнього надсилання лежить у
базі, бо в памʼяті він гине разом із процесом — тобто рівно тоді, коли
він потрібен.

Перевіряємо правило відбору, не чіпаючи базу.

Запуск: python3 scripts/check_remind.py
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ok = True


def want(label: str, got, exp) -> None:
    global ok
    good = got == exp
    ok = ok and good
    print(("✓ " if good else "✗ ") + label)
    if not good:
        print("   отримано:", got, "\n   очікували:", exp)


EVERY = 3600


def may_send(last, now) -> bool:
    """Те саме правило, що в watchdog.remind_private."""
    return not (last and (now - last).total_seconds() < EVERY * 0.9)


now = datetime(2026, 10, 2, 12, 0, tzinfo=timezone.utc)

want("першого разу шлемо", may_send(None, now), True)
want("через годину шлемо", may_send(now - timedelta(hours=1), now), True)
want("через хвилину — ні", may_send(now - timedelta(minutes=1), now), False)
want("через півгодини — ні", may_send(now - timedelta(minutes=30), now), False)
want("через 55 хвилин — так, запас на дрейф обходу",
     may_send(now - timedelta(minutes=55), now), True)
want("через добу шлемо", may_send(now - timedelta(days=1), now), True)

src = (ROOT / "services/bot/watchdog.py").read_text(encoding="utf-8")
want("правило справді стоїть у сторожі",
     "remind_sent_at" in src and "CHECK_EVERY * 0.9" in src, True)
want("проміжок береться з настройки, а не зашитий",
     "CHECK_EVERY = settings.watchdog_every" in src, True)
want("час надсилання записується",
     "staff.remind_sent_at = now" in src, True)

mig = (ROOT / "migrations/versions/035_remind_sent_at.py").read_text(
    encoding="utf-8")
want("колонка заводиться міграцією", "remind_sent_at" in mig, True)

print("\nПІДСУМОК:", "усе зійшлося" if ok else "Є РОЗБІЖНОСТІ")
sys.exit(0 if ok else 1)
