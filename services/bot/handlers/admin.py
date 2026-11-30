"""Команди керування чатами. Працюють у самому чаті, доступні адмінам групи."""

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from sqlalchemy.ext.asyncio import AsyncSession

from fxcore.enums import STATUS_LABEL, ChatRole, DealStatus
from fxcore.logging import get_logger
from fxcore.models.chat import TgChat
from fxcore.enums import STATUS_ICON
from fxcore.repositories import chat as chat_repo
from fxcore.repositories import deal as deal_repo
from fxcore.repositories import lexicon as lex_repo
from fxcore.repositories import message as msg_repo
from fxcore.repositories import report as report_repo
from fxcore.repositories import staff as staff_repo
from services.bot import cards, commands, desk, notify, routing
from services.bot.window import Debouncer

log = get_logger("bot.admin")

router = Router(name="admin")
# /fx_id має працювати і в операторському чаті, і в приватному — щоб дізнатись id


async def _is_chat_admin(bot: Bot, chat_id: int, user_id: int) -> bool:
    try:
        member = await bot.get_chat_member(chat_id, user_id)
        return member.status in {"creator", "administrator"}
    except Exception:  # noqa: BLE001
        return False


async def _may_change_chat(message: Message, bot: Bot) -> bool:
    """Чи можна цій людині міняти налаштування ЦЬОГО чату.

    Команди нижче налаштовують чат: його роль, збір повідомлень, вікно.
    У приватному діалозі налаштовувати нічого — діалог не буває дошкою,
    і адміністраторів у нього теж не буває.

    Перевірка й раніше давала тут «нет», але казала про це так, ніби
    людині бракує прав: адміністратор системи набирав /fx_role у себе в
    боті й читав «команда только для администраторов чата». Права були,
    команда просто не про це. Тому окремо називаємо саме причину.
    """
    if message.chat.type == "private":
        await message.reply(
            "Это команда для <b>групп</b>, она настраивает чат, "
            "а не человека.\n\n"
            "Роли людям выдаются здесь:\n"
            "<code>/fx_grant &lt;id&gt; support|operator|treasurer|boss|admin|none</code>\n"
            "<i>Кто уже в системе: /fx_team</i>")
        return False

    if not message.from_user or not await _is_chat_admin(
            bot, message.chat.id, message.from_user.id):
        await message.reply("Команда доступна только администраторам чата.")
        return False

    return True


@router.message(Command("fx_status"))
async def cmd_status(
    message: Message, session: AsyncSession, db_chat: TgChat, debouncer: Debouncer
) -> None:
    recent = await msg_repo.recent(session, db_chat.id, limit=db_chat.window_size)
    state = "✅ включён" if db_chat.is_enabled else "⛔️ выключен"
    waiting = debouncer.is_waiting(db_chat.id)
    await message.reply(
        f"<b>FX-CRM</b>\n"
        f"Чат: <code>{db_chat.tg_chat_id}</code>\n"
        f"Роль: {ROLE_RU[db_chat.role]}\n"
        f"Сбор: {state}\n"
        f"В окне: {len(recent)} / {db_chat.window_size}\n"
        f"Ожидает обработки: {debouncer.pending(db_chat.id)}\n"
        f"Таймер тишины: {'идёт' if waiting else 'не запущен'}\n"
        f"Последнее сообщение: {db_chat.last_message_at or 'нет'}\n"
        f"Ссылки на сообщения: "
        f"{'✅ работают' if cards.supports_links(db_chat.tg_chat_id) else '⛔️ нет (обычная группа)'}\n"
        + await _open_deals_line(session, db_chat)
        + _link_warning(db_chat)
    )


async def _open_deals_line(session: AsyncSession, db_chat: TgChat) -> str:
    """Які задачі цього чату ще відкриті.

    Поки задача відкрита, нові повідомлення вливаються в неї, а не створюють
    картку. Ззовні це виглядає як «бот перестав працювати», і без цього
    рядка причину видно тільки в логах.
    """
    rows = await deal_repo.open_in_chat(session, db_chat.id)
    if not rows:
        return "Открытых задач нет\n"
    lines = ["<b>Открытые задачи</b> <i>(новые сообщения дополняют их)</i>"]
    for d in rows[:5]:
        lines.append(f"  {STATUS_ICON[d.status]} {d.public_no}: "
                     f"{STATUS_LABEL[d.status]}")
    return "\n".join(lines) + "\n"


async def _clean_up(command: Message, reply: Message, db_chat: TgChat) -> None:
    """Прибрати команду й відповідь із клієнтського чату.

    У чаті клієнта не має лишатись сліду наших налаштувань: клієнту не треба
    знати ні що ми ввімкнули збір, ні що бот узагалі щось із чатом робить.
    На дошках лишаємо як є — там це свої й корисно.
    """
    if db_chat.role is not ChatRole.CLIENT:
        return
    await notify.delete_after(
        command.bot, command.chat.id, 6, reply.message_id, command.message_id
    )


@router.message(Command("fx_on"))
async def cmd_enable(
    message: Message, session: AsyncSession, db_chat: TgChat, bot: Bot
) -> None:
    if not await _may_change_chat(message, bot):
        return

    await chat_repo.set_enabled(session, db_chat.tg_chat_id, True)
    log.info("chat.enabled", chat=db_chat.tg_chat_id, by=message.from_user.id)
    sent = await message.reply("✅ Сбор включён" + _link_warning(db_chat))
    await _clean_up(message, sent, db_chat)


