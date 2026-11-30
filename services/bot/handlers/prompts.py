"""Запити тексту в сапорта: «що зробити оператору».

Передача задачі оператору — єдине місце, де бот вимагає від людини написати
щось словами. Це навмисно: розпізнати намір із розмови надійно не вийде, а
помилка тут коштує грошей. Сапорт формулює завдання сам, бот його не читає,
не переписує й не доповнює — лише доставляє.

Стан діалогу ніде не зберігається. Номер задачі кладеться в текст самого
запиту, і звідти ж читається з відповіді. Так механізм переживає перезапуск
бота: словник у пам'яті процесу цього б не пережив, і сапорт лишився б
із запитом, на який ніхто не реагує.
"""

import re
from decimal import Decimal, InvalidOperation

from aiogram import Bot, F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.types import (
    ForceReply,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from fxcore.enums import (
    EDITABLE_FIELDS,
    OPERATION_CHOICES,
    OPERATION_LABEL,
    ChatRole,
    DealStatus,
)
from fxcore.extraction.rules import _DEFAULT_LEXICON
from fxcore.extraction.seed import SEED
from fxcore.logging import get_logger
from fxcore.numbering import DEAL_NO, DEAL_NO_PATTERN, find_no
from fxcore.models.chat import TgChat
from fxcore.models.deal import Deal
from fxcore.repositories import deal as deal_repo
from services.bot import boards, notify

log = get_logger("bot.prompts")

router = Router(name="prompts")
router.message.filter(F.chat.type.in_({"group", "supergroup"}))

# У тексті запиту завжди є номер задачі — з нього ж і відновлюємо зв'язок
PROMPT_MARK = "📝"

# Запит причини закриття. Ті самі принципи: стану ніде не тримаємо, усе
# потрібне лежить у тексті запиту — номер задачі та цільовий етап.
REASON_MARK = "❓"
REASON_RE = re.compile(rf"❓\s*({DEAL_NO_PATTERN})\s*·\s*([A-Z_]+)")

# Коментар і правка поля. Марки різні, бо всі ці обробники ловлять
# будь-яку відповідь у групі й розрізняють свої запити тільки за нею.
COMMENT_MARK = "💬"
# Тип операції — 16 значень. Кнопками це чотири екрани або стіна з
# шістнадцяти пунктів; ні те, ні інше не тримається в межах «дві-три
# кнопки». Тому список показуємо текстом, а відповідь чекаємо числом:
# нуль кнопок і один дотик по клавіатурі.
KIND_MARK = "🏷"
FIELD_MARK = "✒️"
FIELD_RE = re.compile(rf"✒️\s*({DEAL_NO_PATTERN})\s*·\s*([^\n]+)")
# Назва поля в запиті тепер людська («Валюта получения»), а не код.
# Обидва варіанти розуміємо: старі запити ще висять у чатах.
_FIELD_BY_LABEL = {label.casefold(): code
                   for code, label in EDITABLE_FIELDS.items()}


def _field_of(raw: str) -> str:
    raw = raw.strip()
    return _FIELD_BY_LABEL.get(raw.casefold(), raw)

REASON_TITLE = {
    "CLIENT_REFUSED": "Почему клиенту не подошло?",
    "EMERGENCY": "Причина экстренного сброса?",
    "CANCELLED": "Причина отмены?",
    "ON_HOLD": "Почему ставим на паузу?",
    "PROBLEM": "В чём проблема?",
    "CONSULTATION": "О чём консультируем клиента?",
}
# Номер описаний в одному місці — fxcore.numbering.
# Копії регулярки вже колись розійшлись би між файлами, а ціна
# розбіжності тут — мовчазна відмова відповідати людині.
NO_ID = DEAL_NO

# Спосіб сказати «тексту не буде» — щоб людина не була замкнена в запиті,
# якщо натиснула кнопку помилково
SKIP = {"-", "—", "нет", "ні", "skip", "пропустить", "пропустити"}


def cancel_markup() -> InlineKeyboardMarkup:
    """Кнопка «Отмена» під кожним запитом у приватному діалозі.

    До неї спосіб відмовитись був один — набрати «-». Це працює, але про
    це треба знати, а знати про це нізвідки: людина або пише щось зайве,
    аби вийти, або лишається в запиті назавжди. Замовник попросив зробити
    систему легшою, і це найдешевший крок у цей бік.

    У групі кнопки немає: там запит іде з ForceReply, а Telegram не дає
    поєднати клавіатуру відповіді з кнопками під повідомленням.
    """
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Отмена, ничего не менять",
                             callback_data="d:cancel")]])


