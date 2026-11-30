"""Довідник компаній: читання файла на сервері.

Раніше довідник жив у чужій таблиці Google, і робота інвойсів залежала
від доступу до неї. Цей доступ зламався тричі поспіль і кожного разу
по-новому: спершу службовий обліковий запис не зміг створити файл на
Drive, потім протух refresh-токен, потім зникла сама тека. Тепер дані
лежать на тому самому сервері, що й решта системи.

Файл читається на кожен показ меню, а не один раз на старті. Це навмисно:
компанію додають або правлять уночі перед робочим днем, і вимагати
перезапуску бота заради двох рядків тексту означало б, що правка
відкладеться до наступної аварії.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from pathlib import Path

import yaml

from fxcore.invoices.models import Company, Preset
from fxcore.logging import get_logger

log = get_logger("invoices.catalog")

# Поля, без яких документ вийде зіпсованим. Перевіряємо всі одразу й
# називаємо всі: людина правитиме файл у nano й має побачити повний
# список, а не воювати з ними по черзі.
#
# Обовʼязкові для всіх. Решта залежить від того, який у компанії бланк і
# звідки беруться позиції: вимагати опис другої позиції в компанії, яка
# виставляє номенклатуру, означає змушувати писати в файл те, що ніколи
# не надрукується.
REQUIRED = ("code", "short", "name", "assets")

# Підпис директора є не в кожному бланку. Вимагати ім'я директора для
# бланка, який його не друкує, означає змушувати вписувати в файл з
# персональними даними те, що нікуди не піде.
#
# Список саме винятків, а не дозволених. Спершу я написав навпаки —
# перелічив усі макети, яким підпис потрібен, — і це пастка: наступний
# макет, доданий без правки цього рядка, мовчки перестав би вимагати
# підпис, і помітилось би це на готовому документі без підпису. Тепер
# за замовчуванням підпис потрібен, а відмовитись від нього треба явно.
REQUIRED_DIRECTOR = ("director_line",)
LAYOUTS_WITHOUT_DIRECTOR: tuple[str, ...] = ()

# Потрібні плаского бланка. У макетів із
# картинковою шапкою реквізити компанії стоять у самій шапці й у блоці
# «Payment info», а поле details не друкується ніде; у цих двох воно
# друкується під назвою компанії, і без нього документ виходить без
# реєстраційних даних.
REQUIRED_DETAILS = ("details",)
LAYOUTS_WITH_DETAILS = ("", "classic")

# Потрібні, лише коли позиції рахуються з суми або стоять у довіднику
# готовим текстом. У номенклатурі їх вписує оператор на кожен рахунок.
REQUIRED_SPLIT = ("item_1",)


class CatalogError(RuntimeError):
    """Довідник не читається. Текст іде людині в чат як є."""


def _money(raw, default: str) -> Decimal:
    try:
        return Decimal(str(raw)) if raw not in (None, "") else Decimal(default)
    except InvalidOperation:
        return Decimal(default)


def _preset(row: dict, index: int) -> Preset:
    return Preset(
        label=str(row.get("label", f"Реквизиты {index}")).strip(),
        currency=str(row.get("currency", "USD")).strip().upper(),
        notes=str(row.get("notes", "")).strip("\n"),
    )


def _one(row: dict, index: int) -> Company:
    need = list(REQUIRED)
    if str(row.get("layout", "classic")).strip() not in LAYOUTS_WITHOUT_DIRECTOR:
        need += list(REQUIRED_DIRECTOR)
    if str(row.get("layout", "classic")).strip() in LAYOUTS_WITH_DETAILS:
        need += list(REQUIRED_DETAILS)
    # «choice» — сапорт щоразу обирає: одна позиція (як «single») чи
    # номенклатура (як «lines»). Опис для однієї позиції потрібен.
    if str(row.get("items", "split")).strip() in ("", "split", "single", "choice"):
        need += list(REQUIRED_SPLIT)
        # Друга позиція обовʼязкова тільки там, де вона справді є. У
        # VERTEX рахунок складається з одного рядка, і порожній item_2 —
        # це не недогляд, а саме те, чим цей випадок задається.
        #
        # У «single» другої позиції немає за визначенням: рахунок — це
        # один рядок із готовим описом із довідника.
        if str(row.get("items", "split")).strip() not in ("single", "choice") and (
                str(row.get("item_2", "")).strip()
                or str(row.get("layout", "classic")).strip()
                in ("", "classic")):
            need.append("item_2")

    missing = [f for f in need if not str(row.get(f, "")).strip()]
    if missing:
        raise CatalogError(
            f"В компании №{index} не заполнено: {', '.join(missing)}. "
            f"Откройте файл companies.yml на сервере и допишите.")

    return Company(
        code=str(row["code"]).strip().upper(),
        short=str(row["short"]).strip(),
        name=str(row["name"]).strip(),
        details=str(row.get("details", "")).strip("\n"),
        director_line=str(row.get("director_line", "")).strip(),
        assets=str(row["assets"]).strip().strip("/"),
        band=str(row.get("band", "608F8C")).strip().lstrip("#") or "608F8C",
        grid=str(row.get("grid", "") or "").strip().lstrip("#"),
        sign_height=_money(row.get("sign_height"), "46"),
        item_1=str(row.get("item_1", "")).strip("\n"),
        item_2=str(row.get("item_2", "")).strip("\n"),
        presets=tuple(_preset(p, i)
                      for i, p in enumerate(row.get("presets") or (), 1)),
        ask_requisites=bool(row.get("ask_requisites", False)),
        item_1_ratio=_money(row.get("item_1_ratio"), "0.20"),
        hours_divisor=_money(row.get("hours_divisor"), "60"),
        hourly_rate=_money(row.get("hourly_rate"), "59.00"),
        layout=str(row.get("layout", "classic")).strip() or "classic",
        sheet=bool(row.get("sheet", True)),
        items=str(row.get("items", "split")).strip() or "split",
        choice_lines=str(row.get("choice_lines") or "").strip()
        or "💻 ПО Microsoft (позиции)",
        choice_single=str(row.get("choice_single") or "").strip()
        or "🛠 Разработка (одной строкой)",
        hours_round=str(row.get("hours_round", "round")).strip() or "round",
        number_format=str(row.get("number_format",
                                  "{date:%d%m%y}/{seq:02d}{code}")),
        order=int(row.get("order", 0) or 0),
        enabled=bool(row.get("enabled", True)),
    )


def load(path: str | Path) -> list[Company]:
    """Усі компанії з файла, у порядку `order`.

    Помилки не ковтаємо й не підміняємо порожнім списком: порожній
    довідник виглядає як «компаній немає», хоча насправді файл зіпсований
    одним зайвим пробілом. Різниця між цими двома станами і є тут усім.
    """
    path = Path(path)
    if not path.is_file():
        raise CatalogError(
            f"Нет файла со списком компаний ({path}). Создайте его на "
            f"сервере: скопируйте secrets/companies.example.yml в "
            f"secrets/companies.yml и впишите свои данные.")

    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise CatalogError(
            f"Файл companies.yml не читается: {exc}. Чаще всего это "
            f"лишний отступ или пропущенная кавычка.") from exc

    rows = data.get("companies") or []
    if not isinstance(rows, list):
        raise CatalogError("В companies.yml раздел «companies» должен быть "
                           "списком, каждая компания начинается с дефиса.")

    out = [_one(row, i) for i, row in enumerate(rows, 1)]

    codes = [c.code for c in out]
    if len(set(codes)) != len(codes):
        raise CatalogError("В companies.yml повторяется code. Он попадает "
                           "в номер инвойса, поэтому должен быть уникальным.")

    out.sort(key=lambda c: (c.order, c.short))
    log.info("invoices.catalog", total=len(out),
             ready=sum(1 for c in out if c.ready))
    return out


def ready(path: str | Path) -> list[Company]:
    """Тільки ті компанії, якими справді можна виставити рахунок."""
    return [c for c in load(path) if c.ready]