ROLE_RU = {
    ChatRole.CLIENT: "чат с клиентом",
    ChatRole.SUPPORT: "доска саппортов (этап 1)",
    ChatRole.OPERATOR: "доска операторов (этап 2)",
}


@router.message(Command("fx_role"))
async def cmd_role(
    message: Message, session: AsyncSession, db_chat: TgChat, bot: Bot
) -> None:
    """Призначити роль чату: /fx_role support|operator|client

    Роль вирішує все: у CLIENT бот майже мовчить, у SUPPORT і OPERATOR
    показує дошки. Помилка тут означає, що картки поїдуть до клієнтів,
    тому команда доступна тільки адмінам групи.
    """
    if not await _may_change_chat(message, bot):
        return

    parts = (message.text or "").split()
    if len(parts) < 2:
        await message.reply(
            f"Сейчас: <b>{ROLE_RU[db_chat.role]}</b>\n\n"
            "Изменить: <code>/fx_role client|support|operator</code>"
        )
        return

    try:
        role = ChatRole(parts[1].strip().upper())
    except ValueError:
        await message.reply("Роль должна быть одной из: client, support, operator")
        return

    here = message.chat.id

    # Дошка має бути одна на роль: дві означали б, що половина карток
    # ходить у чат, про який ніхто не пам'ятає.
    if role in (ChatRole.SUPPORT, ChatRole.OPERATOR):
        existing = [c for c in await chat_repo.boards(session, role)
                    if c.tg_chat_id != here]

        # Роль передається, а не блокується.
        #
        # Раніше тут була відмова: «спершу зніміть роль в іншому чаті».
        # Вона виявилась пасткою. Після підвищення групи до супергрупи в
        # базі лишається старий рядок із роллю, а зайти в ту групу й
        # виконати команду вже неможливо — її не існує. Людина впиралась
        # у пораду, яку фізично не могла виконати.
        #
        # Двічі я намагався розпізнати такий рядок автоматично — через
        # доступність чату й через порівняння id, які повертає Telegram.
        # Обидва рази поведінка API виявилась іншою, ніж я припускав.
        # Тому тепер рішення не залежить від здогадів про Telegram:
        # роль просто переходить сюди, а чати, які її втратили, названі
        # прямо у відповіді. Помилкове призначення видно одразу й
        # виправляється тією ж командою в потрібному чаті.
        for chat in existing:
            await chat_repo.set_role(session, chat.tg_chat_id, ChatRole.CLIENT)
            log.warning("chat.role_taken_over", from_chat=chat.tg_chat_id,
                        title=chat.title, to_chat=here, role=role.value,
                        by=message.from_user.id)
            # Попереджаємо і той бік — якщо він ще існує й доступний.
            await notify.send(
                bot, chat.tg_chat_id,
                f"⚠️ Роль <b>{ROLE_RU[role]}</b> передана в другой чат.\n"
                f"<i>Карточки теперь уходят туда.</i>",
                None, "role",
            )

        if existing:
            names = ", ".join(f"«{c.title}»" for c in existing)
            handover = f"\n<i>Роль снята с: {names}</i>"
        else:
            handover = ""

    await chat_repo.set_role(session, here, role)
    routing.invalidate()
    await session.commit()
    await commands.apply(bot, await chat_repo.list_all(session))
    if role in (ChatRole.SUPPORT, ChatRole.OPERATOR):
        await commands.attach_keys(bot, here)
    log.info("chat.role_set", chat=here, role=role.value,
             by=message.from_user.id)
    await message.reply(f"✅ Роль чата: <b>{ROLE_RU[role]}</b>"
                        + (handover if role in (ChatRole.SUPPORT, ChatRole.OPERATOR) else "")
                        + _link_warning(db_chat))



# Кнопка «В чат» — половина цінності картки: без неї сапорт мусить шукати
# розмову руками. Мовчазна її відсутність виглядає як поломка бота, тому
# попереджаємо в момент налаштування, коли це ще легко виправити.
SUPERGROUP_HINT = (
    "\n\n⚠️ <b>Это обычная группа, а не супергруппа.</b>\n"
    "Кнопка «↗ В чат» на карточках работать не будет: у сообщений "
    "обычной группы нет адреса.\n"
    "<i>Как исправить: Настройки группы → История чата для новых "
    "участников → Видимая. Telegram сам преобразует группу, "
    "переписка сохранится.</i>"
)


def _link_warning(db_chat: TgChat) -> str:
    if db_chat.role is ChatRole.CLIENT and not cards.supports_links(db_chat.tg_chat_id):
        return SUPERGROUP_HINT
    return ""


@router.message(Command("fx_staff"))
async def cmd_staff(message: Message, session: AsyncSession) -> None:
    """Хто записаний як наш співробітник.

    Список збирається сам: хто пише на дошці або тисне там кнопку. Побічний
    ефект — той, хто налаштовує систему, теж туди потрапляє, і потім не може
    перевірити її від імені клієнта. Тому список має бути видимим і знімним.
    """
    rows = await staff_repo.all_rows(session)
    if not rows:
        await message.reply("Список сотрудников пуст.")
        return

    lines = ["<b>Сотрудники</b>", "<i>Их сообщения не создают задач</i>", ""]
    for r in rows:
        me = " ← это вы" if message.from_user and r.tg_user_id == message.from_user.id else ""
        lines.append(f"· {r.name or r.tg_user_id}{me}")
    lines += ["", "<i>Побыть клиентом для проверки: /fx_unstaff</i>"]
    await message.reply("\n".join(lines))