def prompt_text(deal: Deal) -> str:
    return (
        f"{PROMPT_MARK} <b>{deal.public_no}</b> · что нужно сделать оператору?\n"
        f"<i>Напишите задачу обычным сообщением сюда. Текст уйдёт всем "
        f"операторам как есть, бот его не меняет и не сокращает.\n"
        f"Можно вместо текста прислать фото или файл, например скриншот "
        f"перевода или квитанцию, и он придёт оператору отдельным "
        f"сообщением.\n"
        f"Если передумали, нажмите «Отмена» под этим сообщением.</i>"
    )


def _simple_close(target) -> bool:
    """Простий режим: закриття з причиною проходить з будь-якого стану."""
    from services.bot import cards
    return cards.simple() and target in DealStatus.terminal()


def reason_text(deal: Deal, target: str) -> str:
    return (
        f"{REASON_MARK} <b>{deal.public_no}</b> · {target}\n"
        f"{REASON_TITLE.get(target, 'Причина?')}\n"
        f"<i>Напишите причину обычным сообщением. Она останется в карточке "
        f"заявки навсегда, и через месяц по ней будет видно, почему заявка "
        f"закончилась именно так. Клиент этого не увидит.</i>"
    )


def reason_markup() -> ForceReply:
    return ForceReply(input_field_placeholder="Причина…", selective=True)


def prompt_markup() -> ForceReply:
    # selective — щоб поле відповіді відкрилось лише тому, хто натиснув
    return ForceReply(input_field_placeholder="Задача оператору…", selective=True)


# Валюти й міста звіряємо зі словником бота, а не з окремим списком.
# Два переліки неминуче розійдуться, і вийде безглуздя: бот розпізнає
# «гривны» з переписки, але не приймає їх від власного сапорта.
_CURRENCIES = frozenset(t.maps_to for t in SEED if t.category == "CURRENCY")


def _via_lexicon(raw: str, category: str) -> str | None:
    """Слово людини → значення зі словника. «гривны» → UAH, «Одесса» → Одеса."""
    for h in _DEFAULT_LEXICON.match(raw):
        if h.category == category:
            return h.maps_to
    return None


