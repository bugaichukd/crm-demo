"""Особиста дошка в приватному діалозі.

Одне постійне повідомлення на людину — таблиця задач із фільтрами. Усе
інше тимчасове: натиснув номер, картка прийшла окремим повідомленням,
попрацював, картка зникла. У чаті знову лишається сама таблиця.

Чому не як у групі. Там дошка спільна, і картка кожної задачі мусила
жити довго: на неї відповідали, її бачили всі. У приваті співрозмовник
один, картку відкриває він сам і сам же з нею закінчує — тримати її після
цього немає для кого.

Таблиця в усіх однакова: замовник просив, щоб кожен бачив усі задачі.
Різне лише те, який фільтр людина обрала востаннє, — він запам'ятовується
на людину, бо це її спосіб дивитись на ту саму дошку.
"""

import re
from decimal import Decimal
from zoneinfo import ZoneInfo

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from fxcore.enums import (
    OPERATION_CHOICES,
    OPERATION_LABEL,
    PRIORITY_CRITICAL,
    PRIORITY_ICON,
    STATUS_ICON,
    STATUS_SHORT,
    StaffRole,
    DealStatus,
)
from fxcore import clients
from fxcore.logging import get_logger
from fxcore.models.chat import TgChat
from fxcore.models.deal import Deal
from fxcore.models.staff import TgStaff
from fxcore.repositories import deal as deal_repo
from fxcore.repositories import staff as staff_repo
from services.bot import cards, notify

log = get_logger("bot.desk")

# Дати клієнта показуємо київські: замовник і його клієнти живуть тут.
KYIV = ZoneInfo("Europe/Kyiv")

# Скільки задач показуємо. Сторінок більше немає — увесь список одним
# екраном, як просив замовник: гортати, щоб побачити свою ж роботу,
# виявилось гірше, ніж довгий список.
#
# Стеля все одно потрібна, але вона не про зручність, а про межу
# Telegram: сто кнопок на одне повідомлення. Беремо із запасом, і якщо
# заявок більше — кажемо про це вголос, а не мовчки ріжемо хвіст.
LIMIT = 60

# Фільтр за замовчуванням — усі відкриті задачі.
#
# Був «за етапом виконання»: таблиця відкривалась одразу на «В работе».
# Відколи етапи сховані під кнопку, це стало пасткою — людина бачить
# частину списку й не бачить, чим його обмежено.
DEFAULT_FILTER = "all"

# Що зберігалось у людей до того, як фільтри перебрали.
LEGACY_FILTERS = {"stage": "all", "att": "all", "hold": "s:ON_HOLD"}

# Порядок фільтрів у рядку кнопок. Це і є «фільтр за етапом» із правок:
# людина клацає стан і бачить рівно його.
FILTERS: tuple[tuple[str, str, DealStatus | None], ...] = (
    ("all", "Все", None),
    ("s:NEW", "🆕", DealStatus.NEW),
    ("s:IN_PROGRESS", "⏳", DealStatus.IN_PROGRESS),
    # Проблема й консультація йдуть парою: це два виклики по допомогу,
    # просто до різних людей. Консультації тут спершу не було — вона
    # випала разом із тим, що виклик спочатку нікого не кликав, і на
    # дошці її не було видно взагалі.
    ("s:PROBLEM", "‼️", DealStatus.PROBLEM),
    ("s:CONSULTATION", "🗣", DealStatus.CONSULTATION),
    ("s:ON_HOLD", "⏸", DealStatus.ON_HOLD),
    ("mine", "Мои", None),
    ("done", "✅", None),
)

# Зрізи за тим, у кого зараз заявка.
#
# Колонка з роллю пішла з рядка — на неї не лишилось ширини поруч зі
# словом статусу. Питання «що висить на операторах» від цього нікуди не
# ділось, тому воно стало окремим зрізом.
#
# Казначея й керівника тут немає навмисно: у них заявка буває рівно тоді,
# коли її стан «Проблема» чи «Консультация», а це вже є вище.
AT_OPERATOR = "op"

# Що для кожної ролі означає «Мои».
#
# Одна таблиця замість розгалуження в трьох місцях: те саме питання
# ставить і зріз, і заголовок, і те, з чим людина бачить дошку при
# першому відкритті.
MINE: dict[StaffRole, dict] = {
    StaffRole.OPERATOR: {"at_operator": True},
    StaffRole.TREASURER: {"status": DealStatus.PROBLEM},
}

