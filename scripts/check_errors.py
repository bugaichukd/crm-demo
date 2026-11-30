#!/usr/bin/env python3
"""Чи не зникне наступна поломка мовчки.

Найдорожчий клас помилок у цій системі — ті, після яких бот просто
мовчить: людина натиснула кнопку, нічого не сталося, трасування лежить у
лозі контейнера. Так було щонайменше чотири рази поспіль, і щоразу
пошук починався з нуля.

Перехоплювач це закриває, але сам він безкорисний, якщо його забули
причепити до нового бота — а бота ми вже одного разу розділили навпіл і
забули перенести половину налаштувань. Тому перевіряємо не код
перехоплювача, а те, що він справді підключений, і підключений після
роутерів.

Запуск: python3 scripts/check_errors.py
"""

from __future__ import annotations

import ast
import sys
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


BOTS = ("services/bot/main.py", "services/invoicebot/main.py")

for name in BOTS:
    text = (ROOT / name).read_text(encoding="utf-8")
    want(f"{name}: перехоплювач підключений", "errors.attach(dp" in text, True)

    # Порядок важливий: aiogram вішає обробник помилок на диспетчер, і
    # роутери, додані після нього, усе одно під ним — але читати такий
    # файл згори вниз стає неможливо. Тримаємо підключення останнім, щоб
    # із коду було видно, що він накриває все.
    last_router = text.rfind("include_router")
    attach = text.find("errors.attach(dp")
    want(f"{name}: підключений після роутерів", attach > last_router, True)

# ── сам перехоплювач не має права впасти ──
#
# Помилка в обробнику помилок перетворює одну поломку на дві, причому
# друга знову мовчазна. Тому кожне звернення до Telegram і до бази в
# ньому мусить стояти всередині try.
src = (ROOT / "services/bot/errors.py").read_text(encoding="utf-8")
tree = ast.parse(src)

guarded: list[str] = []
naked: list[str] = []
for node in ast.walk(tree):
    if not isinstance(node, ast.Await):
        continue
    call = node.value
    if not isinstance(call, ast.Call):
        continue
    name = ast.unparse(call.func)
    if "send_message" not in name:
        continue
    # Чи лежить цей виклик усередині try?
    inside = any(node in ast.walk(t)
                 for t in ast.walk(tree) if isinstance(t, ast.Try))
    (guarded if inside else naked).append(f"рядок {node.lineno}")

want("усі надсилання в перехоплювачі загорнуті в try", naked, [])
want("надсилання взагалі є", len(guarded) >= 2, True)

# Перехоплювач має брати свою сесію бази, а не ту, що прийшла з
# обробника: та вже відкотилась разом із винятком. Найчастіша причина
# падіння — якраз база, і працювати з її мертвою сесією означає впасти
# вдруге.
want("перехоплювач бере свою сесію", "SessionFactory()" in src, True)

# ── вузький шрифт має бути в образі ──
#
# fonts-liberation кладе лише Mono, Sans і Serif. Вузькі накреслення —
# окремий пакет, і без нього вузький шрифт підміняється на ширший.
docker = (ROOT / "Dockerfile").read_text(encoding="utf-8")
want("Dockerfile ставить fonts-liberation-sans-narrow",
     "fonts-liberation-sans-narrow" in docker, True)

print("\nПІДСУМОК:", "усе зійшлося" if ok else "Є РОЗБІЖНОСТІ")
sys.exit(0 if ok else 1)
