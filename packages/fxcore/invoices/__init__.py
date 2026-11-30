"""Інвойси: власний генератор, без Google і без LibreOffice.

Історія коротка. Спершу ми взяли бібліотеку з окремого бота замовника й
кликали її як є, щоб інвойси з картки лягали в той самий журнал і ті самі
теки, що й зроблені там. Ця залежність ламалась тричі поспіль і щоразу
по-новому: службовий обліковий запис не має місця на Drive і не може
створити файл; refresh-токен живого акаунта протух; нарешті зникла сама
тека з шаблонами.

Потім був власний шаблон DOCX і LibreOffice. Він теж не дожив: макет
замовника зроблено в Google Slides, і відтворити його переносом тексту
неможливо — будь-який довший рядок мовчки ламав сторінку.

Тепер сторінка малюється за координатами, знятими з їхніх справжніх
рахунків. Довідник компаній — файл на сервері, набори реквізитів — у нашій
базі, нумерація — теж, PDF — на нашому диску й у Telegram.
"""

from __future__ import annotations

import asyncio
from datetime import date
from decimal import Decimal
from pathlib import Path

from fxcore.invoices import catalog, layout, nomenclature, render, sheet
from fxcore.invoices.catalog import CatalogError
from fxcore.invoices.layout import LayoutError
from fxcore.invoices.models import Company, Draft, Line, Made, Preset
from fxcore.logging import get_logger

log = get_logger("invoices")

__all__ = ["CatalogError", "Company", "Draft", "LayoutError", "Made",
           "Preset", "Line", "companies", "enabled", "layout", "prepare", "make",
           "nomenclature",
           "render", "sheet"]


def _paths() -> tuple[Path, Path]:
    from fxcore.config import settings
    return Path(settings.invoice_catalog), Path(settings.invoice_assets)


def enabled() -> bool:
    """Чи показувати кнопку «Выставить инвойс».

    Дивимось лише на наявність файла довідника й теки з картинками.
    Читати довідник тут не можна: кнопка малюється на кожній картці, а
    помилка в ньому має з'явитись один раз при натисканні, з поясненням,
    а не мовчки ховати кнопку назавжди.
    """
    catalog_path, assets = _paths()
    return catalog_path.is_file() and assets.is_dir()


async def companies() -> list[Company]:
    """Компанії, готові до роботи. Читає файл щоразу."""
    catalog_path, _ = _paths()
    return await asyncio.to_thread(catalog.ready, catalog_path)


def prepare(company: Company, preset: Preset, number: str, client_name: str,
            client_details: str, total: Decimal, issued_on: date,
            lines: tuple = (), footnote: str = "") -> Draft:
    """Зібрати чернетку.

    Три способи. Де рахунок складається з номенклатури, позиції вже
    розібрані й сума складена з них — рахувати нічого. Де він рахується
    з суми, працює стара розкладка на дві позиції. Де позиція одна
    («single»), її опис лежить у довіднику, а сума йде в неї цілком —
    рахувати теж нічого.
    """
    if company.items == "single":
        return Draft(company=company, preset=preset, number=number,
                     issued_on=issued_on, client_name=client_name.strip(),
                     client_details=client_details.strip(), total=total,
                     quantity=1, item_1=total, item_2=Decimal("0"),
                     footnote=footnote.strip())

    # Компанія виставляє номенклатуру, а позицій немає — складати нічого.
    #
    # Доти цей випадок мовчки падав у розкладку за формулою: сума ділилась
    # на години консалтингу й бюджет, і замість десяти ліцензій Microsoft
    # друкувалось «186 годин × 59». Номер той самий, сума та сама,
    # документ інший — і помітити це можна було, лише звіривши два PDF.
    #
    # Тут нема що рятувати: позиції з суми не виводяться, це й було
    # причиною завести номенклатуру. Тому відмова, а не здогадка.
    if company.items == "lines" and not lines:
        raise ValueError(
            f"В счёте компании {company.short} позиции вписывает оператор, "
            f"а их нет. Вывести их из суммы невозможно — впишите позиции "
            f"заново.")

    if lines:
        return Draft(company=company, preset=preset, number=number,
                     issued_on=issued_on, client_name=client_name.strip(),
                     client_details=client_details.strip(), total=total,
                     quantity=0, item_1=Decimal("0"), item_2=Decimal("0"),
                     lines=tuple(lines), footnote=footnote.strip())

    quantity, item_1, item_2 = render.split(
        total, company.item_1_ratio, company.hours_divisor,
        company.hourly_rate, company.hours_round)
    return Draft(company=company, preset=preset, number=number,
                 issued_on=issued_on, client_name=client_name.strip(),
                 client_details=client_details.strip(), total=total,
                 quantity=quantity, item_1=item_1, item_2=item_2,
                 footnote=footnote.strip())


async def make(draft: Draft) -> Made:
    """Зібрати PDF і покласти копію на диск.

    Копія на сервері потрібна не замість Telegram, а разом із ним: у чаті
    файл знайти через місяць неможливо, а на диску він лежить за роком і
    місяцем, поруч із рештою даних і в тих самих бекапах.
    """
    from fxcore.config import settings

    _, assets = _paths()
    pdf = await asyncio.to_thread(render.to_pdf, draft, assets)

    name = _filename(draft)
    folder = (Path(settings.storage_dir) / "invoices"
              / f"{draft.issued_on:%Y}" / f"{draft.issued_on:%m}")
    saved = ""
    try:
        await asyncio.to_thread(folder.mkdir, parents=True, exist_ok=True)
        await asyncio.to_thread((folder / name).write_bytes, pdf)
        saved = str(folder / name)
    except OSError as exc:
        # Сам рахунок уже зібрано й він піде в чат, тому падати через
        # копію не можна. Але й мовчати не можна: через місяць питання
        # «а де архів» не матиме відповіді.
        log.error("invoice.copy_failed", number=draft.number, error=str(exc))

    log.info("invoice.made", number=draft.number, bytes=len(pdf), saved=saved)
    return Made(number=draft.number, filename=name, pdf=pdf, saved_to=saved)


def _filename(draft: Draft) -> str:
    """Ім'я файла: номер, платник, сума. Як у замовника, без ламких символів.

    Сума — точна, з копійками через крапку, як у самому рахунку:
    «52376.07», а не «52376». Округлена сума в назві розходилась із
    рахунком, і контрагент питав, яка з двох правильна.
    """
    raw = (f"Invoice_{draft.number.replace('/', '_')}_{draft.client_name}_"
           f"{draft.total:.2f}_{draft.preset.currency}.pdf")
    safe = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in raw)
    while "__" in safe:
        safe = safe.replace("__", "_")
    return safe.strip("._")
