"""Прибрати запам'ятованого платника з підказок бота інвойсів.

Список «знайомих платників» бот складає з журналу виставлених рахунків.
Видаляти рахунки з журналу не можна, тому платника «забуваємо»: усі
його рахунки до цього моменту в підказки більше не потрапляють. Коли
сапорт виставить йому новий рахунок з новими даними, платник знову
з'явиться в списку — уже з новими.

Запуск у контейнері бота на сервері:
    docker compose ... exec -T bot python scripts/forget_payer.py zegna          # показати
    docker compose ... exec -T bot python scripts/forget_payer.py zegna --apply  # забути
"""

from __future__ import annotations

import asyncio
import sys

from sqlalchemy import func, select

from fxcore.db import SessionFactory
from fxcore.models.invoice import Invoice
from fxcore.models.saved_text import SavedText

KIND = "payer_forget"


async def main(term: str, apply: bool) -> None:
    async with SessionFactory() as session:
        rows = (await session.execute(
            select(Invoice.client_name, func.count(), func.max(Invoice.id))
            .where(Invoice.client_name.ilike(f"%{term}%"))
            .group_by(Invoice.client_name))).all()
        if not rows:
            print(f"Платников с «{term}» в журнале нет.")
            return
        for name, n, last in rows:
            print(f"  {name!r}: счетов {n}, последний id {last}")
        if not apply:
            print("\nЧтобы убрать их из подсказок, запустите с --apply")
            return
        for name, _, last in rows:
            old = (await session.execute(select(SavedText).where(
                SavedText.kind == KIND,
                func.lower(SavedText.label) == name.lower()))).scalar_one_or_none()
            if old is None:
                session.add(SavedText(kind=KIND, label=name[:120], body=str(last)))
            else:
                old.body = str(last)
        await session.commit()
        print(f"Готово: убрано из подсказок платников: {len(rows)}. "
              f"Счета в журнале не тронуты.")


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--apply"]
    if not args:
        print("Укажите часть названия: python scripts/forget_payer.py zegna")
        sys.exit(1)
    asyncio.run(main(args[0], "--apply" in sys.argv))
