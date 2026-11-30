"""Розкладка суми й складання PDF.

Сам малюнок живе в `layout.py`, тут лише арифметика й точка входу.
"""

from __future__ import annotations

from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from pathlib import Path

from fxcore.invoices import layout
from fxcore.invoices.models import Draft
from fxcore.logging import get_logger

log = get_logger("invoices.render")

CENT = Decimal("0.01")

money = layout.money


def split(total: Decimal, ratio: Decimal, divisor: Decimal, rate: Decimal,
          rounding: str = "round") -> tuple[int, Decimal, Decimal]:
    """Розкласти суму на дві позиції: години консалтингу та решта.

    Правило відтворює три справжні рахунки замовника до копійки:

        800,00   → 3 год × 59 = 177,00   + 623,00
        3 605,00 → 12 год × 59 = 708,00  + 2 897,00
        14 379,00 → 48 год × 59 = 2 832,00 + 11 547,00

    Кількість годин рахується від рівної шістдесятки, а платять по 59.
    Це виглядає як помилка в їхньому боті, але жодне інше поєднання чисел
    усі три рахунки не відтворює, а рахунок має збігатися з тим, що вони
    вже надсилали контрагентам.

    Порядок дій важливий: спершу цілі години, потім їхня вартість, і лише
    потім друга позиція добирає залишок. Якщо рахувати навпаки, сума двох
    позицій розійдеться з підсумком на копійки.
    """
    part = (total * ratio).quantize(CENT, rounding=ROUND_HALF_UP)
    # Куди округляти години — рішення компанії, а не наше. NWD округлює до
    # найближчого, ORBITAL униз: 88,65 години в них стало 88, а не
    # 89. Різниця в одну годину видима в документі.
    mode = ROUND_DOWN if rounding == "down" else ROUND_HALF_UP
    hours = int((part / divisor).to_integral_value(rounding=mode)) or 1
    item_1 = (rate * hours).quantize(CENT, rounding=ROUND_HALF_UP)

    # Маленький рахунок. Якщо ставка за годину більша за весь рахунок,
    # перша позиція з'їдає його цілком, а друга йде в мінус. Мінус у
    # рахунку, який бачить контрагент, гірший за будь-яку іншу помилку,
    # тому тут одна година й уся сума в неї.
    if item_1 > total:
        hours, item_1 = 1, total.quantize(CENT)
    return hours, item_1, (total - item_1).quantize(CENT)


def to_pdf(draft: Draft, assets: str | Path) -> bytes:
    """Скласти PDF. Повертає вміст файла.

    Тека береться з компанії: логотип, печатка й підпис у кожної свої.
    """
    folder = Path(assets) / draft.company.assets
    if not folder.is_dir():
        raise RuntimeError(
            f"Нет папки со знаками компании ({folder}). В справочнике у неё "
            f"стоит «assets: {draft.company.assets}» — проверьте, что такая "
            f"папка есть в assets/invoice и в ней лежат logo.png, stamp.png "
            f"и signature.png.")
    # Який макет малювати, вирішує компанія. «classic» — плаский бланк,
    # намальований кодом; решта має картинкову шапку й живе в banner.
    if draft.company.layout != "classic":
        from fxcore.invoices import banner
        if draft.company.layout not in banner.PROFILES:
            raise RuntimeError(
                f"Макет «{draft.company.layout}» не описан. В справочнике у "
                f"компании стоит такой layout, а обмеров под него нет.")
        return banner.draw(draft, folder)
    return layout.draw(draft, folder)