def parse_field(field: str, raw: str):
    """Значення з тексту людини. Повертає (значення, помилка).

    Помилку формулюємо конкретно: «не число» нічого не пояснює тому, хто
    щойно написав «45 000 грн» і вважає це числом.
    """
    raw = raw.strip()
    if raw in SKIP:
        return None, None                      # «-» очищає поле

    # `to_amount` тут не було, і кнопка «Сумма отправки» мовчки
    # відповідала «это поле не редактируется» — при тому що в меню вона
    # стояла поруч із рештою й виглядала робочою.
    if field in ("from_amount", "to_amount", "rate", "tariff"):
        # «45 000», «45.5», «1,5» — усе це в чатах пишуть як число
        cleaned = raw.replace(" ", "").replace("\u00a0", "").replace(",", ".")
        try:
            value = Decimal(cleaned)
        except (InvalidOperation, ValueError):
            return None, (f"«{raw[:40]}» не похоже на число. "
                          f"Напишите цифрами, например 45000 или 1.5")
        # Тариф буває відʼємним: відсоток беруть не тільки з клієнта, а
        # часом і з себе, і тоді він зменшує виручку, а не збільшує.
        # Суми відʼємними не бувають — там мінус це завжди описка.
        if value < 0 and field != "tariff":
            return None, ("Сумма не может быть отрицательной. "
                          "Напишите число без минуса.")
        if field == "tariff" and not -100 <= value <= 100:
            return None, ("Тариф пишется в процентах и бывает от -100 "
                          "до 100. Минус означает, что процент платим мы, "
                          "а не клиент.")
        return value, None

    if field in ("from_currency", "to_currency"):
        code = raw.upper().replace("$", "USD").replace("€", "EUR").replace("₴", "UAH")
        if code in _CURRENCIES:
            return code, None
        # написали словом — питаємо словник
        if (found := _via_lexicon(raw, "CURRENCY")):
            return found, None
        return None, (f"«{raw[:20]}» бот не знает как валюту. "
                      f"Напишите кодом, например USD, EUR, UAH или USDT.")

    if field == "city":
        # Приводимо до єдиного написання: «Одесса» й «Одеса» мають лягати
        # в базу однаково, інакше пошук і звіти рахуватимуть два міста.
        return (_via_lexicon(raw, "CITY") or raw[:64]), None

    return None, ("Это поле нельзя изменить вручную, бот заполняет его "
                  "сам по переписке.")


def kind_text(deal: Deal) -> str:
    now = OPERATION_LABEL.get(deal.operation_type, "") or "не задан"
    lines = [f"{KIND_MARK} <b>{deal.public_no}</b> · тип операции",
             f"Сейчас: <b>{now}</b>", ""]
    for i, op in enumerate(OPERATION_CHOICES, 1):
        mark = "· " if deal.operation_type is op else "  "
        lines.append(f"{mark}<code>{i:2}</code> {OPERATION_LABEL[op]}")
    lines.append("")
    lines.append("<i>Ответьте на это сообщение номером нужной строки, "
                 "например 3.</i>")
    return "\n".join(lines)


def kind_markup() -> ForceReply:
    return ForceReply(input_field_placeholder="Номер типа…", selective=True)


@router.message(F.reply_to_message)
async def on_kind(message: Message, session: AsyncSession, db_chat: TgChat,
                  bot: Bot) -> None:
    """Відповідь номером на список типів операцій."""
    if db_chat.role is not ChatRole.SUPPORT:
        raise SkipHandler

    parent = message.reply_to_message
    if not parent.from_user or not parent.from_user.is_bot:
        raise SkipHandler
    parent_text = parent.text or parent.caption or ""
    if KIND_MARK not in parent_text:
        raise SkipHandler

    public_no = find_no(parent_text)
    if not public_no:
        raise SkipHandler

    deal = (await session.execute(
        select(Deal).where(Deal.public_no == public_no)
    )).scalar_one_or_none()
    if deal is None:
        await message.reply("Заявка не найдена.")
        return

    raw = (message.text or "").strip()
    if not raw.isdigit() or not 1 <= int(raw) <= len(OPERATION_CHOICES):
        await message.reply(f"Нужен номер от 1 до {len(OPERATION_CHOICES)}.")
        return

    updated = await deal_repo.set_operation(
        session, deal.id, OPERATION_CHOICES[int(raw) - 1],
        actor_name=message.from_user.full_name if message.from_user else "—")
    await session.commit()
    await session.refresh(updated)
    await boards.sync(bot, session, updated)
    await session.commit()

    await notify.delete(bot, message.chat.id, parent.message_id)
    await notify.delete(bot, message.chat.id, message.message_id)
    log.info("deal.operation_set", deal=updated.public_no,
             to=updated.operation_type.value,
             by=message.from_user.full_name if message.from_user else None)


