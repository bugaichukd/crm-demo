"""Інвойс із картки заявки.

П'ять кроків: компанія, реквізити, кому виставляємо, дані платника, сума.
Номер рахунка бот присвоює сам — він наш, у власній базі, і саме тому
подвійний номер неможливий у принципі. Дата сьогоднішня.

Чому кроків саме стільки. Раніше довідник містив і платника теж, тому бот
питав лише компанію, номер і суму. Того довідника більше немає: у нашому
файлі лежать компанії, від імені яких виставляють, а контрагент у кожному
рахунку свій.

Два блоки — реквізити й дані платника — вставляються вільним текстом і
друкуються слово в слово. Так вирішили не від ліні: три справжні рахунки
замовника мають у цих місцях утричі різний набір рядків, і будь-яка схема
з полями була б здогадкою про чужий документ.

Реквізити, вписані руками, бот пропонує запам'ятати, і наступного разу
вони стоять кнопкою. Зберігає їх у базу, а не назад у companies.yml: той
файл редагує людина в nano, і бот, який його переписує, стер би
коментарі. Питаємо ж перед збереженням тому, що мовчазне
запам'ятовування перетворило б одну описку в номері рахунка на кнопку,
якою потім хтось скористається.

Найнебезпечніше місце тут не помилка, а мовчання. Тому кнопки прибираються
ДО початку складання, а номер видається один раз і назавжди.
"""

from contextvars import ContextVar
from dataclasses import replace
from types import SimpleNamespace
from decimal import Decimal

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from sqlalchemy.ext.asyncio import AsyncSession

from fxcore import invoices
from fxcore.invoices import Preset
from fxcore.logging import get_logger
from fxcore.models.chat import TgChat
from fxcore.repositories import deal as deal_repo
from fxcore.repositories import invoice as invoice_repo
from fxcore.repositories import saved_text as saved_repo
from fxcore.repositories import staff as staff_repo
from fxcore import clients
from services.bot import notify
from services.bot.handlers.prompts import cancel_markup, parse_field

log = get_logger("bot.invoice")

router = Router(name="invoice")

# Чим перемалювати картку заявки після створення рахунка.
#
# Усередині CRM це desk.open_card; окремий бот рахунків такої здатності
# не має й мати не може — картку надіслав інший бот. Замість того щоб
# тягнути сюди весь desk, приймаємо його ззовні: хто вміє, той і
# підставить.
_redraw_card = None


def set_card_redraw(fn) -> None:
    """CRM каже, чим оновлювати картку. Окремий бот цього не викликає."""
    global _redraw_card
    _redraw_card = fn

# Скільки компаній показувати. Їх одиниці, але стеля потрібна: сорок
# кнопок це вже не вибір, а пошук.
COMPANIES_SHOWN = 20

# Скільки платників показувати списком. Дванадцять — стільки кнопок ще
# читаються поглядом; решту простіше вписати заново, ніж шукати в
# стовпчику з тридцяти.
CLIENTS_SHOWN = 12

# Чернетка між кроками. Стан діалогу лежить у базі, але там одне поле під
# рядок, а нам треба компанію, реквізити, платника й суму.
#
# Ціна відома: перезапуск бота посеред заповнення втрачає чернетку. Це
# прийнятно рівно тому, що нічого ще не створено й номер не видано —
# людина почне спочатку, а не отримає половину рахунка.
_drafts: dict[int, dict] = {}

CANCEL = InlineKeyboardButton(text="Отмена, не выставлять счёт",
                              callback_data="inv:x")

# Вихід із дати й номера назад до перевірки.
#
# Обидва кроки необов'язкові й відкриваються з передперегляду одним
# дотиком — тобто випадково теж. Без цієї кнопки єдиним виходом була
# «Отмена», яка скидає весь рахунок: компанію, реквізити, платника й
# суму. Людина промахнулась пальцем і починає все спочатку.
BACK = InlineKeyboardMarkup(inline_keyboard=[
    [InlineKeyboardButton(text="← Назад к проверке счёта",
                          callback_data="inv:bk")],
    [CANCEL],
])

# Те саме на кроці суми: платника обирають дотиком по списку, і промах
# тут так само коштував би всього рахунка.
BACK_TO_CLIENT = InlineKeyboardMarkup(inline_keyboard=[
    # Дані платника беруться з минулого рахунка, і якщо там колись
    # записали не те, помилка тягнеться за контрагентом із рахунка в
    # рахунок. Виправити її має бути можна прямо тут, а не заводити
    # другого платника з тією ж назвою.
    [InlineKeyboardButton(text="✏️ Исправить данные плательщика",
                          callback_data="inv:ke")],
    [InlineKeyboardButton(text="← Назад к выбору плательщика",
                          callback_data="inv:kb")],
    [CANCEL],
])
LOST = ("Черновик не найден. Начните заново кнопкой «Выставить инвойс» "
        "на карточке заявки.")


def start_keyboard(companies, *, mine: int = 0,
                   query: str = "") -> InlineKeyboardMarkup:
    """Список компаній. Угорі ті, якими вже виставляли цьому клієнту.

    Та сама думка, що й у платниках: компаній стає більше, а клієнт
    майже завжди працює з однією-двома своїми. Шукати їх очима в
    загальному списку — зайва робота щодня.

    Риски між своїми й рештою немає навмисно: поки компаній десяток,
    вона ділить короткий список надвоє й додає рядок, який нічого не
    робить. Групування буде, коли список справді виросте.

    `mine` лишається в підписі: від нього залежить текст над списком —
    «сверху ті, кому вже виставляли» має сенс лише коли такі є.
    """
    rows: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton(text=c.short[:40],
                              callback_data=f"inv:c:{c.code}")]
        for c in companies[:COMPANIES_SHOWN]
    ]

    rows.append([InlineKeyboardButton(text="← Показать все компании",
                                      callback_data="inv:ca")]
                if query else
                [InlineKeyboardButton(text="🔍 Найти компанию",
                                      callback_data="inv:cf")])
    rows.append([CANCEL])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data == "inv:noop")
async def on_noop(query: CallbackQuery) -> None:
    """Кнопка, яка нічого не робить, і це правильно.

    Нею підписані місця, де дія зараз неможлива: «⏳ Ждём саппорта» на
    картці оператора. Прибрати кнопку зовсім не можна — тоді замість
    пояснення було б порожнє місце, а воно читається як поломка.
    """
    await query.answer()


async def _company_list(session: AsyncSession, draft: dict
                        ) -> tuple[list, int]:
    """Компанії в порядку показу й скільки з них «свої» для цього чату."""
    # companies() вже віддає тільки ввімкнені — фільтрувати вдруге нема чого.
    rows = list(await invoices.companies())

    query = (draft.get("company_query") or "").strip().casefold()
    if query:
        return ([c for c in rows
                 if query in c.short.casefold() or query in c.code.casefold()],
                0)

    if not draft.get("deal_id"):
        return rows, 0
    deal = await deal_repo.get_by_id(session, draft["deal_id"])
    if deal is None or deal.chat_id is None:
        return rows, 0

    codes = await invoice_repo.companies_for_chat(session, deal.chat_id)
    mine = [c for c in rows if c.code in codes]
    mine.sort(key=lambda c: codes.index(c.code))
    rest = [c for c in rows if c.code not in codes]
    return mine + rest, len(mine)


async def _ask_company(bot: Bot, session: AsyncSession, message: Message,
                       draft: dict, *, head: str) -> None:
    rows, mine = await _company_list(session, draft)
    query = draft.get("company_query", "")

    if not rows:
        hint = (f"По запросу «{query}» компаний не нашлось."
                if query else
                "Ни одна компания не готова к работе: все они выключены "
                "строкой «enabled: false» или список пуст.")
    elif mine:
        hint = "Сверху — те, от имени которых уже выставляли этому клиенту."
    else:
        hint = "Этому клиенту счетов ещё не было."

    await _screen(message, f"{head}\n<i>От имени какой компании выставляем "
                         f"счёт?\n{hint}</i>",
                         reply_markup=start_keyboard(rows, mine=mine,
                                                     query=query))


@router.callback_query(F.data == "inv:cf")
async def on_company_search(query: CallbackQuery, session: AsyncSession,
                            bot: Bot) -> None:
    draft = _drafts.get(query.from_user.id)
    if draft is None:
        await query.answer(LOST, show_alert=True)
        return
    _reuse(query.message)
    await _ask(bot, session, query.from_user.id, query.message, draft,
               kind="inv_cfind",
               markup=InlineKeyboardMarkup(inline_keyboard=[
                   [InlineKeyboardButton(text="← Назад к списку",
                                         callback_data="inv:ca")],
                   [CANCEL]]),
               text="🔍 <b>Найти компанию</b>\n"
                    "<i>Напишите кусок названия или код — хоть пару букв.</i>")
    await query.answer()


@router.callback_query(F.data == "inv:ca")
async def on_company_all(query: CallbackQuery, session: AsyncSession,
                         bot: Bot) -> None:
    draft = _drafts.get(query.from_user.id)
    if draft is None:
        await query.answer(LOST, show_alert=True)
        return
    draft.pop("company_query", None)
    _reuse(query.message)
    await staff_repo.clear_state(session, query.from_user.id)
    await session.commit()
    await _ask_company(bot, session, query.message, draft, head="🧾 <b>Счёт</b>")
    await query.answer()


async def on_company_find(bot: Bot, session: AsyncSession, staff,
                          message: Message, body: str) -> bool:
    draft = _drafts.get(staff.tg_user_id)
    if draft is None:
        await notify.flash(bot, message.chat.id, seconds=20, text=LOST)
        return True
    draft["company_query"] = body.strip()[:40]
    await _clean(bot, message, draft)
    await _ask_company(bot, session, message, draft, head="🧾 <b>Счёт</b>")
    return False


async def begin(bot: Bot, session: AsyncSession, staff, deal,
                message: Message) -> None:
    """Почати рахунок: показати компанії.

    Заявка необовʼязкова. З картки вона є, і тоді бот знає клієнта: може
    підказати платників і компанії цього чату, підставити суму кнопкою й
    лишити слід у заявці. Без неї рахунок складається так само, просто
    підказок менше — а вони зручність, не умова.

    Так зроблено заради окремого бота рахунків: там заявки може не бути
    зовсім, і вимагати її означало б, що бухгалтер не може виставити
    рахунок без того, щоб хтось завів заявку.
    """
    if not invoices.enabled():
        await notify.flash(
            bot, message.chat.id, seconds=20,
            text="Инвойсы не настроены: на сервере нет файла со списком "
                 "компаний или картинок для бланка. Скажите администратору.")
        return

    try:
        rows = await invoices.companies()
    except invoices.CatalogError as exc:
        await notify.flash(bot, message.chat.id, seconds=30, text=str(exc))
        return

    if not rows:
        await notify.flash(
            bot, message.chat.id, seconds=30,
            text="Ни одна компания не готова к работе: все они выключены "
                 "строкой «enabled: false» или список пуст. Проверьте "
                 "companies.yml на сервере.")
        return

    draft = {"deal_id": deal.id if deal is not None else None,
             "amount": deal.from_amount if deal is not None else None}
    _drafts[staff.tg_user_id] = draft
    await _ask_company(bot, session, message, draft,
                       head=(f"🧾 <b>{deal.public_no}</b>" if deal is not None
                             else "🧾 <b>Новый счёт</b>"))


@router.callback_query(F.data.startswith("inv:c:"))
async def on_company(query: CallbackQuery, session: AsyncSession,
                     bot: Bot) -> None:
    draft = _drafts.get(query.from_user.id)
    if draft is None:
        await query.answer(LOST, show_alert=True)
        return

    code = query.data[len("inv:c:"):]
    try:
        company = next((c for c in await invoices.companies()
                        if c.code == code), None)
    except invoices.CatalogError as exc:
        await query.answer(str(exc)[:200], show_alert=True)
        return

    if company is None:
        await query.answer("Эта компания больше недоступна: её выключили "
                           "или удалили из справочника.", show_alert=True)
        return

    draft["company"] = company
    _reuse(query.message)
    await _ask_preset(bot, session, query.from_user.id, query.message,
                      draft)
    await query.answer()


# ─────────────────────────── реквізити ───────────────────────────


