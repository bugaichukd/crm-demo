"""Журнал рахунків у таблиці замовника.

Навіщо він, якщо журнал уже є в базі. Базу бачить тільки бот, а
бухгалтерія замовника працює в таблиці: туди дивляться, коли треба
звірити, які номери виставлені, а яких немає. Просити людину заходити в
Telegram, щоб подивитись номери, означає, що вона перепише їх собі в
таблицю руками — і та таблиця розійдеться з нашою вже на третій день.

Чому Google тут доречний, хоча ми його звідси викидали. Викидали не
Google, а створення файлів на Drive: службовий обліковий запис не має
власного місця й покласти туди PDF не може. Дописати рядок у вже існуючу
таблицю, яку з ним поділили, він уміє, і термін дії в нього не
закінчується.

**Формат тут не наш, а їхній, і це головне.** Спершу бот створював власні
аркуші зі своїми вісьмома колонками, а зводити їх із головним мав хтось
формулами. Коли замовник дав доступ до справжньої таблиці, виявилось, що
в нього вже все є: аркуш поточного обліку, аркуш архіву й три роки
історії в них. Нав'язувати свій формат поверх готового означало б
тримати ті самі дані у двох місцях і одного дня побачити, що вони
розійшлись.

Їхня будова однакова на обох аркушах: два блоки по три колонки поруч,
кожен під свою компанію. Код компанії стоїть у середній колонці
верхнього рядка, під ним десь нижче рядок «№ чата | № инвойса |
Комментарий», а далі записи. Блоки живуть незалежно: у NWD може бути
двадцять рядків, а в BLN п'ять, і порожнє місце в одному не означає
порожнє в другому.

Тому нічого не рахується від номера рядка. Бот щоразу читає верх аркуша,
знаходить код компанії, від нього — свої три колонки, від них — рядок
заголовків, і вже від нього перший вільний рядок. Будь-яка їхня правка
формату — додали колонку зліва, зсунули блок нижче, завели третю
компанію — не ламає нічого.

Таблиця лишається дзеркалом, а не джерелом. Якщо Google недоступний,
рахунок усе одно складеться й запишеться в базу, а в таблицю доїде
пізніше командою переливання.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from fxcore.logging import get_logger

log = get_logger("invoices.sheet")

# Підпис, за яким знаходимо рядок заголовків усередині блоку.
NUMBER_HEADER = "№ инвойса"

# Скільки верхніх рядків читати, шукаючи будову аркуша. В «Учёте»
# заголовки стоять у сьомому рядку, в «Архиве» — у другому; сорок це
# запас на випадок, якщо список контрагентів колись виросте.
PROBE_ROWS = 40

# Доступ потрібен лише до таблиць. Drive не просимо навмисно: саме він
# колись і став причиною всіх бід, а для дописування рядків не потрібен.
SCOPES = ("https://www.googleapis.com/auth/spreadsheets",)


class SheetError(RuntimeError):
    """Таблиця недоступна або влаштована не так. Текст іде людині як є."""


# Що насправді означають коди Google. Без цієї таблиці бот казав просто
# «HttpError», і це найгірша з можливих відповідей: помилка є, а що
# робити — невідомо. Причин усього кілька, і кожна лагодиться за хвилину,
# якщо її назвати.
_WHY = {
    403: ("Таблица не открыта для бота или в проекте не включён Google "
          "Sheets API.\nОткройте таблицу, нажмите «Поделиться» и добавьте "
          "почту служебного аккаунта с правами редактора. Почта написана "
          "в файле ключа, поле client_email."),
    404: ("Google не нашёл такую таблицу. Скорее всего в INVOICE_SHEET_ID "
          "попал не тот кусок адреса.\nНужна середина ссылки: "
          "docs.google.com/spreadsheets/d/ВОТ_ЭТО/edit"),
    400: ("Google не принял запрос. Чаще всего это значит, что "
          "INVOICE_SHEET_ID содержит лишние символы — пробел, слеш или "
          "кусок «/edit»."),
    401: ("Ключ служебного аккаунта не подошёл. Проверьте, что в "
          "secrets/ лежит именно тот JSON, который скачали, и что он не "
          "обрезался при копировании."),
}


def _explain(exc: Exception) -> str:
    """Помилка Google людською мовою.

    Дістаємо код відповіді, а не назву класу: «HttpError» однаково
    називається і для чужої таблиці, і для неправильного ідентифікатора,
    а дії в цих випадках протилежні.
    """
    if isinstance(exc, SheetError):
        return str(exc)

    status = getattr(getattr(exc, "resp", None), "status", None)
    detail = ""
    if (raw := getattr(exc, "content", b"")):
        try:
            detail = (json.loads(raw).get("error", {}).get("message", "")
                      or "")[:200]
        except Exception:  # noqa: BLE001
            detail = ""

    # «Unable to parse range» означає не зіпсований діапазон, а відсутній
    # аркуш: Google не розрізняє ці випадки й на обидва відповідає 400.
    # Загальний текст про зайві символи тут збиває з пантелику — людина
    # йде перевіряти ідентифікатор, хоча той правильний, а таблиця просто
    # не та або аркуш названо інакше.
    if "unable to parse range" in detail.lower():
        head = ("Google не нашёл такой лист в таблице.\n"
                "Обычно это значит одно из двух: в .env стоит "
                "идентификатор другой таблицы, или лист называется не так, "
                "как написано в INVOICE_SHEET_CURRENT и "
                "INVOICE_SHEET_ARCHIVE. Название должно совпадать "
                "буква в букву, вместе с «ё» и пробелами.")
    elif status in _WHY:
        head = f"Google ответил {status}. {_WHY[status]}"
    elif status:
        head = f"Google ответил {status}."
    else:
        head = f"{type(exc).__name__}: {str(exc)[:200]}"

    return f"{head}\n<i>{detail}</i>" if detail else head


@dataclass(frozen=True)
class Row:
    """Один рахунок так, як він лягає в їхню таблицю."""

    company_code: str
    chat_code: str
    number: str
    issued_on: date
    client_name: str
    total: Decimal
    currency: str
    author: str
    note: str = ""

    def as_values(self) -> list[str]:
        """Три колонки їхнього блоку: чат, номер, коментар.

        У коментарі сума з валютою. У них там рукою вписано хто що встиг —
        «5,200$», «10391 евро», «17563 eur», іноді просто число; бот пише
        однаково, бо колонка все одно одна на всіх і різнобій у ній
        заважає шукати.
        """
        comment = self.note or f"{money(self.total)} {self.currency}".strip()
        return [self.chat_code, self.number, comment]


def money(value: Decimal) -> str:
    """7179 → «7 179,00». Як у самому рахунку, щоб числа збігались."""
    whole, _, cents = f"{Decimal(value):.2f}".partition(".")
    return f"{int(whole):,}".replace(",", " ") + f",{cents}"


def _settings():
    from fxcore.config import settings
    return (Path(settings.google_sheets_key), settings.invoice_sheet_id,
            settings.invoice_sheet_current, settings.invoice_sheet_archive)


def enabled() -> bool:
    """Чи налаштована таблиця.

    Без неї все працює як раніше: рахунок складається, журнал у базі
    ведеться. Тому відсутність налаштувань — не помилка, а режим.
    """
    key, sheet_id, _, _ = _settings()
    return bool(sheet_id) and key.is_file()


def _service():
    """Клієнт Google. Створюємо на кожен виклик — їх одиниці на день."""
    try:
        from google.oauth2.service_account import Credentials
        from googleapiclient.discovery import build
    except ImportError as exc:      # pragma: no cover
        raise SheetError(
            "В образе нет библиотек Google. Проверьте, что в pyproject.toml "
            "есть google-api-python-client, и пересоберите образ.") from exc

    key, _, _, _ = _settings()
    creds = Credentials.from_service_account_file(str(key), scopes=list(SCOPES))
    return build("sheets", "v4", credentials=creds, cache_discovery=False)


def _a1(index: int) -> str:
    """0 → «A», 25 → «Z», 26 → «AA». Номер колонки в літери."""
    name = ""
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        name = chr(65 + rest) + name
    return name


@dataclass(frozen=True)
class Block:
    """Три колонки однієї компанії на одному аркуші."""

    code: str
    left: int        # індекс лівої колонки, з нуля
    header_row: int  # рядок із «№ инвойса», з одиниці

    @property
    def first_row(self) -> int:
        return self.header_row + 1

    def span(self, tab: str, from_row: int, to_row: int | str = "") -> str:
        return (f"'{tab}'!{_a1(self.left)}{from_row}"
                f":{_a1(self.left + 2)}{to_row}")


def _layout(service, sheet_id: str, tab: str,
            codes: list[str]) -> dict[str, Block]:
    """Знайти блоки компаній на аркуші.

    Читаємо верх аркуша й шукаємо клітинку, у якій рівно код компанії.
    Вона стоїть у середній колонці блоку, тому ліва — на одну менше.
    Далі в тій самій колонці шукаємо «№ инвойса»: це рядок заголовків, а
    дані починаються під ним.

    Порівнюємо рівність, а не входження: «230926/01NWD» містить «NWD», і
    пошук підрядком знайшов би блок посеред реєстру.
    """
    grid = service.spreadsheets().values().get(
        spreadsheetId=sheet_id,
        range=f"'{tab}'!A1:Z{PROBE_ROWS}").execute().get("values", [])

    def cell(r: int, c: int) -> str:
        row = grid[r] if r < len(grid) else []
        return (row[c] if c < len(row) else "").strip()

    wanted = {c.upper() for c in codes}
    out: dict[str, Block] = {}
    for r in range(len(grid)):
        for c in range(1, 26):
            code = cell(r, c).upper()
            if code not in wanted or code in out:
                continue
            header = next((i for i in range(r, len(grid))
                           if cell(i, c) == NUMBER_HEADER), None)
            if header is None:
                continue
            out[code] = Block(code=code, left=c - 1, header_row=header + 1)
    return out


def _rows(service, sheet_id: str, tab: str, block: Block) -> list[list[str]]:
    """Рядки блоку від заголовків донизу — РАЗОМ із порожніми всередині.

    Порожні всередині доводиться зберігати, хоч вони нам і не потрібні.
    Раніше вони викидались, і довжина списку переставала означати «де
    закінчуються записи»: у блоці з шістьма рахунками й одним пропуском
    посередині список виходив на шість, а місце під наступний запис —
    сьомим рядком, тобто просто поверх останнього рахунка.

    У власній таблиці пропусків не буває — їх туди ніхто не ставить. У
    чужій, яку ведуть руками три роки, буває що завгодно: рядок-роздільник
    між місяцями, випадково стертий запис, відступ перед підсумком. Ціна
    помилки тут — мовчки затертий чужий рахунок.

    Хвіст обрізаємо: Google і сам не повертає порожні рядки в кінці, але
    покладатись на це не будемо.
    """
    values = service.spreadsheets().values().get(
        spreadsheetId=sheet_id,
        range=block.span(tab, block.first_row)).execute().get("values", [])
    rows = [(row + ["", "", ""])[:3] for row in values]
    while rows and not any(cell.strip() for cell in rows[-1]):
        rows.pop()
    return rows


def _filled(rows: list[list[str]]) -> list[list[str]]:
    """Тільки справжні записи — без пропусків усередині."""
    return [r for r in rows if any(cell.strip() for cell in r)]


def _find(rows: list[list[str]], number: str) -> int | None:
    """Позиція рядка з таким номером рахунка, або None."""
    return next((i for i, r in enumerate(rows) if r[1].strip() == number), None)


def _put(row: Row, cache: dict | None = None) -> None:
    """Дописати або оновити один рахунок.

    Дивимось у два аркуші, а не в один, і це не перестраховка. Рахунок,
    згорнутий у архів, у поточному аркуші не лежить — але в базі він є
    назавжди. Тому будь-яке переливання командою /fx_sheet після першого
    ж згортання дня витягало б увесь архів назад у робочий аркуш, і
    бухгалтерія отримала б той самий номер у двох місцях. Це рівно те,
    від чого ми бережемо нумерацію в базі.

    Порядок пошуку: спершу поточний аркуш, бо там свіже й там же
    опиняється новий рахунок; якщо номера немає — дивимось архів і
    правимо запис на місці. Переробка рахунка тижневої давнини так
    виправляє суму там, де вона реально лежить, а не заводить двійника.

    `cache` тримає будову аркушів на час однієї пачки: /fx_sheet
    переливає сотні рядків, і читати шапку заново під кожен — це сотні
    зайвих запитів до Google.
    """
    _, sheet_id, current, archive_tab = _settings()
    service = _service()
    cache = cache if cache is not None else {}

    def layout(tab: str):
        key = (tab, row.company_code.upper())
        if key not in cache:
            cache[key] = _layout(service, sheet_id, tab,
                                 [row.company_code]).get(key[1])
        return cache[key]

    block = layout(current)
    if block is None:
        raise SheetError(
            f"На листе «{current}» нет блока компании {row.company_code}. "
            f"Бот ищет ячейку, в которой написано ровно «{row.company_code}», "
            f"а под ней — строку «{NUMBER_HEADER}». Проверьте, что лист "
            f"называется именно так и блок на месте.")

    existing = _rows(service, sheet_id, current, block)

    # Номер знайшовся в поточному — оновлюємо саме його. Переробка
    # рахунка не має плодити другий рядок: номер один, і два рядки з ним
    # означали б рівно те, чого ми уникаємо в базі.
    if (at := _find(existing, row.number)) is not None:
        _write(service, sheet_id, current, block, block.first_row + at, row)
        return

    # Немає в поточному — можливо, він уже в архіві.
    if (old := layout(archive_tab)) is not None:
        archived = _rows(service, sheet_id, archive_tab, old)
        if (at := _find(archived, row.number)) is not None:
            _write(service, sheet_id, archive_tab, old,
                   old.first_row + at, row)
            log.info("sheet.updated_in_archive", number=row.number)
            return

    _write(service, sheet_id, current, block,
           block.first_row + len(existing), row)


def _write(service, sheet_id: str, tab: str, block: Block, at: int,
           row: Row) -> None:
    """Покласти три колонки рахунка в конкретний рядок конкретного блоку."""
    service.spreadsheets().values().update(
        spreadsheetId=sheet_id,
        range=block.span(tab, at, at),
        valueInputOption="USER_ENTERED",
        body={"values": [row.as_values()]}).execute()


def _archive(codes: list[str]) -> int:
    """Перенести записи з поточного аркуша в архів. Повертає скільки.

    Порядок дій тут і є всією безпекою операції. Спершу читаємо, потім
    дописуємо в архів, і лише коли архів прийняв усе — чистимо поточний.
    Якщо Google відмовить посеред роботи, дані в гіршому разі опиняться у
    двох місцях, а не зникнуть.

    Повтор нешкідливий: перед дописуванням дивимось, які номери в архіві
    вже є, і пропускаємо їх.

    Чистимо рівно три колонки блоку й рівно від першого рядка записів.
    Ні шапка, ні список контрагентів над заголовками, ні сусідній блок не
    зачіпаються — у них там своє, і воно старше за нас.
    """
    _, sheet_id, current, archive_tab = _settings()
    service = _service()

    here = _layout(service, sheet_id, current, codes)
    there = _layout(service, sheet_id, archive_tab, codes)
    if not here:
        raise SheetError(
            f"На листе «{current}» не нашлось ни одного блока компании. "
            f"Проверьте название листа в .env и то, что коды компаний "
            f"({', '.join(codes)}) стоят отдельными ячейками.")

    moved = 0
    for code, block in here.items():
        raw = _rows(service, sheet_id, current, block)
        rows = _filled(raw)
        if not rows:
            continue

        target = there.get(code)
        if target is None:
            raise SheetError(
                f"На листе «{archive_tab}» нет блока компании {code}, "
                f"переносить некуда. Заведите там такой же блок: код "
                f"компании и строку «{NUMBER_HEADER}» под ним.")

        # Місце під дописування рахуємо по сирій довжині, а перевіряємо
        # на повтори — по заповнених. Пропуск в архіві не має зсувати
        # точку вставки вгору, поверх чужого запису.
        old = _rows(service, sheet_id, archive_tab, target)
        known = {r[1].strip() for r in _filled(old)}
        fresh = [r for r in rows if r[1].strip() not in known]

        if fresh:
            at = target.first_row + len(old)
            service.spreadsheets().values().update(
                spreadsheetId=sheet_id,
                range=target.span(archive_tab, at, at + len(fresh) - 1),
                valueInputOption="USER_ENTERED",
                body={"values": fresh}).execute()

        # Чистимо рівно ті рядки, які прочитали, а не «від заголовків і
        # донизу». Відкритий діапазон стер би все, що замовник тримає
        # нижче записів у тих самих трьох колонках, — а що саме там
        # унизу, ми не знаємо й знати не можемо.
        service.spreadsheets().values().clear(
            spreadsheetId=sheet_id,
            range=block.span(current, block.first_row,
                             block.first_row + len(raw) - 1),
            body={}).execute()
        moved += len(rows)

    log.warning("sheet.archived", moved=moved, blocks=list(here))
    return moved


async def put(row: Row) -> str:
    """Записати рахунок. Повертає порожньо або текст помилки для людини.

    Помилку віддаємо, а не піднімаємо: рахунок на цей момент уже
    складено й відправлено, і падати через дзеркало не можна. Але й
    мовчати не можна — інакше таблиця тихо відстає, а дізнаються про це
    в кінці місяця.
    """
    if not enabled():
        return ""

    try:
        await asyncio.to_thread(_put, row)
        log.info("sheet.written", number=row.number, code=row.company_code)
        return ""
    except Exception as exc:  # noqa: BLE001
        log.error("sheet.failed", number=row.number,
                  error=f"{type(exc).__name__}: {exc}")
        return (f"Счёт готов, но в таблицу он не записался.\n"
                f"{_explain(exc)}\n"
                f"Само это не исправится: когда почините, администратор "
                f"дольёт журнал командой /fx_sheet.")


async def put_many(rows: list[Row]) -> tuple[int, str]:
    """Перелити пачку рахунків. Повертає скільки вийшло й текст помилки."""
    if not enabled():
        return 0, ("Google таблица не настроена: в .env нет INVOICE_SHEET_ID "
                   "или на сервере нет файла ключа.")

    done = 0
    cache: dict = {}
    for row in rows:
        try:
            await asyncio.to_thread(_put, row, cache)
            done += 1
        except Exception as exc:  # noqa: BLE001
            log.error("sheet.bulk_failed", number=row.number,
                      error=f"{type(exc).__name__}: {exc}")
            return done, (f"Оборвалось на счёте {row.number}.\n"
                          f"{_explain(exc)}\n"
                          f"Записанное до него уже в таблице, повторите "
                          f"команду — бот не сделает дублей, он ищет строку "
                          f"по номеру.")
    return done, ""


async def archive(codes: list[str]) -> tuple[int, str]:
    """Згорнути день: усе з поточного аркуша — в архів.

    Переносимо все, що є, а не тільки сьогоднішнє. Сенс кнопки в тому,
    щоб аркуш став чистим; якщо вчора її забули натиснути, «тільки за
    сьогодні» лишило б учорашні рядки, і чистим він не став би.

    База при цьому не чіпається взагалі. Рахунки лишаються в журналі
    назавжди, а таблиця — дзеркало, у якому прибрали зі столу.
    """
    if not enabled():
        return 0, ("Google таблица не настроена: в .env нет INVOICE_SHEET_ID "
                   "или на сервере нет файла ключа.")
    try:
        moved = await asyncio.to_thread(_archive, codes)
    except Exception as exc:  # noqa: BLE001
        log.error("sheet.archive_failed",
                  error=f"{type(exc).__name__}: {exc}")
        return 0, (f"Не получилось свернуть день.\n{_explain(exc)}\n"
                   f"Данные при этом на месте: бот сначала дописывает в "
                   f"архив и только потом чистит.")
    if not moved:
        return 0, "Переносить нечего: в учёте и так пусто."
    return moved, ""


# ─────────────────────────── діагностика ───────────────────────────


def _tabs(service, sheet_id: str) -> list[str]:
    """Назви всіх аркушів таблиці."""
    meta = service.spreadsheets().get(
        spreadsheetId=sheet_id,
        fields="sheets.properties.title").execute()
    return [s["properties"]["title"] for s in meta.get("sheets", [])]


def _who() -> str:
    """Пошта службового облікового запису з файлу ключа."""
    key, _, _, _ = _settings()
    try:
        return json.loads(key.read_text()).get("client_email", "") or "—"
    except Exception:  # noqa: BLE001
        return "—"


def _diagnose(codes: list[str]) -> str:
    """Що бот бачить у таблиці прямо зараз.

    Налаштування таблиці ламається завжди в одному з чотирьох місць:
    не той ідентифікатор, не розшарено, аркуш названо інакше, блок
    компанії не там. Різниця між ними видно з одного погляду на
    таблицю — але бот дивиться на неї службовим акаунтом, а людина
    своїм, і бачать вони різне. Тому цей звіт показує саме те, що
    бачить бот, і далі здогадуватись уже нема про що.
    """
    _, sheet_id, current, archive_tab = _settings()
    service = _service()

    out = [f"🔑 Бот ходит в таблицу как <code>{_who()}</code>",
           f"📄 Таблица: <code>{sheet_id}</code>", ""]

    tabs = _tabs(service, sheet_id)
    out.append("<b>Листы, которые видит бот:</b>")
    out += [f"• {t}" for t in tabs]
    out.append("")

    for label, tab, key in (("учёта", current, "INVOICE_SHEET_CURRENT"),
                            ("архива", archive_tab, "INVOICE_SHEET_ARCHIVE")):
        out.append(f"<b>Лист {label}: «{tab}»</b>")
        if tab not in tabs:
            out.append(f"❌ Такого листа нет. Впишите в .env, в {key}, "
                       f"одно из названий выше — буква в букву.")
            out.append("")
            continue

        blocks = _layout(service, sheet_id, tab, codes)
        for code in codes:
            block = blocks.get(code.upper())
            if block is None:
                out.append(f"❌ {code}: блок не найден. Бот ищет ячейку, "
                           f"где написано ровно «{code}», и строку "
                           f"«{NUMBER_HEADER}» под ней.")
                continue
            rows = _rows(service, sheet_id, tab, block)
            out.append(
                f"✅ {code}: колонки {_a1(block.left)}–{_a1(block.left + 2)}, "
                f"заголовки в строке {block.header_row}, "
                f"записей сейчас {len(rows)}.")
        out.append("")

    return "\n".join(out).strip()


async def diagnose(codes: list[str]) -> str:
    """Звіт про стан таблиці. Ніколи не падає — завжди щось каже."""
    key, sheet_id, _, _ = _settings()
    if not sheet_id:
        return ("В .env пусто в INVOICE_SHEET_ID. Пока там пусто, счета "
                "работают как раньше, просто в таблицу ничего не едет.")
    if not key.is_file():
        return (f"На сервере нет файла ключа: <code>{key}</code>. "
                f"Это тот JSON, который скачали у служебного аккаунта.")
    try:
        return await asyncio.to_thread(_diagnose, codes)
    except Exception as exc:  # noqa: BLE001
        log.error("sheet.diagnose_failed",
                  error=f"{type(exc).__name__}: {exc}")
        return (f"Дальше проверки дело не дошло.\n{_explain(exc)}\n"
                f"Бот ходит в таблицу как <code>{_who()}</code> — "
                f"её нужно открыть этой почте на редактирование.")


# ─────────────────── номери, зайняті поза ботом ───────────────────


def _parts(number_format: str, day, code: str) -> tuple[str, str]:
    """Що стоїть до й після порядкового номера в цій нумерації.

    Формат номера налаштовується в companies.yml і в різних компаній
    може відрізнятись. Замість того щоб зашивати сюди «шість цифр, слеш,
    дві цифри, код», просимо сам формат намалювати номер із міткою
    замість лічильника й дивимось, що вийшло ліворуч і праворуч.
    """
    class _Mark(int):
        def __format__(self, spec: str) -> str:
            return "\x00"

    probe = number_format.format(date=day, seq=_Mark(0), code=code)
    prefix, _, suffix = probe.partition("\x00")
    return prefix, suffix


def _max_seq(code: str, prefix: str, suffix: str) -> int:
    """Найбільший порядковий номер цього дня в обох аркушах."""
    _, sheet_id, current, archive_tab = _settings()
    service = _service()
    rx = re.compile(re.escape(prefix) + r"(\d+)" + re.escape(suffix) + r"$")

    best = 0
    for tab in (current, archive_tab):
        block = _layout(service, sheet_id, tab, [code]).get(code.upper())
        if block is None:
            continue
        for row in _rows(service, sheet_id, tab, block):
            if (m := rx.match(row[1].strip())):
                best = max(best, int(m.group(1)))
    return best


async def max_seq(code: str, number_format: str, day) -> tuple[int, str]:
    """Скільки рахунків цього дня вже стоїть у таблиці. І текст застереження.

    Навіщо взагалі дивитись у таблицю перед видачею номера. Лічильник
    живе в нашій базі й знає лише те, що зробив бот. Але рахунок можуть
    виставити й руками — своїм наповненням, у Word, як робили роками, —
    і записати в таблицю. Тоді бот видасть той самий номер удруге, і два
    різні документи поїдуть контрагентам під одним номером. Ціна помилки
    тут не наша, а їхня, і виявиться вона в бухгалтерії.

    Повертаємо застереження текстом, а не падаємо. Якщо Google лежить,
    рахунок усе одно треба виставити: у переважній більшості днів ручних
    рахунків немає взагалі, і зупиняти роботу через недоступне дзеркало
    було б гірше за ризик збігу. Але мовчати не можна — людина має
    знати, що цей номер не звірявся.
    """
    if not enabled():
        return 0, ""

    prefix, suffix = _parts(number_format, day, code)
    try:
        found = await asyncio.to_thread(_max_seq, code, prefix, suffix)
        if found:
            log.info("sheet.seq_seen", code=code, seq=found)
        return found, ""
    except Exception as exc:  # noqa: BLE001
        log.error("sheet.seq_failed", code=code,
                  error=f"{type(exc).__name__}: {exc}")
        return 0, ("⚠️ Номер выдан только по журналу бота: таблица сейчас "
                   "недоступна, и сверить её не получилось. Если сегодня "
                   "этой компании уже выставляли счёт вручную, проверьте, "
                   "что номера не совпали.")