@router.message(Command("fx_unstaff"))
async def cmd_unstaff(message: Message, session: AsyncSession) -> None:
    """Побути клієнтом — щоб перевірити розпізнавання від його імені.

    Це перемикач, а не видалення. Поки роль була властивістю чату, тут
    працювало видалення рядка й нічого не коштувало. Відколи роль у
    людини, той самий рядок тримає ще й доступ — і команда для тесту
    забирала права назавжди, причому тихо.

    Тому роль лишається на місці, змінюється лише те, як бот рахує
    повідомлення цієї людини в клієнтських чатах.
    """
    if not message.from_user:
        return

    row = await staff_repo.get(session, message.from_user.id)
    if row is None:
        await message.reply("Вас бот ещё не видел. Напишите ему в личные сообщения, и тогда команда заработает.")
        return

    row = await staff_repo.act_as_client(session, message.from_user.id,
                                         not row.acts_as_client)
    await session.commit()
    # Ще раз — уже після коміту. Перше скидання в act_as_client стоїть до
    # нього, і якщо між ними хтось прочитав список своїх (розбір чату
    # робить це постійно), у кеш на хвилину лягав старий стан. Так і
    # сталось на перевірці PayPal: режим вимкнули, одразу відповіли
    # посиланням — і бот ще хвилину вважав це повідомленням клієнта.
    staff_repo.invalidate()

    if row.acts_as_client:
        await message.reply(
            "✅ <b>Режим проверки включён</b>\n"
            "<i>Ваши сообщения в клиентских чатах теперь создают задачи. "
            "Доступ и роль остались при вас.</i>\n"
            "Выключить: <code>/fx_unstaff</code> ещё раз."
        )
    else:
        await message.reply(
            "✅ <b>Режим проверки выключен</b>\n"
            "<i>Ваши сообщения снова не создают задач.</i>"
        )


@router.message(Command("fx_off"))
async def cmd_disable(
    message: Message, session: AsyncSession, db_chat: TgChat, bot: Bot
) -> None:
    if not await _may_change_chat(message, bot):
        return

    await chat_repo.set_enabled(session, db_chat.tg_chat_id, False)
    log.info("chat.disabled", chat=db_chat.tg_chat_id, by=message.from_user.id)
    sent = await message.reply("⛔️ Сбор выключен")
    await _clean_up(message, sent, db_chat)


@router.message(Command("fx_window"))
async def cmd_window(message: Message, session: AsyncSession, db_chat: TgChat) -> None:
    """Показує вміст вікна — зручно для налагодження правил витягування."""
    items = await msg_repo.recent(session, db_chat.id, limit=db_chat.window_size)
    if not items:
        await message.reply("Окно пустое.")
        return

    lines = []
    for m in items[-10:]:
        mark = "📎" if m.has_media else "·"
        body = (m.text or "")[:60]
        lines.append(f"{mark} <b>{m.sender_name or '—'}</b>: {body}")

    await message.reply(f"Последние {len(lines)} из {len(items)}:\n\n" + "\n".join(lines))


@router.message(Command("fx_check"))
async def cmd_check(message: Message, db_chat: TgChat, debouncer: Debouncer) -> None:
    """Примусово запустити аналіз, не чекаючи тиші."""
    await debouncer.flush_now(db_chat.id)
    await message.reply("Анализ запущен.")


@router.message(Command("fx_stats"))
async def cmd_stats(message: Message, session: AsyncSession) -> None:
    """Зведення за 7 днів — це і є звіт для здачі першого етапу."""
    ov = await report_repo.overview(session, days=7)
    dl = await report_repo.deals_summary(session, days=7)
    lx = await lex_repo.stats(session)
    chats = await report_repo.by_chat(session, days=7)
    hours = await report_repo.by_hour(session, days=7)

    lines = [
        "<b>📊 Сводка за 7 дней</b>",
        "",
        f"Чатов подключено: <b>{ov['chats']}</b>",
        f"Сообщений: <b>{ov['messages']}</b>  (~{ov['per_day']}/день)",
        f"Из них флуд: <b>{ov['noise']}</b> ({ov['noise_pct']}%)",
        f"По делу: <b>{ov['meaningful']}</b>",
    ]

    lines += ["", "<b>Задачи</b>", f"Всего создано: <b>{dl['total']}</b>"]
    names = {str(s): STATUS_LABEL[s].lower() for s in DealStatus}
    for st, data in sorted(dl["by_status"].items(), key=lambda x: -x[1]["count"]):
        lines.append(f"  · {names.get(st, st)}: {data['count']} "
                     f"(уверенность {int(data['avg_confidence'] * 100)}%)")
    if dl["total"]:
        lines.append(f"Требует ручной проверки: <b>{dl['review_pct']}%</b>")

    if chats:
        lines += ["", "<b>По чатам</b>"]
        for c in chats[:5]:
            lines.append(f"  · {c['title']}: {c['messages']} "
                         f"(по делу {c['meaningful']}, фото {c['media']})")

    if hours:
        peak = sorted(hours, key=lambda x: -x[1])[:3]
        lines += ["", "<b>Пиковые часы</b>: " +
                  ", ".join(f"{h}:00 ({c})" for h, c in peak)]

    lines += ["", f"<b>Словарь</b>: {lx['total']} терминов, "
                  f"{lx['candidates']} новых слов ждут добавления"]

    await message.reply("\n".join(lines))