async def _choices(session: AsyncSession, company) -> list[Preset]:
    """Усі набори цієї компанії, одним списком.

    Джерел два, і вони про різне. У companies.yml лежить те, що вписав
    адміністратор руками, у базі — те, що накопичилось із роботи. Для
    сапорта різниці немає, тому меню одне; збережені в базі йдуть
    першими, бо саме ними користуються щодня.

    Дублікати прибираємо по назві: той самий набір, заведений і у файлі,
    і кнопкою, дав би дві однакові кнопки поспіль, і людина щоразу
    гадала б, чим вони відрізняються.
    """
    rows = await invoice_repo.presets(session, company.code)
    seen = {p.label.casefold() for p in rows}
    rows += [p for p in company.presets
             if p.filled and p.label.casefold() not in seen]
    return rows


BANK_HINT = (
    "🧾 <b>{short}</b>\n"
    "<b>Реквизиты этого счёта</b>\n"
    "<i>Пришлите их одним сообщением. Бот возьмёт отсюда три поля — "
    "IBAN, SWIFT и название банка — и поставит их в счёт.\n\n"
    "Подписи можно не писать: IBAN и SWIFT бот узнаёт по виду, а то, что "
    "не похоже ни на один из них, считает названием банка. То есть "
    "хватит и просто трёх строк:</i>\n"
    "<code>Tatra banka, a.s.\n"
    "SK31 1100 0000 0026 1234 5678\n"
    "TATRSKBX</code>\n"
    "<i>Счёт будет в EUR. Разобранное бот покажет до того, как это "
    "станет документом.</i>"
)

# Що бот зміг прочитати — людині перед тим, як це стане документом.
BANK_SEEN = {"iban": "IBAN", "swift": "SWIFT", "bank": "Банк"}


