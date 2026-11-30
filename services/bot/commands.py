"""Меню команд у чаті — те, що замовник називає «міні-застосунком».

Уточнили: йдеться не про Telegram Mini App, а про набір команд, який
з'являється по кнопці «/» у полі вводу.

Ключова вимога — **клієнт цього не бачить**. Telegram дозволяє задати
команди для конкретного чату, тому дошкам ставимо повний набір, а
клієнтським чатам — порожній. Порожній саме задаємо, а не лишаємо як є:
глобальний список успадкувався б і туди.
"""

from aiogram import Bot
from aiogram.types import (
    BotCommand,
    BotCommandScopeAllGroupChats,
    BotCommandScopeAllPrivateChats,
    BotCommandScopeChat,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

from fxcore.enums import ChatRole, StaffRole
from fxcore.logging import get_logger

log = get_logger("bot.commands")

# Два набори, бо команди працюють у різних місцях.
#
# Раніше список був один і показувався скрізь. У приватному діалозі це
# означало, що половина пунктів відповідає «только на досках»: вони
# налаштовують ЧАТ, а приватний діалог дошкою не буває. Меню, у якому
# половина пунктів не працює, вчить не відкривати меню взагалі.
#
# У приваті лишилось те, що там справді робиться. Заявки в приваті
# відкривають кнопками панелі, тому команд для них тут немає — крім
# «нової», бо її зручно кинути з клієнтського чату теж.
PRIVATE_COMMANDS = [
    BotCommand(command="fx_new", description="➕ Завести заявку вручную"),
    BotCommand(command="fx_panel", description="⌨️ Вернуть панель кнопок"),
    BotCommand(command="fx_team", description="👥 Кто в системе"),
    BotCommand(command="fx_grant", description="🔑 Выдать доступ"),
    BotCommand(command="fx_as", description="👀 Побыть другой ролью"),
    BotCommand(command="fx_inv",
               description="🔍 Счета клиента по номеру чата"),
    BotCommand(command="fx_sheet", description="📊 Долить счета в таблицу"),
    BotCommand(command="fx_sheet_check",
               description="🔍 Проверить связь с таблицей"),
    BotCommand(command="fx_archive", description="📦 Свернуть день в архив"),
    BotCommand(command="fx_help", description="❓ Справка"),
]

# Групові дошки. Зараз вимкнені (GROUP_BOARDS), але набір лишається —
# разом із самими дошками, які замовник допускає повернути операторам.
BOARD_COMMANDS = [
    BotCommand(command="fx_tasks", description="📋 Список заявок"),
    BotCommand(command="fx_find", description="🔍 Найти заявку"),
    BotCommand(command="fx_new", description="➕ Завести заявку вручную"),
    BotCommand(command="fx_check", description="🔄 Разобрать чат сейчас"),
    BotCommand(command="fx_status", description="ℹ️ Состояние чата"),
    BotCommand(command="fx_stats", description="📊 Сводка за 7 дней"),
    BotCommand(command="fx_terms", description="📖 Незнакомые слова"),
    BotCommand(command="fx_chats", description="💬 Где работает бот"),
    BotCommand(command="fx_links", description="🔗 Где не работает «В чат»"),
    BotCommand(command="fx_help", description="❓ Справка"),
]


async def apply(bot: Bot, chats) -> None:
    """Розставити меню по чатах.

    Викликається на старті й після кожної зміни ролі: набір команд
    залежить саме від ролі, і без переприсвоєння колишня дошка лишалась
    би з меню, яке їй уже не належить.
    """
    # За замовчуванням у групах команд немає — щоб новий клієнтський чат
    # не отримав меню раніше, ніж ми до нього дійдемо.
    try:
        await bot.set_my_commands([], scope=BotCommandScopeAllGroupChats())
    except Exception as exc:  # noqa: BLE001
        log.warning("commands.default_failed", error=str(exc))

    # У приватних діалогах — навпаки, повний набір. Роль чату там завжди
    # «клієнт», і якби ми йшли за нею, співробітник у власному діалозі
    # лишився б без меню взагалі. Хто не має доступу, все одно бачить
    # тільки «доступа нет» — команди йому нічого не відкривають.
    try:
        await bot.set_my_commands(PRIVATE_COMMANDS,
                                  scope=BotCommandScopeAllPrivateChats())
    except Exception as exc:  # noqa: BLE001
        log.warning("commands.private_failed", error=str(exc))

    for chat in chats:
        if chat.chat_type == "private":
            continue      # уже покрито областю всіх приватних діалогів
        want = BOARD_COMMANDS if chat.role in (ChatRole.SUPPORT,
                                               ChatRole.OPERATOR) else []
        try:
            await bot.set_my_commands(
                want, scope=BotCommandScopeChat(chat_id=chat.tg_chat_id))
        except Exception as exc:  # noqa: BLE001
            # Чат міг зникнути або бот міг вилетіти з нього — це не привід
            # зупиняти розставляння в решті.
            log.info("commands.skip", chat=chat.tg_chat_id, error=str(exc))

    log.info("commands.applied", chats=len(chats))


async def attach_keys(bot: Bot, chat_id: int,
                      role: StaffRole | None = None) -> int | None:
    """Поставити нижню клавіатуру на дошку. Повертає id повідомлення.

    Telegram не має способу «просто задати» клавіатуру — вона живе на
    конкретному повідомленні. Перша версія надсилала службове й одразу
    видаляла його, щоб не смітити в чаті: клавіатура зникала разом із
    ним, і панелі просто не з'являлось.
    #
    Тому повідомлення лишається. Одне на дошку, коротке — ціна за те,
    щоб кнопки взагалі були.
    """
    try:
        msg = await bot.send_message(
            chat_id,
            "⌨️ <b>Панель включена</b>\n"
            "<i>Кнопки появились внизу экрана, под полем ввода. Если их "
            "не видно, нажмите значок клавиатуры справа от поля, там "
            "где обычно смайлики.\n"
            "Начните с «📋 Список заявок»: он покажет все заявки, и по "
            "нажатию на любую строку откроется карточка этой заявки.</i>",
            reply_markup=keys_for(role),
        )
        return msg.message_id
    except Exception as exc:  # noqa: BLE001
        log.warning("keys.failed", chat=chat_id, error=str(exc))
        return None


# ── Клавіатура з іконками ────────────────────────────────────────────────
#
# Те, що замовник бачив в інших ботів: великі кнопки під полем вводу.
# На відміну від «/» їх видно завжди й не треба нічого набирати.
#
# Одна особливість: натискання надсилає в чат звичайне повідомлення.
# Бот його одразу прибирає, але частку секунди воно видно. Тому
# клавіатуру ставимо тільки на дошки — у клієнтському чаті будь-який
# наш слід зайвий.
#
# Панель схудла: дії над заявкою переїхали під саму картку, бо панель
# статична й не знає, з чим працюють — «Взять в работу» стояло в ній
# навіть тоді, коли брати нічого. Лишилось те, що справді не залежить
# від заявки: як побачити список, як звузити, як знайти.
#
# Ролі тут більше не розрізняються: різне в них — саме дії над заявкою,
# а вони тепер на картці.
BOARD_KEYS = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="📋 Список заявок"),
         KeyboardButton(text="➕ Новая заявка")],
        [KeyboardButton(text="⏳ Выбрать заявки"),
         KeyboardButton(text="🔍 Поиск сделки")],
        [KeyboardButton(text="⏹ Статус заявки"),
         KeyboardButton(text="✖️ Свернуть заявку")],
        # Рахунки окремим рядком, а не поруч зі «Свернуть»: сусідні
        # кнопки натискають помилково, а ці дві про зовсім різне.
        [KeyboardButton(text="🧾 Счета клиента")],
    ],
    resize_keyboard=True,
    is_persistent=True,
    input_field_placeholder="Список заявок · Поиск сделки",
)


def keys_for(role: StaffRole | None = None) -> ReplyKeyboardMarkup:
    """Панель однакова для всіх ролей. Аргумент лишився, бо викликачі
    його передають, і мовчазна зміна сигнатури нічого не покращила б."""
    return BOARD_KEYS


KEY_ACTIONS = {
    "📋 Список заявок": "tasks",
    "➕ Новая заявка": "new",
    "⏳ Выбрать заявки": "stages",
    "🔍 Поиск сделки": "find",
    "🧾 Счета клиента": "invfind",
    "⏹ Статус заявки": "status",
    # «Свернуть», а не «Закрыть»: кнопка прибирає картку з екрана, а не
    # закриває заявку. Закриття живе в «⏹ Статус заявки» під підписом
    # «✅ Закрыта»,
    # і два однакових слова на дві різні дії плутали б щодня.
    "✖️ Свернуть заявку": "close",
}