@router.message(Command("fx_terms"))
async def cmd_terms(message: Message, session: AsyncSession) -> None:
    """Слова, яких немає у словнику — план його поповнення."""
    cands = await lex_repo.top_candidates(session, limit=20)
    if not cands:
        await message.reply("Новых слов пока нет.")
        return

    lines = ["<b>Незнакомые слова</b>", "<i>чем чаще встречается, тем важнее добавить</i>", ""]
    for c in cands:
        lines.append(f"  <code>{c.term_norm}</code> — {c.occurrences}×")
    await message.reply("\n".join(lines))


@router.message(Command("fx_add"))
async def cmd_add_term(message: Message, session: AsyncSession) -> None:
    """Додати слово у словник прямо з чату — без правок коду й перезапуску.

    /fx_add бачинские CURRENCY USD
    /fx_add пионер METHOD PAYONEER Payoneer
    /fx_add ясно NOISE
    """
    parts = (message.text or "").split()
    if len(parts) < 3:
        await message.reply(
            "<b>Добавить слово в словарь</b>\n\n"
            "<code>/fx_add слово КАТЕГОРИЯ значение [банк]</code>\n\n"
            "Категории:\n"
            "· <code>CURRENCY</code> — USD, UAH, EUR, USDT, BTC\n"
            "· <code>METHOD</code> — CASH, BANK_UAH, CARD, USDT_TRC20, PAYONEER…\n"
            "· <code>OPERATION</code> — EXCHANGE, CASHOUT, TRANSFER\n"
            "· <code>CITY</code> — название города\n"
            "· <code>NOISE</code> — мусорное слово, значение не нужно\n\n"
            "Примеры:\n"
            "<code>/fx_add бачинские CURRENCY USD</code>\n"
            "<code>/fx_add пионер METHOD PAYONEER Payoneer</code>\n"
            "<code>/fx_add ясно NOISE</code>"
        )
        return

    term, category = parts[1], parts[2].upper()
    valid = {"CURRENCY", "METHOD", "OPERATION", "CITY", "MARKER", "NOISE"}
    if category not in valid:
        await message.reply(f"Неизвестная категория. Доступны: {', '.join(sorted(valid))}")
        return

    maps_to = parts[3] if len(parts) > 3 else ""
    bank = parts[4] if len(parts) > 4 else None
    weight = -1.0 if category == "NOISE" else 1.0

    if category != "NOISE" and not maps_to:
        await message.reply("Для этой категории нужно указать значение.")
        return

    try:
        row = await lex_repo.add_term(
            session, term=term, category=category, maps_to=maps_to,
            bank_hint=bank, weight=weight,
        )
        await session.commit()
    except Exception as exc:  # noqa: BLE001
        await session.rollback()
        if "uq_lexicon" in str(exc):
            await message.reply(f"Слово «{term}» уже есть в категории {category}.")
        else:
            await message.reply(f"Не получилось: {type(exc).__name__}")
        return

    await message.reply(
        f"✅ Добавлено: <code>{row.term}</code> → {category}"
        f"{' → ' + maps_to if maps_to else ''}\n"
        f"Применится в течение минуты."
    )
    log.info("lexicon.term_added", term=row.term, category=category, by=message.from_user.id)


@router.message(Command("fx_id"))
async def cmd_id(message: Message) -> None:
    """Показує id чату — потрібен, щоб вписати OPERATOR_CHAT_ID у .env."""
    await message.reply(
        f"ID этого чата: <code>{message.chat.id}</code>\n\n"
        f"Если это операторский чат, впишите его в настройку "
        f"<code>OPERATOR_CHAT_ID</code>."
    )