async def _ask_preset(bot: Bot, session: AsyncSession, user_id: int,
                      message: Message, draft: dict) -> None:
    """Реквізити, куди платить контрагент.

    Окремий крок, а не поле компанії: рахунків в однієї компанії буває
    кілька, у різних валютах, і який назвати, вирішується щоразу.
    """
    company = draft["company"]

    # Компанія, у якої рахунок свій на кожну операцію. Кнопка зі
    # збереженим набором тут не зручність, а пастка: один необережний
    # дотик — і гроші пішли на минулий рахунок, а помітить це контрагент.
    # Тому меню взагалі немає, одразу питання.
    if company.ask_requisites:
        await _ask(bot, session, user_id, message, draft,
                   kind="inv_bank", text=BANK_HINT.format(short=company.short))
        return

    # Список кладемо в чернетку, а в кнопку — номер у ньому. Інакше
    # довелось би тягнути в callback_data ключ рядка бази й окремо
    # розрізняти, звідки набір узявся; Telegram дає на це 64 байти.
    draft["choices"] = await _choices(session, company)

    rows = [[InlineKeyboardButton(text=f"💳 {p.label[:36]}",
                                  callback_data=f"inv:p:{i}")]
            for i, p in enumerate(draft["choices"])]
    rows.append([InlineKeyboardButton(text="✍️ Ввести реквизиты вручную",
                                      callback_data="inv:p:new")])
    if any(p.saved_id for p in draft["choices"]):
        rows.append([InlineKeyboardButton(text="🗑 Убрать лишние реквизиты",
                                          callback_data="inv:pl")])
    rows.append([CANCEL])

    known = ("Нажмите на нужные реквизиты в списке под этим сообщением. "
             "Валюта счёта берётся из них же, поэтому отдельно её "
             "спрашивать бот не будет."
             if draft["choices"] else
             "Сохранённых реквизитов у этой компании пока нет, поэтому "
             "впишите их вручную. Бот предложит их запомнить, и в "
             "следующий раз они будут стоять кнопкой.")
    await _screen(
        message,
        f"🧾 <b>{company.short}</b>\n"
        f"<i>Куда платит контрагент? {known}</i>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(F.data.startswith("inv:p:"))
async def on_preset(query: CallbackQuery, session: AsyncSession,
                    bot: Bot) -> None:
    draft = _drafts.get(query.from_user.id)
    if draft is None:
        await query.answer(LOST, show_alert=True)
        return

    choice = query.data[len("inv:p:"):]
    _reuse(query.message)

    if choice == "new":
        await _ask(bot, session, query.from_user.id, query.message, draft,
                   kind="inv_notes",
                   text="💳 <b>Реквизиты для блока «Notes / Terms»</b>\n"
                        "<i>Пришлите их одним сообщением, ровно теми "
                        "строками, которыми они должны стоять в счёте. Бот "
                        "ничего не меняет и не переставляет: что прислали, "
                        "то и напечатает.\n\n"
                        "Первой строкой напишите валюту: USD или EUR. Она "
                        "уйдёт в шапку таблицы и в итоговую сумму.\n\n"
                        "Выглядеть это должно примерно так:\n\n"
                        "EUR\nBeneficiary name: Northwind Trading Ltd\n"
                        "Bank name: Example Bank\n"
                        "IBAN: XX00 0000 0000 0000 0000\n"
                        "SWIFT/BIC code: EXMPXX22\n\n"
                        "Влезает около семи строк.</i>")
        await query.answer()
        return

    try:
        preset = draft["choices"][int(choice)]
    except (ValueError, IndexError, KeyError):
        await query.answer("Этих реквизитов больше нет в списке. Откройте "
                           "выбор компании заново.", show_alert=True)
        return

    draft["preset"] = preset
    await invoice_repo.touch_preset(session, preset.saved_id)
    if not await _after_step(bot, session, query.from_user.id,
                             query.message, draft):
        await _ask_client(bot, session, query.from_user.id, query.message,
                          draft, head=f"💳 <b>{preset.label}</b> · счёт в "
                                      f"{preset.currency}")
    await query.answer()


def _currency(lines: list[str]) -> tuple[str, list[str]]:
    """Валюта з першого рядка, якщо він схожий саме на неї.

    У євровых наборах замовника перший рядок так і виглядає: просто
    «EUR», окремо, над реквізитами. У доларовому його немає. Тому валюту
    впізнаємо, але рядок із блоку не прибираємо: у їхніх рахунках він
    надрукований, і прибрати його означало б зробити документ несхожим.
    """
    first = lines[0].strip().upper() if lines else ""
    if len(first) == 3 and first.isalpha():
        return first, lines
    return "", lines


async def on_notes(bot: Bot, session: AsyncSession, staff, message: Message,
                   body: str) -> bool:
    """Реквізити, вписані руками."""
    draft = _drafts.get(staff.tg_user_id)
    if draft is None:
        # Мовчки ковтати не можна: людина щойно вставила дані й має
        # знати, чому нічого не сталось. Чернетка гине при перезапуску
        # бота, і ззовні це виглядає точнісінько як поломка.
        await notify.flash(bot, message.chat.id, seconds=20, text=LOST)
        return True

    lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
    if len(lines) < 2:
        await notify.flash(
            bot, message.chat.id, seconds=25,
            text="В реквизитах меньше двух строк. По такому счёту "
                 "контрагент не поймёт, куда платить, поэтому пришлите их "
                 "целиком, каждое значение с новой строки.")
        return False

    currency, lines = _currency(lines)
    if not currency:
        await notify.flash(
            bot, message.chat.id, seconds=30,
            text="Не понял валюту. Первой строкой должна стоять она сама, "
                 "тремя буквами: USD или EUR. Она уходит в шапку таблицы "
                 "и в итоговую сумму, а угадывать её по номеру счёта бот "
                 "не станет. Пришлите реквизиты ещё раз, с валютой сверху.")
        return False

    notes = "\n".join(lines)
    draft["typed"] = Preset(label="", currency=currency, notes=notes)
    await _clean(bot, message, draft)
    await _ask(bot, session, staff.tg_user_id, message, draft,
               kind="inv_label",
               text=f"💳 <b>Реквизиты приняты, счёт будет в {currency}</b>\n"
                    f"<code>{notes}</code>\n"
                    f"<i>Как назвать этот набор? Название увидят все, кто "
                    f"выставляет счета, поэтому пишите так, чтобы было "
                    f"понятно с одного взгляда: сначала компания, потом "
                    f"валюта, потом банк, если их несколько. Например "
                    f"«Northwind - EUR (основной)».\n\n"
                    f"Если сохранять не нужно, отправьте дефис: счёт "
                    f"выйдет точно такой же, просто кнопки в следующий раз "
                    f"не будет.</i>")
    return False


async def on_bank(bot: Bot, session: AsyncSession, staff, message: Message,
                  body: str) -> bool:
    """Реквізити для бланка, який питає їх на кожен рахунок.

    Відрізняється від `on_notes` трьома речами, і кожна з них — свідоме
    спрощення саме для цього випадку.

    Валюту не питаємо: у цього режиму рахунки завжди в євро. Зайвий крок
    заради поля, яке ніколи не міняється, — це крок, на якому колись
    помиляться.

    Назву набору не питаємо й у базу нічого не кладемо: сенс цього
    режиму рівно в тому, що реквізити щоразу інші. Збережений набір тут
    став би кнопкою, якою одного разу скористаються не думаючи.

    І показуємо, що саме прочитали. Бот упізнає IBAN і SWIFT за виглядом,
    а не за підписом, — отже, може й помилитись. Людина має побачити
    результат розбору до того, як він стане документом, а не після.
    """
    draft = _drafts.get(staff.tg_user_id)
    if draft is None:
        await notify.flash(bot, message.chat.id, seconds=20, text=LOST)
        return True

    notes = "\n".join(ln.strip() for ln in body.splitlines() if ln.strip())
    from fxcore.invoices import banks

    found = banks.bank(notes)
    if "iban" not in found:
        await notify.flash(
            bot, message.chat.id, seconds=30,
            text="Не нашёл IBAN. Без него контрагент не поймёт, куда "
                 "платить, поэтому счёт без него бот не соберёт.\n\n"
                 "IBAN начинается с двух букв страны и двух цифр, "
                 "например SK31 1100 0000 0026 1234 5678. Пришлите "
                 "реквизиты ещё раз.")
        return False

    draft["preset"] = Preset(label="реквизиты этого счёта", currency="EUR",
                             notes=notes)
    await _clean(bot, message, draft)

    seen = "\n".join(f"{BANK_SEEN[k]}: <b>{found[k]}</b>"
                     for k in ("iban", "swift", "bank") if k in found)
    missing = [BANK_SEEN[k] for k in ("swift", "bank") if k not in found]
    head = (f"💳 <b>Реквизиты приняты</b>\n{seen}")
    if missing:
        # Не помилка: у зразку замовника ці поля теж порожні. Але сказати
        # треба — порожній рядок у документі людина побачить уже в PDF, і
        # тоді доведеться складати рахунок заново.
        head += (f"\n<i>Не нашлось: {', '.join(missing)} — в счёте эти "
                 f"строки останутся пустыми. Если так и нужно, продолжайте; "
                 f"если нет — нажмите «Отмена» и пришлите реквизиты "
                 f"полностью.</i>")

    if not await _after_step(bot, session, staff.tg_user_id, message, draft):
        await _ask_client(bot, session, staff.tg_user_id, message, draft,
                          head=head)
    return False


async def on_label(bot: Bot, session: AsyncSession, staff, message: Message,
                   body: str) -> bool:
    """Назва набору або відмова від збереження."""
    draft = _drafts.get(staff.tg_user_id)
    if draft is None or "typed" not in draft:
        await notify.flash(bot, message.chat.id, seconds=20, text=LOST)
        return True

    preset = draft.pop("typed")
    label = body.strip()
    head = "💳 <b>Реквизиты приняты</b>"

    if label in {"-", "—"}:
        preset = replace(preset, label="разовые реквизиты")
    else:
        preset = replace(preset, label=label[:64])
        try:
            saved_id = await invoice_repo.save_preset(
                session, draft["company"].code, preset,
                by=message.from_user.full_name)
            await session.commit()
            preset = replace(preset, saved_id=saved_id)
            head = f"💳 <b>Сохранено как «{preset.label}»</b>"
        except Exception as exc:  # noqa: BLE001
            # Рахунок від цього не залежить: реквізити вже прийняті й
            # підуть у документ. Тому не падаємо, а чесно кажемо, що
            # кнопки наступного разу не буде.
            await session.rollback()
            log.error("invoice.preset_save_failed",
                      company=draft["company"].code,
                      error=f"{type(exc).__name__}: {exc}")
            head = ("💳 <b>Реквизиты приняты, но не сохранились</b>\n"
                    "<i>Счёт это не задержит, в нём они будут правильные. "
                    "Кнопки в следующий раз не появится, скажите "
                    "администратору.</i>")

    draft["preset"] = preset
    await _clean(bot, message, draft)
    if not await _after_step(bot, session, staff.tg_user_id, message, draft):
        await _ask_client(bot, session, staff.tg_user_id, message, draft,
                          head=head)
    return False


@router.callback_query(F.data == "inv:pl")
async def on_preset_list(query: CallbackQuery, session: AsyncSession,
                         bot: Bot) -> None:
    """Меню видалення збережених наборів.

    Прибирати може той самий, хто зберігає, тобто будь-який сапорт. Так
    простіше пояснити: що сам додав, те сам і прибереш. Небезпеки тут
    менше, ніж здається: видалений набір нічого не ламає, його вписують
    руками ще раз, а вже виставлені рахунки не змінюються — реквізити в
    них надруковані в документі.
    """
    draft = _drafts.get(query.from_user.id)
    if draft is None or "company" not in draft:
        await query.answer(LOST, show_alert=True)
        return

    saved = [p for p in draft.get("choices", ()) if p.saved_id]
    rows = [[InlineKeyboardButton(text=f"🗑 {p.label[:36]}",
                                  callback_data=f"inv:pd:{p.saved_id}")]
            for p in saved]
    rows.append([InlineKeyboardButton(text="← Назад к выбору реквизитов",
                                      callback_data="inv:pb")])

    _reuse(query.message)
    await _screen(
        query.message,
        "🗑 <b>Какие реквизиты убрать из списка?</b>\n"
        "<i>Нажмите на те, которые больше не нужны. Они пропадут из кнопок "
        "у всех, кто выставляет счета. Уже выставленные счета это не "
        "меняет: там реквизиты напечатаны прямо в документе.\n\n"
        "Из companies.yml бот ничего убрать не может, те правит "
        "администратор на сервере, поэтому их здесь нет.</i>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    await query.answer()


@router.callback_query(F.data.startswith("inv:pd:"))
async def on_preset_drop(query: CallbackQuery, session: AsyncSession,
                         bot: Bot) -> None:
    draft = _drafts.get(query.from_user.id)
    if draft is None or "company" not in draft:
        await query.answer(LOST, show_alert=True)
        return

    gone = await invoice_repo.forget_preset(
        session, int(query.data[len("inv:pd:"):]))
    await session.commit()

    _reuse(query.message)
    if gone is None:
        await notify.flash(bot, query.message.chat.id, seconds=15,
                           text="Этих реквизитов уже нет в списке: их убрал "
                                "кто-то другой.")
    else:
        await notify.flash(
            bot, query.message.chat.id, seconds=25,
            text=f"Убрал из списка «{gone.label}»:\n{gone.notes}\n\n"
                 f"Если это вышло случайно, впишите их вручную на следующем "
                 f"шаге и сохраните под тем же названием.")

    await _ask_preset(bot, session, query.from_user.id, query.message,
                      draft)
    await query.answer()


@router.callback_query(F.data == "inv:pb")
async def on_preset_back(query: CallbackQuery, session: AsyncSession,
                         bot: Bot) -> None:
    draft = _drafts.get(query.from_user.id)
    if draft is None or "company" not in draft:
        await query.answer(LOST, show_alert=True)
        return
    _reuse(query.message)
    await _ask_preset(bot, session, query.from_user.id, query.message,
                      draft)
    await query.answer()


# ─────────────────────────── платник ───────────────────────────


async def _ask(bot: Bot, session: AsyncSession, user_id: int,
               message: Message, draft: dict, *, kind: str, text: str,
               markup=None) -> None:
    """Задати наступне питання й запам'ятати, чого чекаємо.

    `markup` потрібен там, звідки є куди повернутись. За замовчуванням це
    сама лише «Отмена»: більшість кроків ідуть один за одним, і «назад» у
    них означало б відкотити те, що людина щойно вписала.
    """
    sent = await _screen(message, text, reply_markup=markup or cancel_markup())
    draft["prompt"] = sent.message_id if sent else None
    await staff_repo.set_state(session, user_id, kind,
                               deal_id=draft.get("deal_id"),
                               prompt_msg_id=draft.get("prompt"))
    await session.commit()


# ─────────────── один екран замість драбинки ───────────────
#
# Доти кожен дотик видаляв повідомлення бота й надсилав нове. На слабкому
# інтернеті й на віртуалці це виглядало як миготіння: екран зникав, чат
# стрибав, і лише потім з'являвся новий. Тепер бот міняє те саме
# повідомлення на місці. Видаляє й надсилає заново лише там, де інакше
# не можна: коли на місці тексту має стати файл.

_REUSE: ContextVar[tuple[int, int] | None] = ContextVar("inv_reuse",
                                                        default=None)
# Повідомлення, які за цей дотик стали новим екраном. Їх не видаляти.
_KEPT: ContextVar[frozenset] = ContextVar("inv_kept", default=frozenset())


def start_text_step() -> None:
    _REUSE.set(None)
    _KEPT.set(frozenset())


def kept(msg_id: int) -> bool:
    return msg_id in _KEPT.get()


def _reuse(message: Message) -> None:
    """Наступний екран стане на місце цього повідомлення."""
    _REUSE.set((message.chat.id, message.message_id))


async def _screen(message: Message, text: str, reply_markup=None):
    """Показати екран: замінити попередній, якщо він є, інакше надіслати."""
    spot = _REUSE.get()
    if spot is not None:
        _REUSE.set(None)
        chat_id, msg_id = spot
        try:
            await message.bot.edit_message_text(
                chat_id=chat_id, message_id=msg_id, text=text,
                reply_markup=reply_markup, disable_web_page_preview=True)
            _KEPT.set(_KEPT.get() | {msg_id})
            return SimpleNamespace(message_id=msg_id)
        except TelegramBadRequest as exc:
            if "not modified" in str(exc):
                _KEPT.set(_KEPT.get() | {msg_id})
                return SimpleNamespace(message_id=msg_id)
            # Файл замість тексту, задавнене повідомлення тощо: по-старому.
            await notify.delete(message.bot, chat_id, msg_id)
        except Exception as exc:  # noqa: BLE001
            log.warning("invoice.screen_edit_failed", error=str(exc))
            await notify.delete(message.bot, chat_id, msg_id)
    return await message.answer(text, reply_markup=reply_markup)


async def drop_leftover(bot: Bot) -> None:
    """Екран, який ніхто не замінив, прибрати, як і раніше."""
    spot = _REUSE.get()
    if spot is not None:
        _REUSE.set(None)
        await notify.delete(bot, *spot)


async def _leftover_mw(handler, event, data):
    _REUSE.set(None)
    _KEPT.set(frozenset())
    try:
        return await handler(event, data)
    finally:
        await drop_leftover(data["bot"])


router.callback_query.middleware(_leftover_mw)


async def _clean(bot: Bot, message: Message, draft: dict) -> None:
    """Прибрати питання й відповідь.

    Робимо самі, бо загальне прибирання в private.py спрацьовує лише на
    завершеному діалозі, а тут кроків п'ять. Без цього в чаті осідає
    драбинка з питань і відповідей.
    """
    if draft.get("prompt"):
        # Питання не видаляємо, а міняємо на наступне (див. _screen).
        _REUSE.set((message.chat.id, draft["prompt"]))
    await notify.delete(bot, message.chat.id, message.message_id)



async def _chat_clients(session: AsyncSession,
                        draft: dict) -> list[tuple[str, str]]:
    """Платники, яких уже виставляли з чату цієї заявки.

    Порожній список — нормальний стан, а не помилка: заявку могли
    видалити, чат могли не завести, а першому рахунку клієнта історії
    взятись просто нізвідки.
    """
    if not draft.get("deal_id"):
        return []
    deal = await deal_repo.get_by_id(session, draft["deal_id"])
    if deal is None or deal.chat_id is None:
        return []
    return await invoice_repo.recent_clients(session, limit=CLIENTS_SHOWN,
                                             chat_id=deal.chat_id)


async def _ask_client(bot: Bot, session: AsyncSession, user_id: int,
                      message: Message, draft: dict, *, head: str) -> None:
    """Кому виставляємо — одним екраном: і список, і поле для нового.

    Тут було два екрани: спершу список збережених платників із кнопкою
    «Новый плательщик», і лише після неї — поле, куди вписувати. Тобто
    найчастіша дія в цьому кроці коштувала зайвого дотику й зайвого
    екрана, а сам екран не робив нічого, крім переходу до наступного.

    Тепер бот чекає обидва способи одночасно: натиснути на знайомого
    платника в списку або одразу надіслати дані нового. Список тут не
    зайвий — другий рахунок тому самому контрагенту звичайна річ, і
    набирати п'ять рядків заново немає сенсу. Береться він із журналу
    виставленого: там уже є і назва, і рядки, причому саме ті, що пішли
    в документ, а не ті, які колись вписали в окрему довідку.
    """
    query = draft.get("client_query", "")

    # Якщо цьому клієнту вже виставляли — показуємо тільки його платників.
    #
    # Контрагент належить клієнтові, а не нам: у одному чаті з рахунку в
    # рахунок ходять ті самі двоє-троє. Спільний список із дванадцяти
    # чужих імен серед них нічого не додає, зате в ньому легко натиснути
    # не те — а платник іде в документ, який побачить контрагент.
    #
    # Спільний список показуємо тоді, коли своїх ще немає: перший рахунок
    # клієнта. І він завжди лишається досяжним кнопкою «Найти
    # плательщика» — буває, що того самого контрагента заводили в іншому
    # чаті, і набирати п'ять рядків заново безглуздо.
    #
    # У пошуку нічого не звужуємо: людина вже сказала, кого шукає.
    mine: list[tuple[str, str]] = []
    if not query:
        mine = await _chat_clients(session, draft)

    known = mine or await invoice_repo.recent_clients(
        session, limit=CLIENTS_SHOWN, like=query)
    draft["clients"] = known

    # По дві кнопки в рядок. Контрагентів стає десятки, і стовпчик із
    # тринадцяти кнопок це вже екран із гаком: замовник сказав, що в
    # такому списку шукати неможливо. Назви коротші за сімнадцять
    # символів Telegram у півширини вміщає; довші обрізає, і це
    # прийнятно — вони однаково відрізняються початком.
    rows: list[list[InlineKeyboardButton]] = []
    pair: list[InlineKeyboardButton] = []
    for i, (name, _) in enumerate(known):
        pair.append(InlineKeyboardButton(text=f"🏢 {name[:17]}",
                                         callback_data=f"inv:k:{i}"))
        if len(pair) == 2:
            rows.append(pair)
            pair = []
    if pair:
        rows.append(pair)

    rows.append([InlineKeyboardButton(text="🔍 Найти плательщика",
                                      callback_data="inv:kf")]
                if not query else
                [InlineKeyboardButton(text="← Показать всех",
                                      callback_data="inv:ka")])
    rows.append([CANCEL])

    if query:
        known_hint = (f"Показаны те, в чьём названии есть «{query}»: "
                      f"{len(known)}.\n\n" if known else
                      f"По запросу «{query}» никого не нашлось.\n\n")
    elif mine:
        known_hint = ("Под этим сообщением — плательщики этого клиента. "
                      "Нажмите на нужного, и бот подставит название и все "
                      "строки из прошлого счёта.\n"
                      "Плательщика из другого чата найдёт кнопка «Найти "
                      "плательщика».\n\n")
    elif known:
        known_hint = ("Этому клиенту счетов ещё не было, поэтому под "
                      "сообщением — последние плательщики. Нажмите на "
                      "нужного, и бот подставит название и все строки из "
                      "прошлого счёта.\n\n")
    else:
        known_hint = ""

    await _ask(bot, session, user_id, message, draft,
               kind="inv_client",
               markup=InlineKeyboardMarkup(inline_keyboard=rows),
               text=f"{head}\n"
                    f"<i>Кому выставляем счёт?\n\n"
                    f"{known_hint}"
                    f"Нового пришлите одним сообщением, каждую строку с "
                    f"новой. Первой строкой — название компании или имя "
                    f"человека так, как оно должно стоять в документе. "
                    f"Всё, что ниже, бот напечатает под ним слово в слово:"
                    f"\n\n"
                    f"Seaside Imports LLC\n"
                    f"Company number: 00000000\n"
                    f"Company address: 5 Harbour Road, Valletta, Malta\n"
                    f"info@seaside-imports.example\n\n"
                    f"Под названием влезает пять строк, дальше начинается "
                    f"таблица.</i>")


@router.callback_query(F.data == "inv:kf")
async def on_client_search(query: CallbackQuery, session: AsyncSession,
                           bot: Bot) -> None:
    """Спитати, кого шукаємо серед платників."""
    draft = _drafts.get(query.from_user.id)
    if draft is None or "preset" not in draft:
        await query.answer(LOST, show_alert=True)
        return

    _reuse(query.message)
    await _ask(bot, session, query.from_user.id, query.message, draft,
               markup=InlineKeyboardMarkup(inline_keyboard=[
                   [InlineKeyboardButton(text="← Назад к списку",
                                         callback_data="inv:ka")],
                   [CANCEL]]),
               kind="inv_find",
               text="🔍 <b>Найти плательщика</b>\n"
                    "<i>Напишите кусок названия — хоть пару букв. Бот "
                    "покажет всех, у кого они встречаются, и дальше "
                    "выбираете кнопкой.</i>")
    await query.answer()


# Що вважати пошуковим запитом, а що — даними платника.
#
# Запит це пара літер: «sea», «lux». Дані платника — кілька рядків із
# назвою, адресою й реєстраційним номером. Вставити друге в поле пошуку
# легко: екран пошуку й екран вводу схожі, а людина просто копіює блок
# із листа.
#
# Поки бот не розрізняв їх, вставлений блок ставав запитом, і відповідь
# була «никого не нашлось» — тобто бот робив вигляд, що шукав, хоча його
# просили завести нового платника.
SEARCH_MAX_LINES = 1
SEARCH_MAX_CHARS = 60


def _looks_like_data(text: str) -> bool:
    """Це дані платника, а не пошуковий запит."""
    lines = [ln for ln in (text or "").splitlines() if ln.strip()]
    return len(lines) > SEARCH_MAX_LINES or len(text.strip()) > SEARCH_MAX_CHARS


async def on_client_find(bot: Bot, session: AsyncSession, staff,
                         message: Message, body: str) -> bool:
    draft = _drafts.get(staff.tg_user_id)
    if draft is None or "preset" not in draft:
        await notify.flash(bot, message.chat.id, seconds=20, text=LOST)
        return True

    # Вставили дані замість запиту — приймаємо їх як дані. Відповідати
    # «никого не нашлось» на блок із назвою й адресою означає відповісти
    # не на те, що в людини в голові.
    if _looks_like_data(body):
        draft.pop("client_query", None)
        return await on_client(bot, session, staff, message, body)

    draft["client_query"] = body.strip()[:40]
    await _clean(bot, message, draft)
    await _ask_client(bot, session, staff.tg_user_id, message, draft,
                      head=f"💳 <b>{draft['preset'].label}</b>")
    return False


@router.callback_query(F.data == "inv:ke")
async def on_client_edit(query: CallbackQuery, session: AsyncSession,
                         bot: Bot) -> None:
    """Виправити рядки під назвою платника, не міняючи саму назву.

    Дані підставляються з минулого рахунка цього контрагента. Якщо туди
    колись записали не те — приклад із підказки, стару адресу, пошту з
    описки, — помилка їде за ним у кожен наступний рахунок, і єдиним
    виходом було завести другого платника з тією ж назвою.

    Виправлене тут потрапляє в документ одразу, а наступного разу бот
    підставить уже його: у списку платників він бере рядки з найсвіжішого
    рахунка.
    """
    draft = _drafts.get(query.from_user.id)
    if draft is None or "client_name" not in draft:
        await query.answer(LOST, show_alert=True)
        return

    now = draft.get("client_details") or "<i>сейчас пусто</i>"
    _reuse(query.message)
    await _ask(bot, session, query.from_user.id, query.message, draft,
               markup=InlineKeyboardMarkup(inline_keyboard=[
                   [InlineKeyboardButton(text="← Оставить как есть",
                                         callback_data="inv:kk")],
                   [CANCEL]]),
               kind="inv_details",
               text=f"✏️ <b>{draft['client_name']}</b>\n"
                    f"<i>Сейчас под названием стоит:</i>\n"
                    f"<code>{now}</code>\n\n"
                    f"<i>Пришлите новые строки одним сообщением — они "
                    f"заменят старые. Название плательщика останется тем "
                    f"же.\n\n"
                    f"Исправленное попадёт и в этот счёт, и во все "
                    f"следующие: в список плательщиков бот берёт данные "
                    f"из самого свежего счёта.</i>")
    await query.answer()


async def on_client_details(bot: Bot, session: AsyncSession, staff,
                            message: Message, body: str) -> bool:
    """Нові рядки під назвою платника."""
    draft = _drafts.get(staff.tg_user_id)
    if draft is None or "client_name" not in draft:
        await notify.flash(bot, message.chat.id, seconds=20, text=LOST)
        return True

    details = [ln.strip() for ln in (body or "").splitlines() if ln.strip()]
    if not details:
        await notify.flash(bot, message.chat.id, seconds=15,
                           text="Пусто. Пришлите строки или нажмите "
                                "«Оставить как есть».")
        return False

    draft["client_details"] = "\n".join(details)[:800]
    await _clean(bot, message, draft)
    if not await _after_step(bot, session, staff.tg_user_id, message, draft):
        await _ask_total(bot, session, staff.tg_user_id, message, draft,
                         head=f"🧾 <b>{draft['client_name']}</b>")
    return False


@router.callback_query(F.data == "inv:kk")
async def on_client_keep(query: CallbackQuery, session: AsyncSession,
                         bot: Bot) -> None:
    """Передумали правити — повертаємось до суми."""
    draft = _drafts.get(query.from_user.id)
    if draft is None or "client_name" not in draft:
        await query.answer(LOST, show_alert=True)
        return

    _reuse(query.message)
    if not await _after_step(bot, session, query.from_user.id,
                             query.message, draft):
        await _ask_total(bot, session, query.from_user.id, query.message,
                         draft, head=f"🧾 <b>{draft['client_name']}</b>")
    await query.answer()


@router.callback_query(F.data == "inv:ka")
async def on_client_all(query: CallbackQuery, session: AsyncSession,
                        bot: Bot) -> None:
    """Скинути пошук і показати весь список."""
    draft = _drafts.get(query.from_user.id)
    if draft is None or "preset" not in draft:
        await query.answer(LOST, show_alert=True)
        return

    draft.pop("client_query", None)
    _reuse(query.message)
    await _ask_client(bot, session, query.from_user.id, query.message, draft,
                      head=f"💳 <b>{draft['preset'].label}</b>")
    await query.answer()


@router.callback_query(F.data.startswith("inv:k:"))
async def on_known_client(query: CallbackQuery, session: AsyncSession,
                          bot: Bot) -> None:
    """Обрали платника зі списку.

    Гілка «новий» звідси пішла: дані нового платника тепер надсилають
    текстом прямо на цьому ж екрані. Кнопка могла лишитись на вже
    надісланому повідомленні, тому відповідаємо на неї підказкою, а не
    мовчанням.
    """
    draft = _drafts.get(query.from_user.id)
    if draft is None or "preset" not in draft:
        await query.answer(LOST, show_alert=True)
        return

    choice = query.data[len("inv:k:"):]
    if choice == "new":
        await query.answer("Отдельная кнопка больше не нужна: пришлите "
                           "данные плательщика сообщением прямо сюда.",
                           show_alert=True)
        return

    _reuse(query.message)

    try:
        name, details = draft["clients"][int(choice)]
    except (ValueError, IndexError, KeyError):
        await query.answer("Этого плательщика больше нет в списке. Откройте "
                           "выбор заново.", show_alert=True)
        return

    draft["client_name"] = name
    draft["client_details"] = details

    # Дані підставлені, але не мовчки: показуємо їх цілком і даємо
    # виправити. Реєстрація, адреса й пошта у контрагента міняються, а
    # рахунок із торішньою адресою виглядає так само впевнено, як із
    # правильною.
    if await _after_step(bot, session, query.from_user.id, query.message,
                         draft):
        await query.answer()
        return

    await _ask_total(bot, session, query.from_user.id, query.message, draft,
                     head=f"🏢 <b>{name}</b>\n"
                          f"{details or '<i>без дополнительных строк</i>'}\n"
                          f"<i>Данные из прошлого счёта. Если что-то "
                          f"изменилось, нажмите «Отмена» и начните заново, "
                          f"выбрав «Новый плательщик».</i>")
    await query.answer()


async def on_client(bot: Bot, session: AsyncSession, staff, message: Message,
                    body: str) -> bool:
    """Назва платника. False означає «крок не останній, чекаємо далі»."""
    draft = _drafts.get(staff.tg_user_id)
    if draft is None:
        # Мовчки ковтати не можна: людина щойно вставила дані й має
        # знати, чому нічого не сталось. Чернетка гине при перезапуску
        # бота, і ззовні це виглядає точнісінько як поломка.
        await notify.flash(bot, message.chat.id, seconds=20, text=LOST)
        return True

    lines = [ln.strip() for ln in (body or "").splitlines() if ln.strip()]
    if not lines or len(lines[0]) < 2:
        await notify.flash(bot, message.chat.id, seconds=15,
                           text="Первой строкой должно стоять название "
                                "плательщика — так, как оно должно стоять "
                                "в счёте.")
        return False

    name, details = lines[0], lines[1:]

    # Перевіряємо тут, а не при складанні PDF. Складання впаде з тим
    # самим поясненням, але станеться це через п'ять кроків, коли людина
    # вже забула, що саме вставляла. Сказати одразу дешевше.
    # Рахуємо рядки так само, як їх рахуватиме верстка: після перенесення
    # по ширині. Раніше тут рахувались надіслані рядки, і довга адреса,
    # яка розтягувалась на два, проходила перевірку — а падало вже на
    # складанні PDF, за п'ять кроків звідси.
    # Питаємо саму верстку, чи влізе, а не рахуємо рядки числом. Ліміту
    # в рядках більше немає: блок підбирає собі кегль, і шість коротких
    # рядків уміщаються, а чотири довгі можуть не вміститись.
    if invoices.layout.bill_fit("\n".join(details)) is None:
        got = len(invoices.layout.bill_lines(
            "\n".join(details), invoices.layout.BILL_FIT[-1][0]))
        await notify.flash(
            bot, message.chat.id, seconds=35,
            text=f"Данные плательщика не помещаются: получается {got} "
                 f"строк, а дальше начинается таблица. Бот уже уменьшил "
                 f"шрифт настолько, насколько можно.\n\nПришлите ещё раз "
                 f"покороче — обычно хватает свести адрес в одну строку "
                 f"или убрать лишнюю ссылку.")
        return False

    draft["client_name"] = name[:255]
    draft["client_details"] = "\n".join(details)[:800]

    await _clean(bot, message, draft)
    if not await _after_step(bot, session, staff.tg_user_id, message, draft):
        await _ask_total(bot, session, staff.tg_user_id, message, draft,
                          head=f"🧾 <b>{name}</b>")
    return False


LINES_HINT = (
    "🧾 {head}\n"
    "<b>Позиции счёта</b>\n"
    "<i>Пришлите их одним сообщением, по одной в строке.\n\n"
    "<b>Проще всего — скопировать таблицу целиком</b> и вставить как есть: "
    "название, цена, количество, сумма. Шапку таблицы можно не убирать.\n\n"
    "Если таблицы нет, хватит трёх полей — название, цена, количество; "
    "сумму бот посчитает сам. Разделять можно вертикальной чертой, точкой "
    "с запятой или табуляцией.\n\n"
    "<b>Порядок всегда один: сначала цена, потом количество.</b> Бот его "
    "не угадывает — 13 штук по 134 и 134 штуки по 13 дают один и тот же "
    "итог, и различить их по числам невозможно.\n\n"
    "Выглядит это так:</i>\n"
    "<code>Microsoft Windows 11 Pro | 134.99 | 13 | 1754.87\n"
    "Microsoft Project 2021 Professional | 772.49 | 2</code>\n"
    "<i>Запятая и точка в цене равнозначны: 134,99 и 134.99 — одно и то "
    "же. Всё разобранное бот покажет на проверку до того, как это станет "
    "документом.</i>"
)


async def on_lines(bot: Bot, session: AsyncSession, staff, message: Message,
                   body: str) -> bool:
    """Позиції рахунка, вписані оператором."""
    draft = _drafts.get(staff.tg_user_id)
    if draft is None:
        await notify.flash(bot, message.chat.id, seconds=20, text=LOST)
        return True

    try:
        lines = invoices.nomenclature.parse(body)
    except invoices.nomenclature.LineError as exc:
        # Текст помилки вже каже, у якому рядку й що не так. Повторювати
        # підказку цілком не треба — вона висить вище тим самим екраном.
        await notify.flash(bot, message.chat.id, seconds=45, text=str(exc))
        return False

    draft["lines"] = lines
    draft["total"] = invoices.nomenclature.total(lines)
    await _clean(bot, message, draft)

    if not await _after_step(bot, session, staff.tg_user_id, message, draft):
        if _has_footnote(draft["company"]):
            await _ask_footnote(bot, session, staff.tg_user_id, message, draft)
        else:
            await _preview(bot, session, staff.tg_user_id, message, draft)
    return False


def _has_footnote(company) -> bool:
    """Чи є в бланку цієї компанії місце під рядок «Payment according …».

    Питати рядок, якого документ не надрукує, гірше, ніж не питати: людина
    вписує, бот запам'ятовує, а в рахунку порожньо — так і було з ARC.
    """
    from fxcore.invoices import banner
    prof = banner.PROFILES.get(company.layout)
    return prof is not None and prof.footnote_at is not None


async def _ask_footnote(bot: Bot, session: AsyncSession, user_id: int,
                        message: Message, draft: dict) -> None:
    """Рядок під таблицею — підстава платежу.

    Раніше його набирали щоразу руками. Рядок при цьому місяцями той
    самий: номер договору й дата міняються раз на квартал, а набирати
    доводилось на кожен рахунок. Один зайвий символ у номері договору —
    і контрагент платить за документом, якого не існує.

    Тому вже використані рядки стоять кнопками, а набрати новий можна
    завжди. Вибір лишається за людиною: кнопка нічого не підставляє сама.
    """
    # Рядок цієї пари — нашої компанії й цього платника. І більше нічий.
    #
    # Спершу бот пропонував останні використані, які б вони не були, і
    # новому платникові підставлявся номер чужого договору. Потім ключем
    # став сам платник — і номер договору з однією нашою компанією
    # підставлявся в рахунок від іншої. Договір підписують двоє, отже й
    # ключ із двох.
    mine = await saved_repo.for_label(
        session, saved_repo.INVOICE_NOTE,
        saved_repo.pair(draft["company"].code, draft.get("client_name", "")))
    draft["notes_seen"] = [mine] if mine else []

    rows: list[list[InlineKeyboardButton]] = []
    if mine:
        rows.append([InlineKeyboardButton(text=f"📄 {_crop(mine.body, 56)}",
                                          callback_data="inv:nu:0")])
    rows.append([InlineKeyboardButton(text="Пропустить, строка не нужна",
                                      callback_data="inv:nn")])
    rows.append([CANCEL])

    known = ("Строка под этим сообщением — та, которой вы пользовались для "
             "этого плательщика с этой компанией. Нажмите её или пришлите "
             "другую, она запомнится вместо старой."
             if mine else
             "Для этого плательщика с этой компанией строки ещё не было. "
             "Пришлите её — бот запомнит её именно за этой парой, и в "
             "следующий раз она будет стоять кнопкой.")
    await _ask(bot, session, user_id, message, draft,
               kind="inv_note",
               markup=InlineKeyboardMarkup(inline_keyboard=rows),
               text=f"📄 <b>Строка под таблицей</b>\n"
                    f"<i>Это то, что в их счетах стоит под суммой — "
                    f"основание платежа. Например:</i>\n"
                    f"<code>Payment according Sales and Purchase Agreement "
                    f"No. 2026-03/14 dated 12.03.2026</code>\n"
                    f"<i>{known} Бот напечатает её слово в слово.</i>")




def _crop(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else f"{text[:limit - 1]}…"


@router.callback_query(F.data.startswith("inv:nu:"))
async def on_footnote_pick(query: CallbackQuery, session: AsyncSession,
                           bot: Bot) -> None:
    """Взяти рядок, яким уже користувались."""
    draft = _drafts.get(query.from_user.id)
    if draft is None:
        await query.answer(LOST, show_alert=True)
        return
    try:
        note = draft["notes_seen"][int(query.data[len("inv:nu:"):])]
    except (ValueError, IndexError, KeyError):
        await query.answer("Этой строки больше нет. Пришлите её текстом.",
                           show_alert=True)
        return

    draft["footnote"] = note.body
    await saved_repo.touch(session, note.id)
    await session.commit()
    _reuse(query.message)
    await _preview(bot, session, query.from_user.id, query.message, draft)
    await query.answer()


async def on_footnote(bot: Bot, session: AsyncSession, staff, message: Message,
                      body: str) -> bool:
    draft = _drafts.get(staff.tg_user_id)
    if draft is None:
        await notify.flash(bot, message.chat.id, seconds=20, text=LOST)
        return True

    note = body.strip()[:300]
    draft["footnote"] = note

    # Запам'ятовуємо мовчки, без питання «зберегти?».
    #
    # Питати тут нема про що: рядок уже надрукується в документі, і
    # єдине, що дає збереження, — кнопка наступного разу. Зайве питання
    # на кроці, який і так необовʼязковий, люди просто перестають читати.
    #
    # Ключ — пара «наша компанія + платник», а не сам рядок. Договір
    # підписують двоє, і той самий платник працює з кількома нашими
    # компаніями: номер у кожної з ним свій. Та сама пара оновлює свій
    # рядок, а не заводить другий.
    who = saved_repo.pair(draft["company"].code, draft.get("client_name", ""))
    if note and who:
        try:
            await saved_repo.save(session, saved_repo.INVOICE_NOTE,
                                  label=who, body=note)
            await session.commit()
        except Exception as exc:  # noqa: BLE001
            # Рахунок від цього не залежить: рядок уже в чернетці.
            await session.rollback()
            log.error("invoice.note_save_failed",
                      error=f"{type(exc).__name__}: {exc}")

    await _clean(bot, message, draft)
    await _preview(bot, session, staff.tg_user_id, message, draft)
    return False


@router.callback_query(F.data == "inv:fn")
async def on_footnote_edit(query: CallbackQuery, session: AsyncSession,
                           bot: Bot) -> None:
    """Змінити чи додати рядок під таблицею з екрана перевірки.

    Доти його можна було вписати лише один раз — у ході діалогу. На
    переробленому рахунку («Переделать») цього кроку немає зовсім, тож
    рядок, який був у першій версії, зникав, і повернути його було нічим.
    """
    draft = _drafts.get(query.from_user.id)
    if draft is None:
        await query.answer(LOST, show_alert=True)
        return
    _reuse(query.message)
    await _ask_footnote(bot, session, query.from_user.id, query.message, draft)
    await query.answer()


@router.callback_query(F.data == "inv:nn")
async def on_footnote_skip(query: CallbackQuery, session: AsyncSession,
                           bot: Bot) -> None:
    draft = _drafts.get(query.from_user.id)
    if draft is None:
        await query.answer(LOST, show_alert=True)
        return
    draft["footnote"] = ""
    _reuse(query.message)
    await _preview(bot, session, query.from_user.id, query.message, draft)
    await query.answer()


async def on_kind_text(bot: Bot, session: AsyncSession, staff,
                       message: Message, body: str) -> bool:
    """Написали текст замість вибору «что в счёте» — підказати кнопки."""
    await notify.flash(bot, message.chat.id, seconds=12,
                       text="Выберите кнопкой выше, что будет в счёте.")
    await notify.delete(bot, message.chat.id, message.message_id)
    return False


@router.callback_query(F.data.startswith("inv:it:"))
async def on_items_kind(query: CallbackQuery, session: AsyncSession,
                        bot: Bot) -> None:
    """Вибір «ПО Microsoft» / «Разработка» для компанії з items: choice."""
    draft = _drafts.get(query.from_user.id)
    if draft is None or "company" not in draft:
        await query.answer(LOST, show_alert=True)
        return
    kind = query.data[len("inv:it:"):]
    draft["company"] = replace(draft["company"],
                               items="lines" if kind == "lines" else "single")
    if kind != "lines":
        draft.pop("lines", None)
    _reuse(query.message)
    await _ask_total(bot, session, query.from_user.id, query.message, draft,
                     head=draft.get("choice_head") or "🧾 Счёт")
    await query.answer()


async def _ask_total(bot: Bot, session: AsyncSession, user_id: int,
                     message: Message, draft: dict, *, head: str) -> None:
    """Останнє питання: сума або перелік позицій.

    Розвилка стоїть тут, а не в тих, хто викликає. Спершу я зробив
    навпаки — окрему функцію, яку мали викликати замість цієї, — і
    пропустив два виклики з чотирьох. Зовні це виглядало так: вибираєш
    компанію з номенклатурою, обираєш платника кнопкою зі списку, і бот
    питає суму, ніби нічого не змінилось.

    Один вхід робить таку помилку неможливою: хоч звідки прийшли, вибір
    способу відбудеться.

    Підказка про суму заявки стоїть саме тут, а не раніше: людина бачить
    її в момент, коли набирає число, а не за три кроки до того.
    """
    # Компанія з вибором (items: choice, 08.11 — Vertex): спершу питаємо,
    # що в рахунку. Обране підставляємо в компанію чернетки, і далі все
    # іде звичайним шляхом — як «single» або як «lines».
    if draft["company"].items == "choice":
        draft["choice_head"] = head
        await _ask(bot, session, user_id, message, draft,
                   kind="inv_kind",
                   markup=InlineKeyboardMarkup(inline_keyboard=[
                       [InlineKeyboardButton(
                           text=draft["company"].choice_lines,
                           callback_data="inv:it:lines")],
                       [InlineKeyboardButton(
                           text=draft["company"].choice_single,
                           callback_data="inv:it:single")],
                       *BACK_TO_CLIENT.inline_keyboard]),
                   text=f"{head}\n<i>Что в счёте?</i>")
        return

    # Номенклатура: позиції вписує оператор, і сума складеться з них.
    if draft["company"].items == "lines":
        await _ask(bot, session, user_id, message, draft,
                   markup=BACK_TO_CLIENT, kind="inv_lines",
                   text=LINES_HINT.format(head=head.replace("🧾 ", "")))
        return

    guess = draft.get("amount")
    hint = ""
    markup = BACK_TO_CLIENT
    if guess is not None:
        hint = (f"\n<i>В заявке стоит {invoices.render.money(guess)}. Это "
                f"сумма сделки, а не обязательно сумма счёта. Если она та "
                f"самая — нажмите кнопку; если нет — напишите нужную.</i>")

        # Кнопка, а не автоматична підстановка. Бот справді знає суму
        # заявки, і набирати її руками щоразу безглуздо — але сума
        # рахунка й сума угоди збігаються не завжди, і мовчазна
        # підстановка означала б, що одного разу в документ поїде не те
        # число, а помітить це контрагент. Один дотик лишає рішення за
        # людиною й нічого їй не коштує.
        markup = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(
                text=f"✅ {invoices.render.money(guess)} "
                     f"{draft['preset'].currency}",
                callback_data="inv:am")],
            *BACK_TO_CLIENT.inline_keyboard,
        ])

    await _ask(bot, session, user_id, message, draft,
               markup=markup,
               kind="inv_total",
               text=f"{head}\n<b>Сумма счёта в "
                    f"{draft['preset'].currency}</b>{hint}")