def comment_text(deal: Deal) -> str:
    return (
        f"{COMMENT_MARK} <b>{deal.public_no}</b> · комментарий\n"
        f"<i>Напишите текст обычным сообщением. Он появится внизу карточки "
        f"с вашим именем, и его увидят все, кто откроет эту заявку. "
        f"В чат клиента комментарий не уходит.</i>"
    )


def proof_text(deal: Deal) -> str:
    """Запит підтвердження, яке піде клієнту.

    Тут навмисно сказано, що це піде клієнту, і сказано двічі — у
    заголовку й наприкінці. Це єдине місце, де бот пише не своїм, і
    помилка тут не відкочується: надіслане вже прочитали.
    """
    return (
        f"✅ <b>{deal.public_no}</b> · что отправить клиенту?\n"
        "<i>Это единственное, что бот пишет в чат клиента. Напишите текст "
        "или пришлите фото либо файл, например код выдачи, хеш перевода "
        "или квитанцию.\n"
        "Сразу никуда не уйдёт: сначала покажу, что именно и в какой чат "
        "отправится, и спрошу подтверждение ещё раз.</i>"
    )


def comment_markup() -> ForceReply:
    return ForceReply(input_field_placeholder="Комментарий…", selective=True)


def field_text(deal: Deal, field: str) -> str:
    current = getattr(deal, field, None)
    now = f"\nСейчас: <code>{current}</code>" if current is not None else ""
    return (
        f"{FIELD_MARK} <b>{deal.public_no}</b> · {EDITABLE_FIELDS[field]}"
        f"{now}\n"
        f"<i>{FIELD_HINT.get(field, '')}\n"
        f"Чтобы стереть значение и оставить поле пустым, отправьте «-».</i>"
    )


# Підказка під кожне поле своя. Доти для всіх стояло «например 45000
# или 1.5», і людина, що міняє валюту, читала про суму.
FIELD_HINT = {
    "from_amount": "Напишите сумму цифрами, например 45000. Пробелы и "
                   "запятую вместо точки писать можно.",
    "to_amount": "Напишите сумму цифрами, например 45000. Пробелы и "
                 "запятую вместо точки писать можно.",
    "from_currency": "Напишите валюту кодом: USD, EUR, USDT или UAH. "
                     "Можно и знаком: $, €, ₴.",
    "to_currency": "Напишите валюту кодом: USD, EUR, USDT или UAH. "
                   "Можно и знаком: $, €, ₴.",
    "rate": "Напишите курс числом, например 45,05.",
    "tariff": "Напишите тариф в процентах, без знака процента, например "
              "1,5. Если процент платим мы, поставьте минус: -0,5.",
}


def field_markup(field: str) -> ForceReply:
    return ForceReply(input_field_placeholder=EDITABLE_FIELDS[field],
                      selective=True)


@router.message(F.reply_to_message)
async def on_comment(message: Message, session: AsyncSession, db_chat: TgChat,
                     bot: Bot) -> None:
    """Відповідь на запит коментаря."""
    if db_chat.role not in (ChatRole.SUPPORT, ChatRole.OPERATOR):
        raise SkipHandler

    parent = message.reply_to_message
    if not parent.from_user or not parent.from_user.is_bot:
        raise SkipHandler
    parent_text = parent.text or parent.caption or ""
    if COMMENT_MARK not in parent_text:
        raise SkipHandler

    m = NO_ID.search(parent_text)
    if not m:
        raise SkipHandler

    deal = (await session.execute(
        select(Deal).where(Deal.public_no == m.group(1))
    )).scalar_one_or_none()
    if deal is None:
        await message.reply("Заявка не найдена.")
        return

    body = (message.text or "").strip()
    if not body or body in SKIP:
        await notify.delete(bot, message.chat.id, parent.message_id)
        await notify.delete(bot, message.chat.id, message.message_id)
        return

    board = "SUPPORT" if db_chat.role is ChatRole.SUPPORT else "OPERATOR"
    await deal_repo.add_comment(
        session, deal.id, body, board=board,
        author_name=message.from_user.full_name if message.from_user else "—",
        human=True,
    )
    deal.revision += 1
    await session.commit()
    await session.refresh(deal)

    # Без bump: коментар не міняє стану задачі, і тягати картку вниз
    # чату щоразу означало б, що активне обговорення витісняє з очей усі
    # інші задачі.
    await boards.sync(bot, session, deal)
    await session.commit()

    await notify.delete(bot, message.chat.id, parent.message_id)
    await notify.delete(bot, message.chat.id, message.message_id)
    log.info("deal.comment", deal=deal.public_no, board=board,
             by=message.from_user.full_name if message.from_user else None)