# Із чим людина бачить дошку, доки нічого не обрала.
#
# Сапорт і адміністратор дивляться на все — у них воно все й своє.
# Казначей і керівник заходять по конкретному виклику, і показувати їм
# двадцять чужих заявок замість двох своїх означало б змусити шукати.
FIRST_FILTER: dict[StaffRole, str] = {
    StaffRole.TREASURER: "mine",
    # Керівник бачить усі заявки одразу (26.10, просив замовник). Свої
    # «Вопрос руководителю» — кнопкою «Мои».
}

# Заголовок зрізу «Мои» для кожної ролі.
#
# Повною фразою, а не двома словами. «У операторов — 0» не каже, що це
# за нуль: нуль чого, за який час, і чи це взагалі про мене. «Всего
# заявок для операторов — 0» відповідає на все одразу.
MINE_TITLE: dict[StaffRole, str] = {
    StaffRole.OPERATOR: "Всего заявок для операторов",
    StaffRole.TREASURER: "Всего проблем для казначея",
}

# Що написати, коли зріз порожній. Саме слово «Пусто» людину не
# заспокоює: вона не знає, це фільтр такий чи бот не показує заявок.
EMPTY_HINT: dict[str, str] = {
    "mine": "Заявок для вас сейчас нет, всё разобрано.",
    AT_OPERATOR: "Ни одна заявка сейчас не передана операторам.",
    "done": "За неделю ещё ничего не закрыли.",
    "all": "Открытых заявок нет, все закрыты.",
}


# Код клієнта в назві чату: «Demo Exchange | CL236 ⚫ Оператор» → «CL236».
#
# Просте обрізання назви тут не працює: усі чати починаються однаково, і
# перші шістнадцять символів у всіх ті самі. Розрізняє саме код.
def _client(title: str) -> str:
    """Код клієнта з назви чату.

    Сама логіка живе у fxcore.clients: нею ж шукає репозиторій, і дві
    копії однієї регулярки розійшлися б у перший тиждень — список
    показував би один код, а пошук вважав кодом інше.
    """
    return clients.client_code(title)







def _unclear(deal: Deal) -> bool:
    """Заявка, у якій нема чого робити: ні суми, ні курсу, ні запиту.

    Такі з'являються, коли розпізнавач приймає за заявку звичайну репліку.
    Раніше вони стояли в списку з прочерком замість суми й виглядали як
    загублені дані — сапорт ішов шукати в чаті те, чого там не було.
    """
    return (deal.from_amount is None and deal.to_amount is None
            and deal.rate is None
            and not (deal.raw_extraction or {}).get("new_request"))


def _op_result(deal: Deal) -> str | None:
    """Простий режим: оператор уже відзвітував — «done» чи «fail»."""
    if deal.status in DealStatus.terminal():
        return None
    r = (deal.requisites or {}).get(cards.OP_RESULT)
    if r and r.get("kind") == "back" and _waiting_in(deal):
        # Оператор повернув, а сапорт уже поставив «Ждём заход» — це
        # актуальніше (06.11, CL556).
        return None
    return r.get("kind") if r else None


# «Ждём заход» — сапорт відмітив кнопкою, що чекаємо гроші від клієнта.
WAIT_IN = "_wait_in"


def _waiting_in(deal: Deal) -> bool:
    return (deal.status not in DealStatus.terminal()
            and bool((deal.requisites or {}).get(WAIT_IN)))


def _at_operator(deal: Deal) -> bool:
    # Статус, який сапорт поставив руками (Пауза, Проблема, Консультация),
    # важливіший за «у оператора»: інакше список показував не той статус,
    # який обрали (12.11).
    return deal.status is DealStatus.IN_PROGRESS and deal.at_operator


def _status_word(deal: Deal) -> str:
    if (r := _op_result(deal)):
        return {"done": "ПРОВЕРИТЬ", "back": "ВЕРНУЛ"}.get(r, "НЕ ВЫПОЛНИЛ")
    if _waiting_in(deal):
        return "ЖДЕМ ЗАХОД"
    if _at_operator(deal):
        return "У ОПЕРАТОРА"
    # Закрита — пишемо, як закрили, навіть якщо сум бот так і не знайшов:
    # «НЕПОНЯТНАЯ» на закритій заявці читалось як незроблена робота.
    if _unclear(deal) and deal.status not in DealStatus.terminal():
        return "НЕПОНЯТНАЯ"
    return STATUS_SHORT[deal.status].upper()


def _status_icon(deal: Deal) -> str:
    if (r := _op_result(deal)):
        return {"done": "✅", "back": "↩️"}.get(r, "❌")
    if _waiting_in(deal):
        return "💰"
    if _at_operator(deal):
        return "🧑‍💻"
    return ("❓" if _unclear(deal) and deal.status not in DealStatus.terminal()
            else STATUS_ICON[deal.status])