@router.callback_query(F.data == "inv:am")
async def on_amount_from_deal(query: CallbackQuery, session: AsyncSession,
                              bot: Bot) -> None:
    """Взяти суму з заявки одним дотиком."""
    draft = _drafts.get(query.from_user.id)
    if draft is None or draft.get("amount") is None:
        await query.answer(LOST, show_alert=True)
        return

    draft["total"] = draft["amount"]
    _reuse(query.message)
    await _preview(bot, session, query.from_user.id, query.message, draft)
    await query.answer()


@router.callback_query(F.data == "inv:kb")
async def on_back_to_client(query: CallbackQuery, session: AsyncSession,
                            bot: Bot) -> None:
    """Повернення до вибору платника з кроку суми.

    Та сама причина, що й на даті: платника обирають одним дотиком по
    списку, тобто промахнутись тут найлегше. Без цієї кнопки виправлення
    коштувало б усього рахунка.
    """
    draft = _drafts.get(query.from_user.id)
    if draft is None or "preset" not in draft:
        await query.answer(LOST, show_alert=True)
        return

    _reuse(query.message)
    await _ask_client(bot, session, query.from_user.id, query.message, draft,
                      head=f"💳 <b>{draft['preset'].label}</b> · счёт в "
                           f"{draft['preset'].currency}")
    await query.answer()