@router.message(Command("fx_help"))
async def cmd_help(message: Message, db_chat: TgChat | None = None) -> None:
    """Довідка. Різна в приваті й у групі, бо там різна робота.

    Була одна на всіх, плоским списком із тринадцяти команд, і половина
    з них у приватному діалозі не працює: вони налаштовують ЧАТ. Людина
    читала перелік і не могла зрозуміти, чому третій пункт відповідає
    «только на досках».
    """
    if message.chat.type == "private":
        await notify.flash(message.bot, message.chat.id, seconds=120, text=(
            "<b>FX-CRM</b>\n"
            "<i>Работа идёт кнопками внизу экрана. Команды нужны редко.</i>\n\n"

            "<b>Кнопки панели</b>\n"
            "📋 Список заявок: доска со всеми заявками\n"
            "➕ Новая заявка: завести заявку руками\n"
            "⏳ Выбрать заявки: показать только один этап\n"
            "🔍 Поиск сделки: по номеру чата клиента или полному номеру заявки\n"
            "⏹ Статус заявки: пауза, проблема, консультация, закрытие\n"
            "✖️ Свернуть заявку: убрать карточку с экрана\n\n"

            "<b>Под карточкой</b>\n"
            "Взять в работу · Комментарий к сделке · Задача оператору "
            "(у оператора вместо неё «Отправить клиенту») · Данные\n"
            "<i>В «Редактировать данные» лежат суммы, валюты, тарифы, тип операции, срочность "
            "и удаление заявки. Исправленное вручную бот не перезаписывает.</i>\n\n"

            "<b>Знаки</b>\n"
            "🆕 новая · ⏳ в работе · ⏸ на паузе · ‼️ проблема · "
            "🗣 консультация · ✅ закрыта\n"
            "🔥 срочная, поэтому поднята наверх списка\n"
            "❓ бот принял за заявку обычное сообщение\n\n"

            "<b>Кто чем занимается</b>\n"
            "Саппорт ведёт заявку и передаёт оператору. В чат клиента бот "
            "пишет сам: реквизиты, кошелёк, «получили» и подтверждение "
            "оплаты. Каждое такое сообщение видно под карточкой с кнопкой "
            "«🗑 Удалить у клиента».\n"
            "«Проблема» зовёт казначея, а «Консультация» — разговор с клиентом, никого не зовёт.\n\n"

            "<b>Команды</b>\n"
            "/fx_new — завести заявку\n"
            "/fx_panel — вернуть панель, если кнопки пропали\n"
            "/fx_team · /fx_grant — кто в системе и выдача доступа\n"
            "/fx_as <code>operator</code> — посмотреть глазами другой роли"))
        return

    role = ROLE_RU[db_chat.role] if db_chat else "—"
    await message.reply(
        "<b>FX-CRM</b>\n"
        f"<i>Роль этого чата: {role}</i>\n\n"

        "<b>Настройка чата</b> <i>(только админы группы)</i>\n"
        "<i>Новый чат работает сразу: роль «клиент» и сбор включаются сами.</i>\n"
        "/fx_role <code>support|operator</code> — назначить доской\n"
        "/fx_off — выключить сбор <i>(если чат не клиентский)</i>\n"
        "/fx_id — узнать ID чата\n\n"

        "<b>Заявки</b>\n"
        "/fx_new — завести заявку в этом чате\n"
        "/fx_find <code>270826-01</code> · <code>CL236</code> — найти заявку\n\n"

        "<b>Если что-то не так</b>\n"
        "/fx_status — роль, сбор, открытые заявки\n"
        "/fx_check — разобрать чат сейчас, не дожидаясь паузы\n"
        "/fx_window — что бот видит в анализе\n"
        "/fx_stats — сводка за 7 дней\n\n"

        "<b>Словарь</b> <i>(бот не понял слово)</i>\n"
        "/fx_terms — незнакомые слова из чатов\n"
        "/fx_add — добавить слово в словарь\n\n"

        "<b>Сотрудники</b>\n"
        "/fx_staff — кто считается своим\n"
        "/fx_unstaff — побыть клиентом <i>(ваши сообщения начнут создавать "
        "заявки; роль и доступ остаются)</i>\n\n"

        "<b>Как это работает</b>\n"
        "В чате с клиентом бот молчит и только читает. Заявки видны "
        "сотрудникам в личном диалоге с ботом, там же кнопки и вся работа.\n"
        "Групповые доски сейчас выключены."
    )


@router.message(Command("fx_repost"))
async def cmd_repost(message: Message, session: AsyncSession, db_chat: TgChat,
                     bot: Bot) -> None:
    """Перевидати картки всіх відкритих задач.

    Потрібно рівно в одному випадку: коли змінився сам бот. Кнопки під
    повідомленням належать тому боту, який його надіслав, — новий на них
    не відповідає й відредагувати їх не може. Ззовні це виглядає як
    «дошка є, а кнопки не працюють», причому мовчки: натискання просто
    нічого не робить, помилки немає.

    Тому картки не лагодяться, а видаються заново. Старі прибираємо, якщо
    вистачає прав; якщо ні — лишаться висіти, і це краще, ніж не мати
    робочих узагалі.
    """
    if not await _may_change_chat(message, bot):
        return

    if db_chat.role not in (ChatRole.SUPPORT, ChatRole.OPERATOR):
        await message.reply("Команда работает только на досках.")
        return

    from services.bot import boards

    support = await routing.board_id(session, ChatRole.SUPPORT)
    operator = await routing.board_id(session, ChatRole.OPERATOR)

    # Перевидаємо тільки те, що справді має картку на увімкненій дошці.
    #
    # Раніше команда йшла по всіх відкритих задачах — усі 433, по два
    # звернення до Telegram на кожну. Коли ввімкнена лише дошка
    # операторів, з них картку має одиниця, а решта чотириста тридцять
    # два — це кілька хвилин очікування, упирання в обмеження Telegram і
    # рядок «Перевыпускаю карточки: 433…», який висить без пояснень.
    deals = [
        d for d in await deal_repo.all_open(session)
        if (support is not None)
        or (operator is not None and (d.operator_card_msg_id is not None
                                      or boards.shown_to_operator(d)))
    ]
    if not deals:
        await message.reply(
            "Перевыпускать нечего: на включённых досках карточек нет.")
        return

    sent = await message.reply(f"Перевыпускаю карточки: {len(deals)}…")
    done = 0
    for deal in deals:
        if support and deal.support_card_msg_id:
            await notify.delete(bot, support, deal.support_card_msg_id)
        if operator and deal.operator_card_msg_id:
            await notify.delete(bot, operator, deal.operator_card_msg_id)
        deal.support_card_msg_id = None
        deal.operator_card_msg_id = None
        await boards.sync(bot, session, deal)
        done += 1

    await session.commit()
    log.warning("boards.reposted", count=done, by=message.from_user.full_name)
    await sent.edit_text(f"✅ Перевыпущено карточек: {done}")


