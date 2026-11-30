#!/usr/bin/env python3
"""Чи коректно розділені CRM і бот рахунків.

Поділ вмикається одним рядком у .env, і саме тому його легко зламати
непомітно: обидва боти дивляться в одну базу, і якщо обробник рахунка
лишиться ввімкненим в обох, на одну людину буде два діалоги й гонка за
її станом. Зовні це виглядає як «бот забув, що я писав».

Перевіряємо не поведінку (для неї потрібен Telegram), а те, що умови
поділу на місці й нічого не ввімкнено двічі.

Запуск: python3 scripts/check_split.py
"""

from __future__ import annotations

import re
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


crm = (ROOT / "services/bot/main.py").read_text(encoding="utf-8")
inv = (ROOT / "services/invoicebot/main.py").read_text(encoding="utf-8")
cards = (ROOT / "services/bot/cards.py").read_text(encoding="utf-8")
handler = (ROOT / "services/bot/handlers/invoice.py").read_text(encoding="utf-8")
private = (ROOT / "services/bot/handlers/private.py").read_text(encoding="utf-8")

want("CRM вмикає діалог рахунка лише без другого бота",
     bool(re.search(r"if not settings\.invoice_bot_token:\s*\n"
                    r"\s*invoice\.set_card_redraw", crm)), True)
want("бот рахунків вмикає його завжди",
     "dp.include_router(invoice.router)" in inv, True)

want("кнопка на картці стає посиланням",
     "invoice_bot_link(d)" in cards, True)
want("посилання збирається тільки за наявності токена й імені",
     "settings.invoice_bot_token or not name" in cards, True)

want("обробник рахунка не тягне дошку CRM",
     "from services.bot import desk" not in handler, True)
want("перемальовування картки передається ззовні",
     "def set_card_redraw" in handler, True)

want("CRM підказує, де чекають на відповідь",
     "state.kind.startswith(\"inv_\") and settings.invoice_bot_token" in private,
     True)

# Обидва боти мають бути в обох compose-файлах, інакше поділ є в коді,
# але не в розгортанні.
for name in ("docker-compose.yml", "docker-compose.prod.yml"):
    text = (ROOT / name).read_text(encoding="utf-8")
    want(f"{name}: сервіс invoicebot є", "invoicebot:" in text, True)

want(".env.example називає обидві настройки",
     all(k in (ROOT / ".env.example").read_text(encoding="utf-8")
         for k in ("INVOICE_BOT_TOKEN", "INVOICE_BOT_USERNAME")), True)

# ── діалог має працювати в тому боті, де він живе ──
#
# Усі текстові кроки рахунка роздавав on_text у CRM. Винісши діалог у
# окремий бот і забувши про роздачу, отримуємо бот, який мовчить на
# першому ж введенні: кнопки працюють, а вписати платника неможливо.
entry = (ROOT / "services/invoicebot/entry.py").read_text(encoding="utf-8")

crm_steps = set(re.findall(r'state\.kind == "(inv_\w+)"', private))
bot_steps = set(re.findall(r'"(inv_\w+)":', entry))
want("бот рахунків роздає ті самі кроки, що CRM", bot_steps, crm_steps)
want("кроків справді багато, а не нуль", len(bot_steps) >= 10, True)

want("кнопка «Отмена» в боті рахунків жива",
     'F.data == "d:cancel"' in entry, True)
want("на незрозумілий текст бот відповідає",
     "Бот ничего сейчас не спрашивал" in entry, True)

# Ловилка «усе інше» мусить стояти після обробників команд, інакше бот
# відповідає «я нічого не питав» на власну команду.
want("роутер рахунків підключений раніше за ловилку",
     inv.index("include_router(invoice.router)")
     < inv.index("include_router(entry.router)"), True)
want("ловилка пропускає команди",
     'message.text or "").startswith("/")' in entry, True)


# ── бот рахунків самодостатній ──
#
# Він має вміти виставити рахунок сам, без заявки: бухгалтеру заявка не
# потрібна, щоб зробити документ, і вимагати її означало б, що він чекає,
# поки хтось її заведе.
handler = (ROOT / "services/bot/handlers/invoice.py").read_text(encoding="utf-8")

want("рахунок можна почати без заявки",
     "deal.id if deal is not None else None" in handler, True)
want("панель кнопок є", "ReplyKeyboardMarkup" in entry, True)
for key in ("🧾 Новый счёт", "🔍 Счета клиента", "❓ Справка"):
    want(f"кнопка «{key}» оброблена", f'F.text == KEY' in entry
         and key in entry, True)

# Кнопки мають стояти ДО ловилки «усе інше», інакше вона зʼїсть їх як
# відповідь на питання діалогу.
order = [entry.index(f'F.text == KEY_{n}') for n in ("HELP", "NEW", "FIND")]
want("кнопки оброблені раніше за ловилку",
     max(order) < entry.index("@router.message()\nasync def on_text"), True)


print("\nПІДСУМОК:", "усе зійшлося" if ok else "Є РОЗБІЖНОСТІ")
sys.exit(0 if ok else 1)