async def on_total(bot: Bot, session: AsyncSession, staff, message: Message,
                   body: str) -> bool:
    """Сума. Далі передперегляд із розкладкою на дві позиції."""
    draft = _drafts.get(staff.tg_user_id)
    if draft is None:
        # Мовчки ковтати не можна: людина щойно вставила дані й має
        # знати, чому нічого не сталось. Чернетка гине при перезапуску
        # бота, і ззовні це виглядає точнісінько як поломка.
        await notify.flash(bot, message.chat.id, seconds=20, text=LOST)
        return True

    total, error = parse_field("from_amount", body)
    if error or total is None or total <= 0:
        await notify.flash(bot, message.chat.id, seconds=15,
                           text=error or "Сумма должна быть больше нуля.")
        return False

    draft["total"] = total
    await _clean(bot, message, draft)
    # Рядок під таблицею — і в рахунках із сумою, якщо бланк його має
    # (VERTEX). Доти його питали лише після позицій номенклатури, і в
    # рахунках «на суму» «Payment according …» не з'являвся ніде.
    if (_has_footnote(draft["company"]) and "footnote" not in draft
            and not draft.pop("editing", False)):
        await _ask_footnote(bot, session, staff.tg_user_id, message, draft)
        return False
    await _preview(bot, session, staff.tg_user_id, message, draft)
    return True