@router.message(Command("fx_panel"), F.chat.type.in_({"group", "supergroup"}))
async def cmd_panel(message: Message, session: AsyncSession, db_chat: TgChat,
                    bot: Bot) -> None:
    """Повернути нижню клавіатуру.

    Потрібна окремо від /fx_role: клавіатуру можна згорнути вручну або
    втратити разом із повідомленням, на якому вона висіла, і тоді єдиним
    способом її повернути було б перепризначення ролі чату — надто
    велика дія заради трьох кнопок.
    """
    # Права беремо і з чату, і з людини: у приватному діалозі роль чату
    # завжди «клієнт», і перевірка по ній робила команду непрацездатною
    # рівно там, де панель потрібна найбільше.
    from services.bot import access

    board = await access.board_of(session, message.chat.id,
                                  message.from_user.id if message.from_user else None)
    if board is None:
        await message.reply("Панель доступна сотрудникам.")
        return
    await commands.attach_keys(bot, message.chat.id)
    await notify.delete(bot, message.chat.id, message.message_id)


@router.message(Command("fx_links"))
async def cmd_links(message: Message, session: AsyncSession, db_chat: TgChat) -> None:
    """Де кнопка «В чат» не працюватиме й чому.

    У звичайній групі повідомлення не має адреси — посилання на нього не
    існує, і бот показує кнопку лише там, де вона справді відкриє чат.
    Ззовні це виглядає як «у частини карток кнопки чомусь немає», причому
    без жодного натяку на причину.

    Тому список окремою командою: одна перевірка замість обходу тридцяти
    чатів по одному.
    """
    if db_chat.role not in (ChatRole.SUPPORT, ChatRole.OPERATOR):
        await message.reply("Команда работает на досках.")
        return

    rows = await chat_repo.list_all(session)
    clients = [c for c in rows if c.role is ChatRole.CLIENT]
    broken = [c for c in clients if not cards.supports_links(c.tg_chat_id)]

    if not broken:
        await message.reply(
            f"✅ Во всех клиентских чатах ({len(clients)}) кнопка «В чат» работает."
        )
        return

    names = "\n".join(f"  • {c.title}" for c in broken[:30])
    await message.reply(
        f"⚠️ <b>Кнопка «В чат» не работает в {len(broken)} из {len(clients)} чатов</b>\n"
        f"{names}\n\n"
        "<i>Это обычные группы, а не супергруппы: у их сообщений нет адреса, "
        "ссылку построить не из чего.</i>\n\n"
        "<b>Как исправить</b>, в каждом таком чате:\n"
        "Настройки группы → История чата для новых участников → <b>Видимая</b>\n"
        "<i>Telegram преобразует группу сам, переписка сохранится. "
        "После этого кнопка появится на новых карточках.</i>"
    )


@router.message(Command("fx_chats"))
async def cmd_chats(message: Message, session: AsyncSession, db_chat: TgChat) -> None:
    """Усі чати, які бот знає, і що з ними не так.

    Питання «а де бот узагалі працює» досі мало відповідь лише в базі.
    При двох тестових чатах це нормально, при тридцяти — ні: помітити,
    що один із них вимкнений або лишився звичайною групою, можна було б
    тільки випадково.

    Позначки читаються без пояснень: збір вимкнено, посилання не працюють,
    відкриті задачі.
    """
    if db_chat.role not in (ChatRole.SUPPORT, ChatRole.OPERATOR):
        await message.reply("Команда работает на досках.")
        return

    rows = await chat_repo.list_all(session)
    if not rows:
        await message.reply("Бот пока ни в одном чате.")
        return

    open_counts = await deal_repo.open_by_chat(session)

    def line(c) -> str:
        marks = []
        if not c.is_enabled:
            marks.append("⛔️ сбор выкл")
        if c.role is ChatRole.CLIENT and not cards.supports_links(c.tg_chat_id):
            marks.append("🔗 нет ссылок")
        if (n := open_counts.get(c.id)):
            marks.append(f"📋 {n}")
        tail = "  ·  " + " · ".join(marks) if marks else ""
        return f"  {c.title[:28]}{tail}"

    out = ["<b>Чаты бота</b>"]
    for role, label in ((ChatRole.SUPPORT, "Доска саппортов"),
                        (ChatRole.OPERATOR, "Доска операторов"),
                        (ChatRole.CLIENT, "Клиентские")):
        group = [c for c in rows if c.role is role and c.chat_type != "private"]
        if not group:
            continue
        out.append("")
        out.append(f"<b>{label}</b> — {len(group)}")
        out.extend(line(c) for c in group[:40])

    private = [c for c in rows if c.chat_type == "private"]
    if private:
        out.append("")
        out.append(f"<i>Личных диалогов: {len(private)}, заявки оттуда не берём</i>")

    await message.answer("\n".join(out))


@router.message(Command("fx_team", "fx_grant", "fx_as"),
                F.chat.type.in_({"group", "supergroup"}))
async def cmd_private_only(message: Message, bot: Bot) -> None:
    """Особисті команди, набрані в групі.

    Їхні обробники живуть у роутері з фільтром «тільки приватний чат»,
    тому в групі вони не спрацьовують — і не відповідають узагалі. Мовчання
    тут читається як «бот завис», а не як «не те місце»: людина повторює
    команду, потім перевіряє токен, потім пише мені. Один рядок у відповідь
    економить цю годину.
    """
    await notify.flash(bot, message.chat.id,
                       "Эта команда работает в личке с ботом.")
    await notify.delete(bot, message.chat.id, message.message_id)