def short_no(public_no: str) -> str:
    """«061126-03» → «06-03»: день і номер (20.11, просили скоротити).

    Місяць і рік у списку зайві: відкриті заявки рідко старші за місяць,
    а повний номер лишається на картці й у пошуку.
    """
    m = re.fullmatch(r"(\d{2})\d{4}-(\d+)", public_no or "")
    return f"{m.group(1)}-{m.group(2)}" if m else (public_no or "")


# Коротке слово статусу — коли поруч стоїть коментар і місця мало.
SHORT_WORD = {
    "У ОПЕРАТОРА": "У ОПЕР",
    "ЖДЕМ ЗАХОД": "ЗАХОД",
    "КОНСУЛЬТАЦИЯ": "КОНСУЛЬТ",
    "НЕ ВЫПОЛНИЛ": "НЕ ВЫП",
    "НЕПОНЯТНАЯ": "НЕПОНЯТН",
    "ЭКСТРЕННЫЙ СБРОС": "СБРОС",
}
NOTE_CUT = 60


def _note_text(body: str | None) -> str:
    text = " ".join((body or "").split())
    return text[:NOTE_CUT - 1] + "…" if len(text) > NOTE_CUT else text


async def last_notes(session: AsyncSession, deal_ids) -> dict[int, str]:
    """Останній коментар людини (кнопка «Комментарий») для кожної заявки.

    Службові записи бота не беруться: у списку має бути те, що написала
    команда (20.11).
    """
    from fxcore.models.deal import DealComment
    ids = list({i for i in deal_ids if i})
    if not ids:
        return {}
    rows = (await session.execute(
        select(DealComment.deal_id, DealComment.body)
        .where(DealComment.deal_id.in_(ids),
               DealComment.board.like(f"%{deal_repo.HUMAN}"))
        .order_by(DealComment.deal_id, DealComment.created_at.desc(),
                  DealComment.id.desc()))).all()
    out: dict[int, str] = {}
    for deal_id, body in rows:
        if deal_id not in out and (t := _note_text(body)):
            out[deal_id] = t
    return out


def _label(deal: Deal, title: str, note: str | None = None) -> str:
    """Підпис кнопки: короткий номер, клієнт, стан, останній коментар.

    Без коментаря — повне слово статусу й значок справа. З коментарем
    слово коротшає, щоб коментар влазив; довгий Telegram обріже сам
    (20.11).
    """
    mark = PRIORITY_ICON.get(deal.priority, "")
    word = _status_word(deal)
    if not note and _op_result(deal):
        # Причина, з якою оператор повернув або не виконав, теж слова людини.
        note = _note_text(((deal.requisites or {}).get(cards.OP_RESULT)
                           or {}).get("reason")) or None
    head = f"{mark}{short_no(deal.public_no)} | {_client(title)}"
    if note:
        return (f"{head} | {SHORT_WORD.get(word, word)} {_status_icon(deal)}"
                f" | {note}")
    return f"{head} | {word} {_status_icon(deal)}"


def _closed_row(deal: Deal, title: str) -> str:
    """Рядок закритої заявки — викресленим текстом над кнопками.

    Тут стан пишеться словом: це текст, а не підпис кнопки, і обмеження
    ширини на нього не діє. Викреслити кнопку Telegram теж не вміє, а без
    викреслення закрита заявка в стовпчику кнопок виглядала б робочою.
    """
    mark = PRIORITY_ICON.get(deal.priority, "")
    return (f"<s>{mark}{short_no(deal.public_no)} | {_client(title)}"
            f" | {_status_word(deal)}</s>")


def split_filter(raw: str | None) -> tuple[str, int]:
    """Фільтр із того, що збережено в людини.

    Друге значення — залишок від сторінок: у полі могло лежати
    «s:IN_PROGRESS#2». Сторінок більше немає, але старі значення в базі є,
    і відрізати їх треба, інакше фільтр не збіжиться з жодним ключем.
    """
    raw = raw or DEFAULT_FILTER
    key, _, _page = raw.partition("#")
    return key, 0


def first_filter(staff: TgStaff) -> str:
    """Зріз, з яким людина бачить дошку вперше."""
    return FIRST_FILTER.get(staff.acting, DEFAULT_FILTER)