# ─────────────────────── дата, номер, підсумок ───────────────────────


def _issued(draft: dict):
    """Дата рахунка: вписана руками або сьогоднішня."""
    return draft.get("issued_on") or invoice_repo.today()


async def _preview(bot: Bot, session: AsyncSession, user_id: int,
                   message: Message, draft: dict) -> None:
    """Передперегляд — і єдиний екран правок.

    Спершу тут були тільки дата й номер, а решту доводилось проходити
    діалогом спочатку. Потім виявилось, що переробити готовий рахунок і
    виправити його перед створенням — це та сама дія: і там, і там треба
    підмінити одне поле з чотирьох. Тому всі чотири стоять тут, а
    «Переделать» на вже виставленому рахунку відкриває цей самий екран із
    підставленими даними.

    Дата й номер окремими кроками діалогу були б зайвими: у переважній
    більшості рахунків обидва беруться з годинника й лічильника. А кнопка
    тут нічого не коштує тому, хто нею не користується.
    """
    company, preset = draft["company"], draft["preset"]
    money = invoices.render.money
    day = _issued(draft)

    # Що показати в тілі: перелік позицій, одну позицію з довідника чи
    # розкладку суми на дві.
    if draft.get("lines"):
        body = invoices.nomenclature.human(draft["lines"], preset.currency,
                                           money)
    elif company.items == "single":
        # Опис лежить у довіднику й у рахунку йде цілим абзацом. Тут
        # показуємо початок: людині треба впізнати позицію, а не вичитати
        # її — повний текст вона побачить у готовому PDF.
        one = " ".join(company.item_1.split())
        if len(one) > 160:
            one = f"{one[:157]}…"
        body = f"1. {one}: {money(draft['total'])}"
    else:
        quantity, item_1, item_2 = invoices.render.split(
            draft["total"], company.item_1_ratio, company.hours_divisor,
            company.hourly_rate, company.hours_round)
        body = (f"1. Маркетинговые услуги: {quantity} ч × "
                f"{money(company.hourly_rate)} = {money(item_1)}\n"
                f"2. Ведение рекламного бюджета: {money(item_2)}")

    redo = draft.get("redo_id") is not None
    number = (draft.get("number") or draft.get("redo_number")
              or "бот присвоит сам при создании")
    own_date = "изменена вручную" if draft.get("issued_on") else "сегодняшняя"
    if redo and not draft.get("date_changed"):
        own_date = "из прошлой версии счёта"

    # Номер несе в собі дату: 180926/02NWD це 18 вересня. Якщо їх
    # розвести, документ виглядатиме підробленим, і помітить це не той,
    # хто його склав, а контрагент. Мовчати про це не можна, забороняти
    # теж: бувають випадки, коли номер треба лишити старий саме таким.
    # Тому просто кажемо.
    mismatch = ""
    if draft.get("number") and not draft["number"].startswith(f"{day:%d%m%y}"):
        mismatch = ("\n⚠️ <i>Номер не совпадает с датой: он начинается с "
                    "другого дня. Если так и нужно, оставьте; если нет — "
                    "поправьте номер или дату кнопками ниже.</i>")

    head = ("🔁 <b>Переделать счёт</b>\n"
            "<i>Номер и дата остаются прежними, файл заменит собой "
            "прошлый. Исправьте то, что не так, и нажмите «Создать PDF».</i>"
            if redo else "🧾 <b>Проверьте счёт перед созданием</b>")

    sent = await _screen(
        message,
        f"{head}\n"
        f"─────────────\n"
        f"<b>От кого:</b> {company.name}\n"
        f"<b>Кому:</b> {draft['client_name']}\n"
        f"{draft['client_details'] or '<i>без дополнительных строк</i>'}\n"
        f"─────────────\n"
        f"<b>Дата:</b> {day:%d.%m.%Y} <i>({own_date})</i>\n"
        f"<b>Номер:</b> {number}{mismatch}\n"
        f"─────────────\n"
        f"<b>Платить сюда ({preset.label}):</b>\n"
        f"<code>{preset.notes}</code>\n"
        f"─────────────\n"
        f"{body}\n"
        f"<b>Итого: {money(draft['total'])} {preset.currency}</b>\n"
        + (f"<i>{draft['footnote']}</i>\n" if draft.get("footnote") else "")
        + f"─────────────\n"
        f"<i>Файл придёт сюда и останется на сервере.</i>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="Создать PDF 🧾",
                                  callback_data="inv:go")],
            [InlineKeyboardButton(text="Реквизиты 💳", callback_data="inv:e:p"),
             InlineKeyboardButton(text="Плательщик 🏢",
                                  callback_data="inv:e:k")],
            [InlineKeyboardButton(text="Сумма 💰", callback_data="inv:e:t"),
             InlineKeyboardButton(text="Дата 📅", callback_data="inv:dt")],
            [InlineKeyboardButton(text="Свой номер 🔢",
                                  callback_data="inv:nm")],
            *([[InlineKeyboardButton(text="Строка под таблицей 📄",
                                     callback_data="inv:fn")]]
              if _has_footnote(company) else []),
            [CANCEL],
        ]))
    draft["prompt"] = sent.message_id if sent else None
    await staff_repo.clear_state(session, user_id)
    await session.commit()


@router.callback_query(F.data.startswith("inv:e:"))
async def on_edit(query: CallbackQuery, session: AsyncSession,
                  bot: Bot) -> None:
    """Виправити одне поле й повернутись до перевірки.

    Прапорець `editing` каже крокам діалогу, що далі йти нікуди: у
    звичайному проході за реквізитами йде платник, а за платником сума, а
    тут людина прийшла виправити щось одне й має повернутись туди, звідки
    прийшла.
    """
    draft = _drafts.get(query.from_user.id)
    if draft is None or "total" not in draft:
        await query.answer(LOST, show_alert=True)
        return

    draft["editing"] = True
    _reuse(query.message)

    what = query.data[len("inv:e:"):]
    if what == "p":
        await _ask_preset(bot, session, query.from_user.id, query.message,
                      draft)
    elif what == "k":
        await _ask_client(bot, session, query.from_user.id, query.message,
                          draft, head=f"💳 <b>{draft['preset'].label}</b>")
    else:
        await _ask_total(bot, session, query.from_user.id, query.message,
                          draft, head=f"🧾 <b>{draft['client_name']}</b>")
    await query.answer()


async def _after_step(bot: Bot, session: AsyncSession, user_id: int,
                      message: Message, draft: dict) -> bool:
    """Чи повертатись до перевірки замість наступного кроку.

    Одна відповідь на всі кроки: інакше кожен вирішував би це сам, і
    рано чи пізно один із них забув би.
    """
    if not draft.pop("editing", False):
        return False
    await _preview(bot, session, user_id, message, draft)
    return True


@router.callback_query(F.data == "inv:dt")
async def on_date_ask(query: CallbackQuery, session: AsyncSession,
                      bot: Bot) -> None:
    draft = _drafts.get(query.from_user.id)
    if draft is None or "total" not in draft:
        await query.answer(LOST, show_alert=True)
        return

    _reuse(query.message)
    await _ask(bot, session, query.from_user.id, query.message, draft,
               markup=BACK,
               kind="inv_date",
               text="📅 <b>Дата счёта</b>\n"
                    "<i>Напишите день, месяц и год через точку: "
                    "17.08.2026. Год можно двумя цифрами: 17.08.26.\n\n"
                    "Дата уйдёт и в документ, и в номер: у счёта за "
                    "август номер будет начинаться на 1708. Нумерация "
                    "того дня просто продолжится, пропусков в ней "
                    "не появится.</i>")
    await query.answer()


async def on_date(bot: Bot, session: AsyncSession, staff, message: Message,
                  body: str) -> bool:
    draft = _drafts.get(staff.tg_user_id)
    if draft is None or "total" not in draft:
        await notify.flash(bot, message.chat.id, seconds=20, text=LOST)
        return True

    day = _parse_date(body)
    if day is None:
        await notify.flash(
            bot, message.chat.id, seconds=20,
            text="Не понял дату. Напишите день, месяц и год через точку, "
                 "например 17.08.2026. Другие записи бот не разбирает "
                 "нарочно: перепутанные день с месяцем в счёте заметить "
                 "почти невозможно.")
        return False

    draft["issued_on"] = day
    draft["date_changed"] = True

    # Номер, присвоєний під стару дату, більше не підходить: у ньому
    # зашитий день. Скидаємо, щоб він перерахувався під нову.
    #
    # Крім переробки: там номер уже виданий контрагенту, і міняти його —
    # це вже не той самий рахунок. Тому лишаємо як є, а про розбіжність
    # із датою екран перевірки скаже вголос.
    if draft.get("redo_id") is None:
        draft.pop("number", None)

    await _clean(bot, message, draft)
    await _preview(bot, session, staff.tg_user_id, message, draft)
    return True


@router.callback_query(F.data == "inv:bk")
async def on_back_to_preview(query: CallbackQuery, session: AsyncSession,
                             bot: Bot) -> None:
    """Повернення до перевірки з дати або номера. Нічого не міняємо."""
    draft = _drafts.get(query.from_user.id)
    if draft is None or "total" not in draft:
        await query.answer(LOST, show_alert=True)
        return

    _reuse(query.message)
    await _preview(bot, session, query.from_user.id, query.message, draft)
    await query.answer()


@router.callback_query(F.data == "inv:nm")
async def on_number_ask(query: CallbackQuery, session: AsyncSession,
                        bot: Bot) -> None:
    draft = _drafts.get(query.from_user.id)
    if draft is None or "total" not in draft:
        await query.answer(LOST, show_alert=True)
        return

    company = draft["company"]
    sample = company.number_format.format(
        date=_issued(draft), seq=7, code=company.code)

    _reuse(query.message)
    await _ask(bot, session, query.from_user.id, query.message, draft,
               markup=BACK,
               kind="inv_number",
               text=f"🔢 <b>Номер счёта</b>\n"
                    f"<i>Напишите его целиком, так, как он должен стоять "
                    f"в документе. Обычный вид для этой компании такой: "
                    f"<code>{sample}</code>\n\n"
                    f"Бот проверит, что такого номера ещё не было. Свой "
                    f"счётчик он при этом не двигает — разовый номер не "
                    f"должен жечь порядковый, — но занятые номера "
                    f"пропустит: следующий счёт получит ближайший "
                    f"свободный.</i>")
    await query.answer()


async def on_number(bot: Bot, session: AsyncSession, staff, message: Message,
                    body: str) -> bool:
    draft = _drafts.get(staff.tg_user_id)
    if draft is None or "total" not in draft:
        await notify.flash(bot, message.chat.id, seconds=20, text=LOST)
        return True

    number = body.strip()
    if not 3 <= len(number) <= 64:
        await notify.flash(bot, message.chat.id, seconds=15,
                           text="Номер должен быть от трёх до 64 символов.")
        return False

    # Власний номер рахунка, який переробляємо, зайнятим не рахуємо: він
    # належить саме йому. Без цієї перевірки бот відмовляв би людині в
    # номері, який сам їй щойно й присвоїв.
    taken = await invoice_repo.by_number(session, number)
    if taken is not None and taken.id != draft.get("redo_id"):
        await notify.flash(
            bot, message.chat.id, seconds=25,
            text=f"Счёт с номером {number} уже выставляли. Два счёта с "
                 f"одним номером — это разночтение в платежах, поэтому "
                 f"бот такой номер не возьмёт. Напишите другой.")
        return False

    draft["number"] = number
    await _clean(bot, message, draft)
    await _preview(bot, session, staff.tg_user_id, message, draft)
    return True