@router.message(Command("fx_sites"))
async def cmd_sites(message: Message, bot: Bot) -> None:
    """Перевірити сайти зараз і показати результат.

    Потрібна окремо від фонового циклу: той говорить лише про зміни, і
    коли всі сайти живі, він мовчить — а людині часом треба побачити, що
    сторож справді працює, а не просто тихий.
    """
    from services.bot import monitor

    await monitor.reload()
    if not monitor.urls():
        await notify.flash(bot, message.chat.id,
                           "Список сайтов пуст. Добавьте сайт: "
                           "/fx_site_add https://site.com")
        return

    await message.answer(monitor.status_text(await monitor.check_now()),
                         reply_markup=monitor.hide_keyboard())


@router.message(Command("fx_site_add", "fx_site_del"))
async def cmd_site_edit(message: Message, session: AsyncSession, bot: Bot) -> None:
    """Додати або прибрати сайт сторожа прямо з групи моніторингу (26.11).

    Працює лише в групі, куди приходять сповіщення про сайти, і лише для
    адміністратора: інакше будь-хто з будь-якого чату міг би змінювати
    список.
    """
    from fxcore.config import settings
    from fxcore.enums import StaffRole
    from services.bot import monitor

    if not settings.sites_chat_id or message.chat.id != settings.sites_chat_id:
        await notify.flash(bot, message.chat.id,
                           "Эта команда работает в группе мониторинга сайтов.")
        return
    staff = (await staff_repo.get(session, message.from_user.id)
             if message.from_user else None)
    if staff is None or staff.role not in (StaffRole.ADMIN, StaffRole.BOSS):
        await notify.flash(bot, message.chat.id,
                           "Менять список сайтов может только администратор.")
        return

    adding = (message.text or "").split()[0].lower().startswith("/fx_site_add")
    parts = (message.text or "").split()[1:]
    if not parts:
        await notify.flash(bot, message.chat.id,
                           "Напишите адрес после команды, например:\n"
                           "/fx_site_add https://site.com")
        return

    chat = await chat_repo.upsert(session, message.chat.id,
                                  message.chat.title or "sites",
                                  message.chat.type)
    data = dict(chat.settings or {})
    extra = [monitor.norm(u) for u in data.get(monitor.EXTRA) or []]
    removed = [monitor.norm(u) for u in data.get(monitor.REMOVED) or []]

    done, bad = [], []
    for raw in parts:
        url = monitor.norm(raw)
        host = url.split("//", 1)[-1]
        if "." not in host or " " in host:
            bad.append(raw)
            continue
        if adding:
            if url in removed:
                removed.remove(url)
            if url not in extra and url not in monitor.base_urls():
                extra.append(url)
        else:
            if url in extra:
                extra.remove(url)
            if url in monitor.base_urls() and url not in removed:
                removed.append(url)
        done.append(url)

    data[monitor.EXTRA] = extra
    data[monitor.REMOVED] = removed
    chat.settings = data
    await session.commit()
    await monitor.reload(session)

    lines = []
    if done:
        lines.append(("✅ Добавлено в мониторинг:" if adding
                      else "🗑 Убрано из мониторинга:"))
        lines += [f"• {u}" for u in done]
    if bad:
        lines.append("Не похоже на адрес: " + ", ".join(bad))
    lines.append(f"\nВсего сайтов: {len(monitor.urls())}. "
                 f"Проверка подхватит изменения в течение пары минут.")
    await message.answer("\n".join(lines), reply_markup=monitor.hide_keyboard())
    log.info("monitor.sites_changed", adding=adding, sites=done,
             by=message.from_user.id if message.from_user else None)


@router.callback_query(F.data == "sm:x")
async def on_hide_sites(query: CallbackQuery, bot: Bot) -> None:
    """Прибрати повідомлення сторожа сайтів.

    Видаляємо, а не ховаємо клавіатуру: у групі лишений «скелет» старої
    тривоги через годину читається як нова, і хтось піде перевіряти
    сайт, який давно піднявся.
    """
    await notify.delete(bot, query.message.chat.id, query.message.message_id)
    await query.answer()


@router.message(Command("fx_sheet_check"))
async def cmd_sheet_check(message: Message, session: AsyncSession,
                          bot: Bot) -> None:
    """Показати, що бот бачить у таблиці.

    Команда нічого не міняє — тільки дивиться. Потрібна вона тому, що
    налаштування таблиці ламається в чотирьох різних місцях, а помилка
    Google на всі чотири одна. Замість того щоб гадати, дивимось очима
    бота: який у нього ідентифікатор, які аркуші він бачить, де на них
    блоки компаній і скільки там рядків.
    """
    from fxcore import invoices
    from fxcore.enums import StaffRole

    # Звіт показує пошту службового акаунта й ідентифікатор таблиці.
    # Сапорту це ні про що не говорить, а стороннім у чаті — навпаки.
    if await staff_repo.role_of(session, message.from_user.id) \
            is not StaffRole.ADMIN:
        await notify.flash(bot, message.chat.id,
                           "Эта команда для администратора.")
        return

    try:
        codes = [c.code for c in await invoices.companies()]
    except invoices.CatalogError as exc:
        await notify.flash(bot, message.chat.id, seconds=30, text=str(exc))
        return

    note = await message.answer("Смотрю таблицу…")
    text = await invoices.sheet.diagnose(codes)
    await notify.delete(bot, message.chat.id, note.message_id)
    await message.answer(text)