@router.message(F.reply_to_message)
async def on_field(message: Message, session: AsyncSession, db_chat: TgChat,
                   bot: Bot) -> None:
    """Відповідь на запит нового значення поля."""
    if db_chat.role is not ChatRole.SUPPORT:
        raise SkipHandler

    parent = message.reply_to_message
    if not parent.from_user or not parent.from_user.is_bot:
        raise SkipHandler

    m = FIELD_RE.search(parent.text or parent.caption or "")
    if not m:
        raise SkipHandler

    public_no, field = m.group(1), _field_of(m.group(2))
    deal = (await session.execute(
        select(Deal).where(Deal.public_no == public_no)
    )).scalar_one_or_none()
    if deal is None:
        await message.reply("Заявка не найдена.")
        return

    raw = (message.text or "").strip()
    value, error = parse_field(field, raw)
    if error:
        # Запит лишаємо на місці: людина має куди відповісти ще раз,
        # не шукаючи кнопку заново.
        await message.reply(error)
        return

    updated, refusal = await deal_repo.set_field(
        session, deal.id, field, value,
        actor_name=message.from_user.full_name if message.from_user else "—",
    )
    if updated is None:
        await message.reply(refusal or "Не получилось")
        return

    await session.commit()
    await session.refresh(updated)
    await boards.sync(bot, session, updated)
    await session.commit()

    await notify.delete(bot, message.chat.id, parent.message_id)
    await notify.delete(bot, message.chat.id, message.message_id)
    log.info("deal.field_edited", deal=updated.public_no, field=field,
             by=message.from_user.full_name if message.from_user else None)


@router.message(F.reply_to_message)
async def on_reason(message: Message, session: AsyncSession, db_chat: TgChat,
                    bot: Bot) -> None:
    """Відповідь на запит причини — закриваємо задачу з нею.

    Причина обов'язкова саме тому, що ці способи закриття рідкісні. Через
    місяць «чому половина угод скасована» — питання без відповіді, якщо
    причину не спитати в момент дії.
    """
    if db_chat.role not in (ChatRole.SUPPORT, ChatRole.OPERATOR):
        raise SkipHandler

    parent = message.reply_to_message
    if not parent.from_user or not parent.from_user.is_bot:
        raise SkipHandler

    m = REASON_RE.search(parent.text or parent.caption or "")
    if not m:
        raise SkipHandler

    public_no, target_raw = m.group(1), m.group(2)
    try:
        target = DealStatus(target_raw)
    except ValueError:
        raise SkipHandler

    deal = (await session.execute(
        select(Deal).where(Deal.public_no == public_no)
    )).scalar_one_or_none()
    if deal is None:
        await message.reply("Заявка не найдена.")
        return

    board = "SUPPORT" if db_chat.role is ChatRole.SUPPORT else "OPERATOR"
    if (board == "OPERATOR" and target is DealStatus.CLIENT_REFUSED
            and _simple_close(target)):
        # Простий режим: оператор «не смог» — заявка йде сапорту з причиною.
        from fxcore.repositories import staff as _staff_repo
        from services.bot.handlers import opflow
        uid = message.from_user.id if message.from_user else None
        who = ((await _staff_repo.get(session, uid)) if uid else None)
        await opflow.operator_result(
            bot, session, deal, kind="fail",
            by=(who.name if who else None)
            or (message.from_user.full_name if message.from_user else "—"),
            uid=uid, reason=(message.text or "").strip()[:300] or None)
        await notify.delete(bot, message.chat.id, message.reply_to_message.message_id)
        await notify.delete(bot, message.chat.id, message.message_id)
        return
    updated, refusal = await deal_repo.set_stage(
        session, deal.id, target,
        actor_name=message.from_user.full_name if message.from_user else "—",
        board=board,
        reason=(message.text or "").strip()[:500] or None,
        force=_simple_close(target),
    )
    if updated is None:
        await message.reply(refusal or "Не получилось")
        return

    await session.commit()
    await session.refresh(updated)
    await boards.sync(bot, session, updated, bump=True)
    await session.commit()

    await notify.delete(bot, message.chat.id, parent.message_id)
    await notify.delete(bot, message.chat.id, message.message_id)

    log.warning("deal.closed_with_reason", deal=updated.public_no,
                status=target.value, board=board,
                by=message.from_user.full_name if message.from_user else None)