def _parse_date(body: str):
    """«17.08.2026» або «17.08.26» → дата. Інші записи не приймаємо.

    Навмисно один формат. Дата в рахунку йде контрагенту й у номер, а
    переплутані місцями день і місяць у ній помітити майже неможливо:
    05.09 і 09.05 виглядають однаково правдоподібно. Тому краще
    перепитати, ніж вгадати.
    """
    import re
    from datetime import date

    m = re.fullmatch(r"\s*(\d{1,2})[.\-/](\d{1,2})[.\-/](\d{2}|\d{4})\s*",
                     body or "")
    if not m:
        return None
    d, mo, y = (int(g) for g in m.groups())
    if y < 100:
        y += 2000
    try:
        return date(y, mo, d)
    except ValueError:
        return None


@router.callback_query(F.data == "inv:go")
async def on_confirm(query: CallbackQuery, session: AsyncSession,
                     bot: Bot) -> None:
    draft = _drafts.get(query.from_user.id)
    if draft is None or "total" not in draft:
        await query.answer(LOST, show_alert=True)
        return

    # Спершу перевіряємо, чи документ узагалі складеться, і лише потім
    # беремо номер.
    #
    # Раніше було навпаки, і це коштувало номера на кожну описку в адресі
    # платника: складання падало, номер лишався витраченим, а чернетка
    # зникала разом із компанією, реквізитами й сумою. Людина починала все
    # спочатку заради одного зайвого рядка.
    try:
        invoices.layout.check(invoices.prepare(
            draft["company"], draft["preset"], "—", draft["client_name"],
            draft["client_details"], draft["total"], _issued(draft),
            lines=tuple(draft.get("lines") or ()),
            footnote=draft.get("footnote", "")))
    except invoices.LayoutError as exc:
        await query.answer("Не помещается")
        await notify.delete(bot, query.message.chat.id,
                            query.message.message_id)
        await notify.flash(bot, query.message.chat.id, seconds=45,
                           text=f"⚠️ {exc}")
        await _preview(bot, session, query.from_user.id, query.message, draft)
        return

    # Кнопки прибираємо ПЕРШИМ ділом: далі кілька секунд роботи, і другий
    # дотик за цей час видав би другий номер на той самий рахунок.
    #
    # А от чернетку тепер тримаємо до самого кінця. Раніше її викидали
    # тут же, і будь-яка невдача лишала людину в глухому куті: кнопок
    # уже немає, чернетки вже немає, повідомлення про помилку зникає
    # само через сорок п'ять секунд — на екрані самий лише рахунок, з
    # яким нічого не можна зробити. Саме так це й виглядало збоку:
    # «он не работает», «что я его не получаю».
    _drafts.pop(query.from_user.id, None)

    await query.answer("Создаю…")
    try:
        await query.message.edit_reply_markup(reply_markup=None)
    except Exception:  # noqa: BLE001
        pass

    company, preset = draft["company"], draft["preset"]
    who = query.from_user.full_name
    day = _issued(draft)
    own = draft.get("number")
    redo_id = draft.get("redo_id")
    if redo_id is not None and not own and draft.get("redo_number"):
        own = draft["redo_number"]
    if redo_id is not None and not own:
        # Переробка завжди під ТИМ САМИМ номером, хоч би що людина
        # міняла в чернетці (реквізити, платника, суму). Номер беремо з
        # журналу: у чернетці він міг загубитись по дорозі, і тоді
        # рахунок отримував новий номер, а старий висів у журналі.
        old = await invoice_repo.get(session, redo_id)
        if old is not None:
            own = old.number
            draft["number"] = own
    number = own

    warn = ""
    try:
        # Вписаний руками номер лічильник не чіпає: наступний рахунок
        # отримає свій по порядку, ніби цього не було. Інакше один
        # разовий документ за минулий місяць пробивав би дірку в поточній
        # нумерації, і пояснити її потім не зміг би ніхто.
        #
        # Переробка теж не чіпає: номер уже виданий цьому рахунку.
        if own:
            number = own
        else:
            # Перед видачею дивимось у таблицю: рахунки цієї компанії
            # сьогодні могли виставляти й руками, повз бота. Наш лічильник
            # про них не знає, і без цієї звірки два різні документи
            # поїхали б контрагентам під одним номером.
            # Звірка з таблицею має сенс лише там, куди ми в неї пишемо.
            seen, warn = ((0, "") if not company.sheet else
                          await invoices.sheet.max_seq(
                              company.code, company.number_format, day))
            number = await invoice_repo.next_number(session, company, day,
                                                    floor=seen)
        await session.commit()

        made = await invoices.make(invoices.prepare(
            company, preset, number, draft["client_name"],
            draft["client_details"], draft["total"], day,
            lines=tuple(draft.get("lines") or ()),
            footnote=draft.get("footnote", "")))
    except Exception as exc:  # noqa: BLE001
        log.error("invoice.failed", company=company.code,
                  error=f"{type(exc).__name__}: {exc}")
        detail = (f"\n<code>{_short(exc)}</code>"
                  if await _is_admin(session, query.from_user.id) else "")

        # Повідомлення про невдачу не зникає саме. Флеш годиться для
        # «готово» й «скопировано»; для «не вийшло» він гарантує, що
        # людина, яка відійшла на хвилину, повернеться до екрана без
        # будь-яких слідів того, що сталося.
        await query.message.answer(
            f"⚠️ <b>Не удалось собрать счёт.</b>{detail}\n"
            f"Счёт остался черновиком — он ниже, с кнопками. Поправьте "
            f"то, что нужно, и нажмите «Создать PDF» ещё раз."
            + (f"\n\nНомер <b>{number}</b> уже выдан этому счёту и "
               f"останется за ним: повторная попытка не потратит второй."
               if number else ""))

        # І повертаємо чернетку з кнопками. Номер, якщо його встигли
        # видати, кладемо в чернетку — інакше кожна повторна спроба
        # з'їдала б новий, пробиваючи дірки в нумерації.
        if number:
            draft["number"] = number
        _drafts[query.from_user.id] = draft
        await notify.delete(bot, query.message.chat.id,
                            query.message.message_id)
        await _preview(bot, session, query.from_user.id, query.message, draft)

        await _tell_admins(
            bot, session,
            f"⚠️ <b>Счёт {number or '(без номера)'} не собрался</b>\n"
            f"<code>{_short(exc)}</code>", skip=query.from_user.id)
        return

    row = None
    if redo_id is not None:
        row = await invoice_repo.get(session, redo_id)
    if row is not None:
        await invoice_repo.redo(
            session, row, client_name=draft["client_name"],
            client_address=draft["client_details"], total=draft["total"],
            currency=preset.currency, issued_on=day, by=who,
            file_path=made.saved_to, lines=draft.get("lines") or ())
    else:
        await invoice_repo.remember(
            session, number=number, company=company,
            issued_on=day, client_name=draft["client_name"],
            client_address=draft["client_details"], total=draft["total"],
            currency=preset.currency, deal_id=draft["deal_id"], by=who,
            file_path=made.saved_to, lines=draft.get("lines") or ())
    await session.commit()

    # Старий файл лишається в чаті, але позначаємо його як недійсний.
    #
    # Видалити не можна: Telegram дозволяє боту видаляти чуже лише 48
    # годин, а рахунок перероблюють і через тиждень. Зате підпис
    # редагується завжди, і цього досить: без нього в чаті лежать два
    # однакових PDF з одним номером, і хтось обов'язково надішле старий.
    if (stale := draft.get("redo_msg_id")):
        await notify.edit_caption(
            bot, query.message.chat.id, stale,
            f"⚠️ <b>{number} — старая версия, не отправляйте её</b>\n"
            f"<i>Счёт переделан, актуальный файл ниже.</i>",
            # Порожня клавіатура, а не None: None для Telegram означає
            # «не чіпати», і кнопка «Переделать» лишилась би на застарілому
            # файлі поруч із попередженням, що його не можна надсилати.
            markup=InlineKeyboardMarkup(inline_keyboard=[]))

    await notify.delete(bot, query.message.chat.id, query.message.message_id)
    await bot.send_document(
        query.message.chat.id,
        BufferedInputFile(made.pdf, filename=made.filename),
        caption=f"🧾 <b>{number}</b>\n"
                f"{company.name} → {draft['client_name']}\n"
                f"{invoices.render.money(draft['total'])} {preset.currency}",
        reply_markup=_made_keyboard(row.id if row is not None
                                    else await _fresh_id(session, number)))

    # Слід у заявці: рахунок це подія її життя, і за місяць питання «а ми
    # выставляли счёт» має мати відповідь у картці, а не в переписці.
    # Заявки може вже не бути: рахунок перероблюють і через тиждень, а
    # заявку за цей час могли прибрати. Рахунок від цього не залежить.
    deal = (await deal_repo.get_by_id(session, draft["deal_id"])
            if draft.get("deal_id") else None)

    # Дзеркало в Google Таблиці. Після файла, а не до нього: таблиця це
    # звіт для бухгалтерії, а рахунок — робота, і робота не має чекати на
    # звіт. Якщо не записалось, бот скаже про це окремо.
    if warn:
        # Звичайним повідомленням: воно про номер у вже відправленому
        # документі, і зникнути само не має права.
        await query.message.answer(warn)

    if company.sheet and (failed := await invoices.sheet.put(invoices.sheet.Row(
            company_code=company.code,
            chat_code=await _chat_code(session, deal),
            number=number, issued_on=day,
            client_name=draft["client_name"], total=draft["total"],
            currency=preset.currency, author=who))):
        # Технічну причину бачить тільки той, хто може її полагодити.
        # Сапорту досить знати, що рахунок готовий, а дзеркало відстало —
        # від нього тут нічого не залежить.
        if await _is_admin(session, query.from_user.id):
            await notify.flash(bot, query.message.chat.id, seconds=60,
                               text=failed)
        else:
            await notify.flash(
                bot, query.message.chat.id, seconds=25,
                text="Счёт готов и отправлен, но в таблицу он пока не "
                     "попал. Это не ваша ошибка и на счёт никак не "
                     "влияет — администратору уже написали.")
        await _tell_admins(bot, session,
                           f"⚠️ <b>Счёт {number} не записался в таблицу</b>\n"
                           f"{failed}",
                           skip=query.from_user.id)

    if deal is not None:
        what = "Переделан счёт" if row is not None else "Счёт"
        await deal_repo.add_comment(
            session, deal.id,
            f"{what} {number} на {invoices.render.money(draft['total'])} "
            f"{preset.currency} для {draft['client_name']}",
            author_name=who, board="SUPPORT")
        # Прием БН чекає саме на цей рахунок — крок закрито. Решту
        # (дошки, «дальше: реквизиты» оператору) зробить CRM: рахунки
        # можуть жити окремим ботом, і писати на дошки CRM він не може.
        # Позначку «_resync» CRM підхоплює за кілька секунд (resync.py).
        from fxcore import flow
        if row is None and (step := flow.current(deal)) is not None \
                and step.code == flow.INVOICE_OUT:
            flow.advance(deal)
            deal.requisites = {**(deal.requisites or {}),
                               "_resync": f"🧾 Инвойс {number} выставлен",
                               # CRM покаже його тому, хто зробив рахунок,
                               # з «✅ Отправить клиенту».
                               "_resync_file": {"path": made.saved_to,
                                                "name": made.filename,
                                                "kind": "document",
                                                "to": query.from_user.id}}
        deal.revision += 1
        await session.commit()

        # Перемалювати відкриту картку заявки вміє тільки CRM: картка —
        # його повідомлення, і чужий бот її не відредагує. Коли рахунки
        # живуть окремим ботом, цього кроку просто немає, і це не втрата:
        # слід у заявці вже записаний рядком вище.
        if _redraw_card is not None:
            staff = await staff_repo.get(session, query.from_user.id)
            if staff is not None and staff.card_deal_id == deal.id:
                await _redraw_card(bot, session, staff, deal)
        await session.commit()