@router.message(Command("fx_sheet"))
async def cmd_sheet(message: Message, session: AsyncSession, bot: Bot) -> None:
    """Перелити журнал рахунків у Google Таблицю.

    Потрібно двічі, і обидва рази — не через поломку. Перший: таблицю
    щойно під'єднали, а рахунки вже виставлялись, і в ній має з'явитись
    усе, що було. Другий: Google лежав, бот про це чесно сказав, і тепер
    треба догнати пропущене.

    Команда безпечна для повторів: бот шукає рядок за номером рахунка й
    оновлює його, а не дописує новий.
    """
    from fxcore import invoices
    from fxcore.models.invoice import Invoice
    from sqlalchemy import select

    if not invoices.sheet.enabled():
        await notify.flash(
            bot, message.chat.id, seconds=40,
            text="Google таблица не настроена. Нужны две вещи: файл ключа "
                 "служебного аккаунта в secrets/ и INVOICE_SHEET_ID в .env. "
                 "Пока их нет, счета работают как раньше, просто журнал "
                 "никуда не дублируется.")
        return

    rows = list((await session.execute(
        select(Invoice).order_by(Invoice.id))).scalars())
    if not rows:
        await notify.flash(bot, message.chat.id,
                           "В журнале ещё нет ни одного счёта.")
        return

    # Коди чатів беремо одним запитом, а не по рядку: рахунків можуть
    # бути сотні, і окремий запит на кожен перетворив би переливання на
    # хвилини очікування.
    deals = {d.id: d.chat_id for d in await deal_repo.by_ids(
        session, [r.deal_id for r in rows if r.deal_id])}
    titles = {c.id: c.title for c in (await session.execute(
        select(TgChat).where(TgChat.id.in_(set(deals.values()) or {0}))
    )).scalars()}

    note = await message.answer(f"Переливаю {len(rows)} счетов в таблицу…")

    payload = []
    for r in rows:
        chat_id = deals.get(r.deal_id)
        title = titles.get(chat_id, "") if chat_id else ""
        payload.append(invoices.sheet.Row(
            company_code=r.company_code,
            chat_code=desk._client(title) if title else "",
            number=r.number, issued_on=r.issued_on,
            client_name=r.client_name, total=r.total, currency=r.currency,
            author=r.created_by,
            note=("переделан" if r.redone_at else "")))

    done, failed = await invoices.sheet.put_many(payload)
    await notify.delete(bot, message.chat.id, note.message_id)
    await notify.flash(
        bot, message.chat.id, seconds=40,
        text=(f"Записано в таблицу: {done} из {len(payload)}.\n{failed}"
              if failed else
              f"Готово: {done} счетов в таблице. Повторный запуск ничего не "
              f"испортит — бот ищет строку по номеру и обновляет её."))


def _archive_confirm() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📦 Да, свернуть день",
                              callback_data="arch:go")],
        [InlineKeyboardButton(text="Отмена", callback_data="arch:x")],
    ])


@router.message(Command("fx_archive"))
async def cmd_archive(message: Message, bot: Bot) -> None:
    """Згорнути день: усе з робочих аркушів — в архів.

    Питаємо перед тим, як робити. Дія не втрачає даних — рядки
    переїжджають в архів, а рахунки лишаються в базі, — але вона міняє
    те, на що дивиться бухгалтерія, і натиснути її випадково посеред дня
    означає стерти зі столу те, з чим зараз працюють.
    """
    from fxcore import invoices

    if not invoices.sheet.enabled():
        await notify.flash(
            bot, message.chat.id, seconds=40,
            text="Google таблица не настроена, сворачивать нечего. Нужны "
                 "файл ключа в secrets/ и INVOICE_SHEET_ID в .env.")
        return

    await message.answer(
        "📦 <b>Свернуть день</b>\n"
        "<i>Все записи из «Учёта инвойсов» переедут в «Архив» — каждая "
        "в блок своей компании, под то, что там уже есть.\n\n"
        "В учёте останется только оранжевая шапка: названия компаний, "
        "список контрагентов и строка заголовков. Их бот не трогает.\n\n"
        "Счета никуда не денутся: в базе бота они лежат всегда, таблица "
        "это только зеркало.</i>",
        reply_markup=_archive_confirm())


@router.callback_query(F.data == "arch:x")
async def on_archive_cancel(query: CallbackQuery, bot: Bot) -> None:
    await notify.delete(bot, query.message.chat.id, query.message.message_id)
    await query.answer("Ничего не трогал")


@router.callback_query(F.data == "arch:go")
async def on_archive(query: CallbackQuery, bot: Bot) -> None:
    from fxcore import invoices

    await query.answer("Сворачиваю…")
    await notify.delete(bot, query.message.chat.id, query.message.message_id)

    try:
        codes = [c.code for c in await invoices.companies()]
    except invoices.CatalogError as exc:
        await notify.flash(bot, query.message.chat.id, seconds=30,
                           text=str(exc))
        return

    moved, failed = await invoices.sheet.archive(codes)
    await notify.flash(
        bot, query.message.chat.id, seconds=40,
        text=failed or (f"Готово: {moved} записей переехало в «Архив», "
                        f"учёт чистый.\nСчета остались в базе — их видно "
                        f"поиском и кнопкой «Переделать»."))
    log.warning("sheet.archive_done", moved=moved,
                by=query.from_user.full_name)