async def _select(session: AsyncSession, staff: TgStaff, key: str) -> list[Deal]:
    """Задачі під обраний фільтр."""
    if key == "done":
        # Закриті за тиждень. Окремою кнопкою, а не в загальному списку:
        # за день їх набирається стільки ж, скільки відкритих, і разом
        # вони ховають те, з чим ще треба працювати.
        return await deal_repo.closed_recent(session)

    if key.startswith("q:"):
        # Пошук — це такий самий зріз, як «Мои» чи «В работе», просто
        # заданий словом. Тому результат приходить у ту саму дошку тими
        # самими кнопками: знайшов і одразу натиснув, без окремого
        # повідомлення зі списком, який потім треба закрити.
        #
        # Окремий запит, а не фільтр у списку відкритих: шукають зазвичай
        # те, що вже закрили, і саме на цьому пошук раніше й мовчав.
        return await deal_repo.search(session, key[2:], limit=LIMIT)

    kw: dict = {}
    if key == AT_OPERATOR:
        kw["at_operator"] = True
    elif key == "mine":
        # «Мои» — це черга саме цієї ролі, а не заявки, яких людина
        # особисто торкалась.
        #
        # Було по імені, і виходило непорозуміння: заявка, яку сапорт ще
        # не відкривав, у «Мои» не потрапляла, хоча робити її саме йому.
        #
        # У казначея й керівника черга задається станом: їх кличуть саме
        # «Проблемою» й «Консультацією», інших заявок у них не буває.
        kw.update(MINE.get(staff.acting, {"at_operator": False}))
    elif key.startswith("s:"):
        try:
            kw["status"] = DealStatus(key[2:])
        except ValueError:
            pass
    board = "OPERATOR" if staff.acting is StaffRole.OPERATOR else "SUPPORT"
    return await deal_repo.list_active(session, board=board, limit=LIMIT, **kw)