def _made_keyboard(invoice_id: int | None) -> InlineKeyboardMarkup | None:
    """Кнопка під готовим файлом.

    Одна: переробити. Помилку в рахунку помічають здебільшого одразу —
    сума не та, платник не той, — і поки файл на очах, виправити його має
    коштувати один дотик.
    """
    if invoice_id is None:
        return None
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Переделать этот счёт 🔁",
                             callback_data=f"inv:re:{invoice_id}")]])


async def _chat_code(session: AsyncSession, deal) -> str:
    """Код клієнтського чату для таблиці: «CL528».

    У замовника перша колонка журналу саме така — за нею вони знаходять,
    з ким угода. Беремо той самий розбір назви, що й на дошці, щоб код у
    таблиці й код у списку заявок збігались.
    """
    if deal is None:
        return ""
    chat = await session.get(TgChat, deal.chat_id)
    return clients.client_code(chat.title) if chat and chat.title else ""


async def _fresh_id(session: AsyncSession, number: str) -> int | None:
    row = await invoice_repo.by_number(session, number)
    return row.id if row is not None else None


@router.callback_query(F.data.startswith("inv:re:"))
async def on_redo(query: CallbackQuery, session: AsyncSession,
                  bot: Bot) -> None:
    """Перескласти виставлений рахунок під тим самим номером.

    Чернетку збираємо з журналу, а не з пам'яті: рахунок перероблюють і
    через тиждень, коли від діалогу не лишилось нічого. Компанію й
    реквізити доводиться шукати за назвою — у журналі зберігається код
    компанії й валюта, але не сам набір, бо набір міг змінитись відтоді.
    """
    row = await invoice_repo.get(session, int(query.data[len("inv:re:"):]))
    if row is None:
        await query.answer("Этот счёт не найден в журнале.", show_alert=True)
        return

    try:
        company = next((c for c in await invoices.companies()
                        if c.code == row.company_code), None)
    except invoices.CatalogError as exc:
        await query.answer(str(exc)[:200], show_alert=True)
        return

    if company is None:
        await query.answer(
            f"Компании {row.company_code} больше нет в справочнике, поэтому "
            f"собрать счёт заново нечем. Выставьте новый.", show_alert=True)
        return

    # Набір реквізитів беремо той, що збігається валютою. Точного зв'язку
    # в журналі немає, і це навмисно: набори живуть окремо й міняються, а
    # рахунок зберігає надрукований у ньому текст, а не посилання.
    # Тому підставляємо перший придатний, а сапорт бачить його на екрані
    # перевірки й за потреби міняє кнопкою.
    presets = await _choices(session, company)
    preset = next((p for p in presets if p.currency == row.currency), None)
    if preset is None:
        await query.answer(
            f"Ни одних реквизитов в {row.currency} у этой компании сейчас "
            f"нет. Добавьте их и переделайте счёт.", show_alert=True)
        return

    _drafts[query.from_user.id] = {
        "deal_id": row.deal_id,
        "company": company,
        "preset": preset,
        "client_name": row.client_name,
        "client_details": row.client_address or "",
        "total": row.total,
        "number": row.number,
        "redo_number": row.number,
        "issued_on": row.issued_on,
        "redo_id": row.id,
        "redo_msg_id": query.message.message_id,
    }

    # Рядок «Payment according …» у журнал рахунків не пишеться, тож при
    # переробці його брати нізвідки — і він мовчки зникав із документа.
    # Беремо той, що запам'ятований за цією парою «наша компанія +
    # платник»: це саме той рядок, яким рахунок і виставляли.
    if _has_footnote(company):
        mine = await saved_repo.for_label(
            session, saved_repo.INVOICE_NOTE,
            saved_repo.pair(company.code, row.client_name))
        if mine is not None:
            _drafts[query.from_user.id]["footnote"] = mine.body

    # Позиції номенклатури — з журналу, тим самим текстом і тими самими
    # числами, що надруковані в документі.
    #
    # Доти їх тут не було зовсім, і переробка такого рахунка мовчки
    # робила інший документ: позицій немає, отже сума розкладалась за
    # формулою на години консалтингу й бюджет. Десять ліцензій
    # перетворювались на «186 годин × 59» під тим самим номером.
    if company.items == "choice":
        # Переробка: що було в рахунку, видно з журналу.
        _drafts[query.from_user.id]["company"] = company = replace(
            company, items="lines" if row.lines else "single")

    if row.lines:
        _drafts[query.from_user.id]["lines"] = tuple(
            invoices.models.Line(
                name=ln["name"], cost=Decimal(ln["cost"]),
                quantity=Decimal(ln["quantity"]), total=Decimal(ln["total"]))
            for ln in row.lines)
    elif company.items == "lines":
        # Рахунок виставлено до того, як позиції почали зберігатись.
        # Вигадати їх із суми неможливо, тому просимо вписати заново —
        # це довше, ніж кнопка, але це той самий документ, а не схожий.
        await notify.delete(bot, query.message.chat.id,
                            query.message.message_id)
        await _ask_total(bot, session, query.from_user.id, query.message,
                         _drafts[query.from_user.id],
                         head=f"🔁 Счёт {row.number} · позиции не "
                              f"сохранились")
        await query.answer()
        return

    await _preview(bot, session, query.from_user.id, query.message,
                   _drafts[query.from_user.id])
    await query.answer()


@router.callback_query(F.data == "inv:x")
async def on_cancel(query: CallbackQuery, session: AsyncSession,
                    bot: Bot) -> None:
    _drafts.pop(query.from_user.id, None)
    await staff_repo.clear_state(session, query.from_user.id)
    await session.commit()
    await notify.delete(bot, query.message.chat.id, query.message.message_id)
    await query.answer("Счёт не выставлен")


async def _tell_admins(bot: Bot, session: AsyncSession, text: str,
                       skip: int = 0) -> None:
    """Технічна причина — адміністраторам, а не тому, хто натиснув.

    Сапорт не лагодить .env і не знає, що таке 400 від Google. Показувати
    йому такий текст означає навчити не читати повідомлень бота: більшість
    із них про його роботу, а це — ні.

    Але й ковтати не можна: мовчазна поломка дзеркала виявиться в кінці
    місяця, коли таблиця не зійдеться. Тому текст іде тим, хто може з ним
    щось зробити.
    """
    from fxcore.enums import StaffRole

    for admin in await staff_repo.with_role(session, StaffRole.ADMIN):
        if admin.tg_user_id == skip:
            continue
        # Звичайним повідомленням, а не флешем: воно про поломку, і
        # зникнути через дві хвилини означало б, що адміністратор, який
        # був на обіді, не дізнається про неї ніколи.
        try:
            await bot.send_message(admin.tg_user_id, text)
        except Exception:  # noqa: BLE001
            pass


async def _is_admin(session: AsyncSession, user_id: int) -> bool:
    from fxcore.enums import StaffRole

    return await staff_repo.role_of(session, user_id) is StaffRole.ADMIN


def _short(exc: Exception) -> str:
    """Причина для людини. Назва класу помилки сама по собі не каже нічого."""
    text = str(exc).replace("<", "‹").replace(">", "›").strip()
    return (text or type(exc).__name__)[:280]


# ─────────────────────── пошук виставлених ───────────────────────


FOUND_SHOWN = 12

# Прибрати список із екрана. Окрема кнопка, а не «Отмена, не выставлять
# счёт»: тут нічого не скасовується, список нічого не почав — він просто
# займає місце, поки його не приберуть. Дванадцять кнопок посеред
# переписки з ботом заважають рівно так само, як заважав довгий перелік
# заявок.
CLOSE_FOUND = InlineKeyboardButton(text="✖️ Закрыть список",
                                   callback_data="inv:fx")


@router.message(Command("fx_inv"))
async def cmd_find_invoice(message: Message, session: AsyncSession,
                           command: CommandObject, bot: Bot) -> None:
    """Знайти рахунки клієнта за кодом його чату.

    Навіщо окремо від пошуку заявок. Питання «що ми виставляли цьому
    клієнту» виникає щодня, а відповідь на нього лежала в переписці:
    треба було згадати номер заявки, знайти її, відкрити картку. При
    тому що сам файл увесь час лежить на сервері.

    Шукаємо по чату, а не по назві контрагента, як і просив замовник: у
    документі стоїть юридична назва компанії, а в голові в сапорта —
    код чату.
    """
    from fxcore.enums import StaffRole

    staff = await staff_repo.get(session, message.from_user.id)
    if staff is None or staff.role is StaffRole.NONE:
        return

    query = (command.args or "").strip()
    if not query:
        await ask_search(bot, session, staff, message)
        return

    await _show_found(bot, session, message, query)


async def ask_search(bot: Bot, session: AsyncSession, staff,
                     message: Message) -> None:
    """Спитати, чиї рахунки шукаємо.

    Те саме питання, що ставить /fx_inv без аргументу. Винесене окремо,
    бо в боті рахунків його ставить кнопка панелі, а не команда.
    """
    await _ask(bot, session, staff.tg_user_id, message, {"deal_id": None},
               kind="inv_search",
               text="🔍 <b>Счета клиента</b>\n"
                    "<i>Напишите номер чата: <code>10</code> или "
                    "<code>CL10</code> — одно и то же.\n\n"
                    "Бот покажет последние счета этого клиента. Любой из "
                    "них можно прислать заново — это будет тот же файл, "
                    "что уходил контрагенту.</i>")


async def on_search(bot: Bot, session: AsyncSession, staff, message: Message,
                    body: str) -> bool:
    await _show_found(bot, session, message, body)
    return True


async def _show_found(bot: Bot, session: AsyncSession, message: Message,
                      query: str) -> None:
    rows = await invoice_repo.by_chat(session, query, limit=FOUND_SHOWN)
    if not rows:
        await _screen(
            message,
            f"🔍 <i>По запросу «{query}» счетов не нашлось.\n\n"
            f"Ищите по номеру чата клиента, например CL236. Счета, у "
            f"которых удалили заявку, здесь не находятся: связи с чатом "
            f"у них уже нет.</i>",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[CLOSE_FOUND]]))
        return

    money = invoices.render.money
    await _screen(
        message,
        f"🔍 <b>Счета по запросу «{query}»</b>: {len(rows)}\n"
        f"<i>Нажмите на счёт — бот пришлёт файл заново.</i>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(
                text=f"{r.number} · {money(r.total)} {r.currency}",
                callback_data=f"inv:f:{r.id}")]
            for r in rows] + [[CLOSE_FOUND]]))


@router.callback_query(F.data.startswith("inv:f:"))
async def on_send_again(query: CallbackQuery, session: AsyncSession,
                        bot: Bot) -> None:
    """Прислати файл ще раз — той самий, що пішов контрагенту.

    Беремо з диска, а не складаємо заново. Складений заново був би іншим
    документом: реквізити компанії могли з того часу змінитись, і
    контрагент отримав би дві різні паперівки під одним номером.
    """
    from pathlib import Path

    row = await invoice_repo.get(session, int(query.data[len("inv:f:"):]))
    if row is None:
        await query.answer("Этого счёта больше нет в журнале.",
                           show_alert=True)
        return

    path = Path(row.file_path) if row.file_path else None
    if path is None or not path.is_file():
        await query.answer()
        await query.message.answer(
            f"🧾 <b>{row.number}</b>\n"
            f"{row.client_name} · {invoices.render.money(row.total)} "
            f"{row.currency} · {row.issued_on:%d.%m.%Y}\n\n"
            f"<i>Файла на сервере нет — счёт выставили до того, как бот "
            f"стал хранить копии, или папку чистили. Сам счёт в журнале "
            f"остался, его можно собрать заново кнопкой «Переделать» на "
            f"исходном сообщении.</i>")
        return

    await query.answer("Отправляю…")
    await bot.send_document(
        query.message.chat.id,
        BufferedInputFile(path.read_bytes(), filename=path.name),
        caption=f"🧾 <b>{row.number}</b>\n"
                f"{row.client_name}\n"
                f"{invoices.render.money(row.total)} {row.currency} · "
                f"{row.issued_on:%d.%m.%Y}",
        reply_markup=_made_keyboard(row.id))


@router.callback_query(F.data == "inv:fx")
async def on_close_found(query: CallbackQuery, bot: Bot) -> None:
    await notify.delete(bot, query.message.chat.id, query.message.message_id)
    await query.answer()