@router.message(F.reply_to_message)
async def on_reply(message: Message, session: AsyncSession, db_chat: TgChat,
                   bot: Bot) -> None:
    """Відповідь на запит бота — це і є текст задачі для оператора.

    Усе, що запитом не є, віддаємо далі через SkipHandler. Звичайний
    `return` тут означав би, що подія оброблена, і наступні роутери її вже
    не побачать: цей обробник ловить БУДЬ-ЯКУ відповідь у групі, і в
    клієнтському чаті реплаї просто зникали б з аналізу.
    """
    if db_chat.role is not ChatRole.SUPPORT:
        log.debug("prompts.skip", reason="not_support_chat", chat=db_chat.tg_chat_id)
        raise SkipHandler

    parent = message.reply_to_message
    if not parent.from_user or not parent.from_user.is_bot:
        log.debug("prompts.skip", reason="parent_not_from_bot")
        raise SkipHandler
    parent_text = parent.text or parent.caption or ""
    if PROMPT_MARK not in parent_text:
        # звичайна відповідь на картку в чаті сапортів — не запит задачі
        log.debug("prompts.skip", reason="parent_not_prompt")
        raise SkipHandler

    m = NO_ID.search(parent_text)
    if not m:
        log.info("prompts.skip", reason="no_deal_number", parent=parent_text[:60])
        raise SkipHandler

    deal = (await session.execute(
        select(Deal).where(Deal.public_no == m.group(1))
    )).scalar_one_or_none()
    if deal is None:
        await message.reply("Заявка не найдена, возможно её уже закрыли или удалили.")
        return

    body = (message.text or "").strip()
    skipped = body.lower() in SKIP

    if not skipped:
        deal.operator_task_text = body[:2000]

    # Статус не чіпаємо: він один на всю роботу. Передача оператору
    # видно з того, що в задачі з'явився текст завдання — саме на це
    # дивиться Deal.at_operator.
    deal.revision += 1

    await session.commit()
    await session.refresh(deal)

    # Картка переїжджає вниз і показує щойно написану задачу — це і є
    # підтвердження. Окреме «✅ передана оператору» тут зайве: разом із
    # запитом і відповіддю виходило чотири повідомлення на одну дію,
    # і дошка тонула в службовій переписці.
    await boards.sync(bot, session, deal, bump=True)
    await session.commit()

    # Прибираємо запит і відповідь: обидва вже відпрацювали, а текст задачі
    # тепер живе в картці. Видалення чужого повідомлення потребує прав
    # адміністратора — якщо їх немає, просто лишиться зайвий рядок.
    await notify.delete(bot, message.chat.id, parent.message_id)
    await notify.delete(bot, message.chat.id, message.message_id)

    log.info("deal.task_written", deal=deal.public_no,
             chars=len(body), skipped=skipped, by=message.from_user.full_name)