def stage_menu(active: str) -> InlineKeyboardMarkup:
    """Вибір етапу — окремим екраном поверх таблиці.

    Раніше етапи стояли значками в рядку фільтрів, і виходив шум: п'ять
    картинок, які нічого не пояснюють, поруч зі списком, де ті самі
    значки вже є. Тут вони підписані словами й видно їх лише тоді, коли
    людина справді прийшла обирати етап.
    """
    rows = [[InlineKeyboardButton(
        text=("· " if key == active else "")
             + f"{STATUS_SHORT[status]} {STATUS_ICON[status]}",
        callback_data=f"d:l:{key}")]
        for key, _icon, status in FILTERS if status is not None]
    rows.append([InlineKeyboardButton(
        text=("· " if active == AT_OPERATOR else "") + "Заявки у операторов",
        callback_data=f"d:l:{AT_OPERATOR}")])
    rows.append([InlineKeyboardButton(text="← Назад", callback_data="d:l:all")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _keyboard(labelled: list[tuple[Deal, str]],
              active: str) -> InlineKeyboardMarkup:
    """Зрізи й заявки. Без сторінок — увесь список одразу.

    Тільки три зрізи: «Все», «Мои», «Выполненные». Етапи переїхали під
    кнопку «Выбрать заявки» на нижній панелі — вони потрібні рідше, а
    місце в рядку займали постійно.
    """
    def btn(key: str, label: str) -> InlineKeyboardButton:
        return InlineKeyboardButton(
            text=("· " + label) if key == active else label,
            callback_data=f"d:l:{key}")

    rows = [[btn("all", "Все"), btn("mine", "Мои"), btn("done", "✅ Выполненные")]]

    # Вихід із пошуку. Без нього єдиний спосіб повернутись до списку —
    # згадати, що треба натиснути «Все», а людина в цей момент шукає
    # кнопку «назад», якої немає.
    if active.startswith("q:"):
        rows.append([InlineKeyboardButton(text="← Назад к списку",
                                          callback_data="d:l:all")])

    # Кнопка — це і є рядок списку. Спершу список був текстом, а кнопки
    # під ним лише номерами: щоб відкрити задачу, доводилось знайти її
    # рядок очима, а потім знайти той самий номер серед кнопок. Тепер
    # шукати нічого — де прочитав, там і натиснув.
    rows.extend([InlineKeyboardButton(text=text, callback_data=f"d:o:{d.id}")]
                for d, text in labelled)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _trend(now, prev) -> str:
    """Стрілка й наскільки. Без числа стрілка нічого не важить.

    Порожньо, коли порівнювати нема з чим: минулого місяця клієнта могло
    не бути взагалі, і стрілка вгору від нуля означала б «зростання на
    нескінченність».
    """
    if now is None or not prev:
        return ""
    change = (now - prev) / prev * 100
    if abs(change) < 5:
        return " ↔ столько же, сколько в прошлом месяце"
    arrow = "↑ больше на" if change > 0 else "↓ меньше на"
    return f" {arrow} {abs(change):.0f}%, чем в прошлом месяце"


def client_card(title: str, st: dict) -> list[str]:
    """Що ми знаємо про клієнта — над результатами пошуку по чату.

    Замовник просив саме тут: людина шукає клієнта не заради списку
    заявок, а щоб згадати, хто він такий. Список відповідає «які
    заявки», картка — «що це за клієнт».
    """
    if not st:
        return []

    lines = [f"👤 <b>{title}</b>",
             f"Всего заявок: {st['total']}, "
             f"из них в работе {st['open']}, выполнено {st['done']}"
             + (f", провалено {st['failed']}" if st["failed"] else "")]

    if st["last_at"]:
        local = st["last_at"].astimezone(KYIV)
        lines.append(f"Последняя сделка: {local:%d.%m.%Y}")
    if st["top_kind"] is not None and st["top_kind"] in OPERATION_CHOICES:
        lines.append(f"Чаще всего: {OPERATION_LABEL[st['top_kind']]}")
    # «Средний тариф» прибрано (25.10, команда): середнє з тарифів різних
    # типів операцій нічого не означає. Тарифи клієнта по типах — у
    # картці клієнта (👤 Клиент).
    if st["volume_now"] is not None:
        lines.append(f"Объём за месяц: {cards.money(st['volume_now'].quantize(_CENT))} $"
                     + _trend(st["volume_now"], st["volume_prev"]))
    return lines


_CENT = Decimal("0.01")


def _counts(deals: list[Deal]) -> list[str]:
    """Скільки заявок на кожному етапі. Словами, значок праворуч.

    Числа тут важливіші за сам список: людина відкриває дошку з питанням
    «скільки на мені висить», а не «які саме». Порожні етапи не пишемо —
    рядок «Проблема — 0» не інформація, а привід його не читати.
    """
    # Спершу етапи в порядку фільтрів — так рядки збігаються з кнопками.
    # Далі все інше, що трапилось: у пошуку сюди приходять і закриті
    # заявки, а «Выполнено — 12» на запит по клієнту і є головна
    # відповідь. Раніше їх не рахувало нічого, бо серед фільтрів
    # закритих етапів немає.
    order = [s for _, _, s in FILTERS if s is not None]
    order += [s for s in DealStatus if s not in order]

    out = []
    for status in order:
        n = sum(1 for d in deals if d.status is status)
        if n:
            out.append(f"{STATUS_SHORT[status]}: {n} {STATUS_ICON[status]}")
    return out


async def render(session: AsyncSession, staff: TgStaff
                 ) -> tuple[str, InlineKeyboardMarkup, list[Deal], str, int]:
    """Текст дошки, кнопки й самі заявки."""
    key, _ = split_filter(staff.list_filter or first_filter(staff))
    key = LEGACY_FILTERS.get(key, key)

    everything = await _select(session, staff, key)
    deals = everything
    ids = {d.chat_id for d in deals}
    chats = {c.id: c for c in (await session.execute(
        select(TgChat).where(TgChat.id.in_(ids))
    )).scalars()} if ids else {}

    # Сам список — це кнопки, а не текст. Текстом він тут уже був, і
    # разом із кнопками виходило дві копії однієї таблиці: очима шукаєш
    # рядок, потім шукаєш його ж серед кнопок. Посилання «в чат» переїхало
    # на картку — у підписі кнопки посилань не буває.
    #
    # Старі зверху, нові знизу — так просив замовник: список читається як
    # стрічка чату, найсвіжіше біля поля вводу. Із бази беремо, як і
    # раніше, найсвіжіші (інакше при стелі списку свіжі не влазили б), а
    # розвертаємо лише для показу. Закриті («Выполненные») лишаються як є:
    # там найсвіжіша закрита потрібна першою.
    shown = deals if key == "done" else list(reversed(deals))
    notes = await last_notes(session, [d.id for d in shown])
    labelled = [(d, _label(d, chats[d.chat_id].title if d.chat_id in chats else "—",
                           notes.get(d.id)))
                for d in shown]

    # Закриті сьогодні — викресленим блоком над кнопками.
    #
    # Задача, яка щойно зникла з екрана, читається як загублена: людина
    # закрила її й не бачить підтвердження. Тому вона лишається на очах
    # до кінця дня, а завтра знайдеться під кнопкою «✅».
    closed: list[str] = []
    if key != "done":
        # Свої закриті, а не сапортівські. Раніше тут стояв жорсткий
        # «SUPPORT», і оператор бачив унизу чужу роботу як власну.
        today = await deal_repo.closed_today(
            session,
            board="OPERATOR" if staff.acting is StaffRole.OPERATOR else "SUPPORT")
        if today:
            tchats = {c.id: c for c in (await session.execute(
                select(TgChat).where(TgChat.id.in_({d.chat_id for d in today}))
            )).scalars()}
            closed = [
                _closed_row(d, tchats[d.chat_id].title if d.chat_id in tchats else "—")
                for d in today[:10]
            ]

    # Заголовок називає зріз словами. Раніше він брав підпис кнопки, а
    # підписом етапу був значок — виходило «Задачи · ⏳», тобто те саме
    # питання «а це що?», від якого ми й позбувались.
    status = next((s for k, _, s in FILTERS if k == key and s is not None), None)
    if key.startswith("q:"):
        head = f"🔍 <b>Найдено по запросу «{key[2:]}»</b>: {len(everything)}"
    elif key == "done":
        head = f"✅ <b>Выполненные за неделю</b>: {len(everything)}"
    elif status is not None:
        head = (f"<b>{STATUS_SHORT[status]}</b> {STATUS_ICON[status]}"
                f": {len(everything)}")
    elif key == AT_OPERATOR:
        head = f"<b>Заявки у операторов</b>: {len(everything)}"
    elif key == "mine":
        head = f"<b>{MINE_TITLE.get(staff.acting, 'Всего заявок для саппортов')}</b>" \
               f": {len(everything)}"
    else:
        head = f"<b>Заявок всего</b>: {len(everything)}"

    body = [head]

    # Розклад по етапах — у загальному зрізі й у пошуку. У зрізі «в
    # работе» він повторював би заголовок одним рядком.
    #
    # У пошуку він потрібен найбільше: питання до пошуку по клієнту — не
    # «скільки в нього заявок», а «що з ними зараз». Одне число на це не
    # відповідає, і замовник просив саме розбивку.
    if (key == "all" or key.startswith("q:")) and (rows := _counts(deals)):
        body += ["", *rows]

    # Картка клієнта — коли пошук привів в один чат. Якщо знайдене
    # розкидане по різних клієнтах, узагальнювати нема чого: «середній
    # тариф по трьох різних людях» — число, яке ні про що.
    if key.startswith("q:") and deals:
        only = {d.chat_id for d in deals}
        if len(only) == 1:
            chat_id = only.pop()
            stats = await deal_repo.client_stats(session, chat_id)
            name = chats[chat_id].title if chat_id in chats else "Клиент"
            if (card := client_card(name, stats)):
                body += ["", *card]

    # Керівнику — підсумок дня. Він заходить не робити заявки, а знати,
    # як іде день: скільки прийшло, скільки закрили, скільки застрягло.
    # Тому рядок стоїть у нього завжди, а не лише в загальному зрізі.
    if staff.acting is StaffRole.BOSS:
        body += ["", await _day_summary(session)]

    if closed:
        body += ["", *closed,
                 "<i>Эти заявки закрыли сегодня, поэтому они зачёркнуты "
                 "и остаются на виду до конца дня. Завтра их можно будет "
                 "найти кнопкой «✅ Выполненные».</i>"]
    if not deals and not closed:
        if key.startswith("q:"):
            hint = (f"По запросу «{key[2:]}» ничего не нашлось. "
                    f"Попробуйте номер чата (10 и CL10 означают одно и то "
                    f"же), имя клиента или полный номер заявки, "
                    f"например 270826-01.")
        else:
            hint = EMPTY_HINT.get(key, "В этом разделе заявок нет.")
        body.append(f"\n<i>{hint}</i>")

    # Стеля списку. Мовчки обрізати хвіст не можна: людина побачила б
    # неповний список і не дізналась би про це.
    if len(deals) >= LIMIT:
        body.append(f"\n⚠️ <i>Показаны {LIMIT} самых свежих заявок, потому что "
                    f"больше в одно сообщение не помещается. Остальные "
                    f"никуда не делись: «⏳ Выбрать заявки» покажет один "
                    f"этап, «🔍 Поиск сделки» найдёт по номеру чата "
                    f"клиента, а «✅ Выполненные» покажет закрытые.</i>")

    # Пояснення до значків — тільки коли вони справді є в списку.
    #
    # Постійна легенда з чотирьох рядків читається один раз, а займає
    # місце щодня. А от «❓» без пояснення читається як поломка: людина
    # бачить заявку, у якій нема нічого, і не розуміє, це бот загубив
    # дані чи їх не було.
    # Вогник першим, знак питання під ним — порядок від замовника. Він же
    # й правильний за змістом: 🔥 пояснює порядок списку, ❓ — окрему
    # заявку, і читати спершу про список, потім про рядок у ньому.
    if any(d.priority >= PRIORITY_CRITICAL for d in deals):
        body += ["", "<i>🔥 у номера означает, что заявка отмечена срочной "
                     "и поэтому стоит выше остальных. Чтобы снять "
                     "срочность, откройте заявку, нажмите «Редактировать "
                     "данные», потом «Тип операции и приоритет» и выберите "
                     "«Обычная задача».</i>"]
    if any(_unclear(d) for d in deals):
        body += ["", "<i>❓ вместо статуса означает, что бот не разобрал "
                     "заявку: ни суммы, ни курса в сообщении не было. "
                     "Откройте её: внутри написано, что именно бот "
                     "прочитал и чего ему не хватает. Дальше либо кнопка "
                     "«Дописать, что бот не разобрал ✏️», либо «Удалить "
                     "заявку 🗑», если это вообще не заявка.</i>"]

    body += ["", _HINT]
    return "\n".join(body), _keyboard(labelled, key), deals, key, 0


async def _day_summary(session: AsyncSession) -> str:
    """Один рядок про сьогоднішній день.

    Три числа, а не таблиця: керівник дивиться на це між справами, і
    все, що не читається з першого погляду, він читати не буде.
    """
    today = await deal_repo.closed_today(session, board="SUPPORT")
    opened = await deal_repo.list_active(session, board="SUPPORT", limit=LIMIT)
    urgent = sum(1 for d in opened if d.priority >= PRIORITY_CRITICAL)

    parts = [f"закрыто {len(today)}", f"в работе {len(opened)}"]
    if urgent:
        parts.append(f"срочных {urgent}")
    return "<i>За сегодня: " + " · ".join(parts) + "</i>"


# Шпаргалка. Стоїть тільки тут, і це єдине місце, де вона доречна:
# дошка живе в чаті постійно, тому підказку читають один раз і далі вона
# просто не заважає. У листуванні такий текст довелося б слати щоразу.
_HINT = (
    "<i>Нажмите на заявку в списке под этим сообщением, и откроется "
    "карточка этой заявки с кнопками: взять в работу, написать "
    "комментарий, передать оператору, исправить суммы.\n"
    "Кнопка «🔍 Поиск сделки» внизу экрана ищет по номеру чата "
    "(<code>10</code> и <code>CL10</code> означают одно и то же), по имени "
    "клиента или по полному номеру заявки, например 270826-01.</i>"
)


async def refresh(bot: Bot, session: AsyncSession, staff: TgStaff, *,
                  bump: bool = False, force: bool = False) -> None:
    """Оновити таблицю конкретної людини.

    bump — перевидати вниз чату. Потрібно, коли з'явилась нова заявка:
    таблиця, яка лишилась угорі під картками, губиться.

    Крім тих, у кого зараз відкрита картка. Нова заявка приходить у
    чужому чаті й у будь-який момент, зокрема посеред роботи: людина
    дивиться на картку, вписує суму, читає коментар — і тут таблиця
    зникає знизу й з'являється нижче за картку. Виглядає це так, ніби
    картку закрили, а екран перемішали, хоча не сталось нічого: просто
    два повідомлення помінялись місцями.

    Тому той, хто працює, таблицю на місці й лишає: вона оновлюється
    там, де стоїть, нова заявка в ній з'являється, а порядок на екрані
    не міняється. Перевидання вниз лишається для всіх інших — саме для
    них воно й робилось.
    """
    # Людина працює з карткою, а список вона сама прибрала, відкривши
    # заявку. Видавати його знову під картку — рівно те, від чого
    # відкриття заявки її й позбавляє.
    #
    # force — людина сама попросила список (пошук, фільтр, етапи): тоді
    # видаємо, навіть якщо картка відкрита.
    if staff.card_msg_id is not None and staff.list_msg_id is None \
            and not force:
        return

    text, markup, _, _, _ = await render(session, staff)

    if staff.card_msg_id is not None:
        bump = False

    if staff.list_msg_id and not bump:
        if await notify.edit(bot, staff.tg_user_id, staff.list_msg_id,
                             text, markup, "desk"):
            return

    if staff.list_msg_id:
        await notify.delete(bot, staff.tg_user_id, staff.list_msg_id)

    msg_id = await notify.send(bot, staff.tg_user_id, text, markup, "desk")
    if msg_id:
        staff.list_msg_id = msg_id


async def refresh_all(bot: Bot, session: AsyncSession, *,
                      bump: bool = False) -> None:
    """Оновити таблиці всім, у кого є доступ.

    Заявка одна на всіх, тому й таблиці мають розійтись усі одразу.
    Людину, яка ще жодного разу не відкривала бота, пропускаємо: писати
    першим у приватний діалог Telegram не дозволяє.
    """
    for role in (StaffRole.SUPPORT, StaffRole.OPERATOR, StaffRole.TREASURER,
                 StaffRole.BOSS, StaffRole.ADMIN):
        for staff in await staff_repo.with_role(session, role):
            if staff.list_msg_id is None and not bump:
                continue
            await refresh(bot, session, staff, bump=bump)


async def open_card(bot: Bot, session: AsyncSession, staff: TgStaff,
                    deal: Deal, *, fresh: bool = False,
                    into: int | None = None) -> int | None:
    """Показати картку задачі окремим повідомленням.

    `fresh` — прибрати стару картку й надіслати нову вниз чату. Так
    працює натискання заявки в списку: замовник просив, щоб виклик
    задачі закривав попередню й присилав нову. Без цього картка,
    відкрита пів години тому, оновлювалась на місці — тобто десь угорі
    стрічки, куди людина вже не дивиться, і виглядало це як «не
    відкрилось».

    Внутрішні оновлення (після коментаря, зміни етапу) лишаються на
    місці: там картка перед очима, і смикати її вниз щоразу означало б
    гортати чат після кожної дрібниці.
    """
    chat = (await session.execute(
        select(TgChat).where(TgChat.id == deal.chat_id)
    )).scalar_one_or_none()
    title = chat.title if chat else "—"
    client_id = chat.tg_chat_id if chat else None
    notes = await deal_repo.comments(session, deal.id, limit=cards.COMMENTS_SHOWN)

    operator = staff.acting is StaffRole.OPERATOR
    text = (cards.render_operator(deal, title, notes) if operator
            else cards.render_support(deal, title, notes))

    # Перехід у чат клієнта — посиланням у тексті, а не кнопкою: кнопка
    # з URL не вміє стояти поруч із кнопками-діями в одному ряду без
    # того, щоб з'їсти в них ширину. Капсом і жирним, бо це найчастіша
    # дія з картки, і шукати її очима не має бути потреби.
    if client_id and (url := cards.chat_link(client_id, deal.source_msg_tg_id)):
        text += f'\n<a href="{url}"><b>ПЕРЕЙТИ В ЧАТ КЛИЕНТА</b></a>'

    markup = cards.card_actions(deal, staff.acting)

    # Картка — на місці того повідомлення, на яке людина щойно дивилась
    # (список заявок чи сповіщення).
    #
    # Нове повідомлення внизу чату Telegram показує лише тому, хто й так
    # унизу. Хто гортав історію, бачив тільки, що список зник, а картку
    # треба було ще шукати стрілкою вниз. Перетворене на картку
    # повідомлення стоїть саме там, куди людина дивиться.
    if into is not None:
        if await notify.edit(bot, staff.tg_user_id, into, text, markup,
                             deal.public_no):
            if staff.card_msg_id and staff.card_msg_id != into:
                await notify.delete(bot, staff.tg_user_id, staff.card_msg_id)
            if staff.list_msg_id == into:
                staff.list_msg_id = None
            staff.card_msg_id = into
            staff.card_deal_id = deal.id
            return into

    # Якщо картка вже відкрита — перемальовуємо її, а не шлемо другу.
    # Інакше кожна дія додавала б у чат ще одну копію тієї самої задачі.
    if not fresh and staff.card_msg_id and staff.card_deal_id == deal.id:
        if await notify.edit(bot, staff.tg_user_id, staff.card_msg_id,
                             text, markup, deal.public_no):
            return staff.card_msg_id

    if staff.card_msg_id:
        await notify.delete(bot, staff.tg_user_id, staff.card_msg_id)

    msg_id = await notify.send(bot, staff.tg_user_id, text, markup, deal.public_no)

    # Запам'ятовуємо відкриту картку. Панель унизу екрана — річ на рівні
    # чату: вона не знає, під яким повідомленням стоїть, тому «з якою
    # задачею працюємо» треба тримати окремо.
    staff.card_msg_id = msg_id
    staff.card_deal_id = deal.id if msg_id else None
    return msg_id


async def refresh_cards(bot: Bot, session: AsyncSession, deal: Deal) -> None:
    """Перемалювати цю заявку в усіх, у кого вона зараз відкрита.

    На місці, без перевидання вниз: людина дивиться саме на неї, і
    стрибок екрана посеред роботи гірший за тихе оновлення.
    """
    for staff in await staff_repo.watching_deal(session, deal.id):
        try:
            await open_card(bot, session, staff, deal)
        except Exception as exc:  # noqa: BLE001
            log.error("desk.card_refresh_failed", deal=deal.public_no,
                      to=staff.tg_user_id, error=str(exc))


async def close_card(bot: Bot, session: AsyncSession, staff: TgStaff) -> None:
    """Прибрати картку з чату."""
    if staff.card_msg_id:
        await notify.delete(bot, staff.tg_user_id, staff.card_msg_id)
    staff.card_msg_id = None
    staff.card_deal_id = None
