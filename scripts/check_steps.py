#!/usr/bin/env python3
"""Чи знають обидва боти ті самі кроки діалогу рахунка.

Діалог один, а роздають його двоє: у CRM — `on_text` у private.py, у
боті рахунків — таблиця STEPS у entry.py. Так вийшло, коли бота
розділили навпіл, і це рівно той випадок, через який поведінка
розходиться: крок додають в одному місці, а в другому його немає, і
бот мовчить у відповідь на власне питання.

Нічого не ламається, нічого не падає — просто одна з двох дверей
нікуди не веде. Тому перевіряємо не код кроків, а те, що списки
збігаються.

Запуск: python3 scripts/check_steps.py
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


crm = (ROOT / "services/bot/handlers/private.py").read_text(encoding="utf-8")
own = (ROOT / "services/invoicebot/entry.py").read_text(encoding="utf-8")

# У CRM кроки роздаються ланцюжком elif state.kind == "...".
in_crm = {k for k in re.findall(r'state\.kind == "(inv_\w+)"', crm)}
# У боті рахунків — таблицею.
in_own = {k for k in re.findall(r'"(inv_\w+)":\s*invoice\.', own)}

want("CRM знає кроки рахунка", len(in_crm) >= 10, True)
want("бот рахунків знає кроки рахунка", len(in_own) >= 10, True)
want("кроки, яких немає в боті рахунків", sorted(in_crm - in_own), [])
want("кроки, яких немає в CRM", sorted(in_own - in_crm), [])

# Кожен крок має вести у функцію, яка справді існує. Описка в назві
# перетворює крок на мовчання: бот запам'ятає стан, а роздати його буде
# нікуди.
handlers = (ROOT / "services/bot/handlers/invoice.py").read_text(
    encoding="utf-8")
defined = set(re.findall(r"^async def (on_\w+)\(", handlers, re.MULTILINE))

used = set(re.findall(r'"inv_\w+":\s*invoice\.(\w+)', own))
used |= set(re.findall(r"await invoice\.(on_\w+)\(", crm))
want("усі кроки ведуть в існуючі функції", sorted(used - defined), [])

# Кожен крок, який бот уміє задати, має бути в обох роздачах. Стан
# ставиться через kind="..." — звідти й беремо.
asked = set(re.findall(r'kind="(inv_\w+)"', handlers))
want("кроки, які бот задає, але не роздає (CRM)", sorted(asked - in_crm), [])
want("кроки, які бот задає, але не роздає (бот рахунків)",
     sorted(asked - in_own), [])


# ── рядок про договір належить платникові ────────────────────────
#
# «Payment according Sales and Purchase Agreement No. … dated …» — це
# посилання на конкретний договір із конкретним контрагентом. Спершу я
# зберіг його спільним на всіх, і новому платникові підставлявся номер
# чужого договору: у документі, який читає бухгалтерія, це посилання на
# договір, якого з ним ніколи не було.
#
# Нічого не падає й не підсвічується — рахунок виходить правильний на
# вигляд. Тому перевіряємо саме ключ.
handlers_src = handlers  # той самий файл, що й вище

want("рядок шукається за парою компанія+платник",
     "saved_repo.for_label(" in handlers_src
     and 'saved_repo.pair(draft["company"].code' in handlers_src, True)
want("рядок зберігається за тією самою парою",
     "label=who," in handlers_src
     and handlers_src.count('saved_repo.pair(draft["company"].code') == 2,
     True)
want("спільного списку більше немає",
     "saved_repo.all_of(\n" in handlers_src
     or "saved_repo.all_of(" in handlers_src, False)

# Та сама назва, записана по-різному, має дати той самий ключ: інакше
# «Acme LLC» і «acme  llc» заведуть два різні рядки, і людина
# побачить порожню кнопку там, де вчора був текст.
sys.path.insert(0, str(ROOT / "packages"))
from fxcore.keys import pair, who  # noqa: E402

want("ключ не залежить від регістру й пробілів",
     who("Acme LLC") == who("  acme   LLC ") == "acme llc", True)
want("порожній платник дає порожній ключ", who(""), "")
want("довга назва обрізається до довжини колонки", len(who("x" * 300)), 120)
# Різні контрагенти не мають злитися в один ключ: «LLC» і «LTD» ми не
# прибираємо саме тому, що це були б здогадки про чужі назви.
want("різні назви — різні ключі", who("Acme LLC") == who("Acme LTD"),
     False)

# ── ключ із двох сторін ──
#
# Договір підписують двоє, і той самий платник працює з кількома нашими
# компаніями. Поки ключем був лише платник, номер договору з однією
# нашою компанією підставлявся в рахунок від іншої — помилка того ж
# роду, що й спільний рядок на всіх, тільки вужча й тому непомітніша.
want("той самий платник у різних наших компаніях — різні ключі",
     pair("KR", "Acme LLC") == pair("ARC", "Acme LLC"), False)
want("та сама пара — той самий ключ",
     pair("KR", "  acme   LLC ") == pair("KR", "Acme LLC"), True)
want("ключ влазить у колонку", len(pair("SOLARIS", "x" * 300)), 120)
# Код компанії має лишитись цілим навіть при дуже довгій назві: саме за
# ним видно, чий це договір, якщо решту обрізало.
want("код компанії не обрізається",
     pair("SOLARIS", "x" * 300).startswith("SOLARIS:"), True)


# ── номер не має зіткнутися з уже виданим ────────────────────────
#
# Номер, вписаний руками, лічильник не рухає — і це правильно: разовий
# номер не має палити порядковий. Але він лишається в таблиці, і
# автоматичний номер колись у нього впреться.
#
# Коштувало це дорого. Номер видається ДО складання PDF, тож зіткнення
# спливало аж на вставці в журнал: документ зібрано, номер витрачено,
# рахунок утрачено. Зовні — «что-то сломалось».
#
# Тому видача номера зобовʼязана переконатись, що він вільний.
repo = (ROOT / "packages/fxcore/repositories/invoice.py").read_text(
    encoding="utf-8")
issue = repo.split("async def next_number")[1].split("async def ")[0]
want("видача номера перевіряє, що він вільний",
     "by_number(session, number) is None" in issue, True)
want("і пробує наступний, а не здається",
     "for _ in range(TRIES)" in issue, True)
want("нескінченного циклу немає", "while True" in issue, False)

# Сума в назві файла рахунку — точна, з копійками («52376.07»).
inv_init = (ROOT / "packages/fxcore/invoices/__init__.py").read_text(encoding="utf-8")
fname = inv_init.split("def _filename")[1].split("\ndef ")[0]
want("назва рахунку: сума з копійками, не округлена",
     "{draft.total:.2f}" in fname and "{draft.total:.0f}" not in fname, True)

print("\nПІДСУМОК:", "усе зійшлося" if ok else "Є РОЗБІЖНОСТІ")
sys.exit(0 if ok else 1)
