"""Підтвердження операції: від оператора до клієнта.

Єдине місце, де бот пише в чат клієнта. Усе інше він робить на дошках.

Тому весь модуль побудований навколо однієї думки: **помилка тут не
відкочується**. Надіслане повідомлення з чужим хешем видалити можна, але
клієнт його вже прочитав. Звідси три запобіжники:

  1. Дія починається з відповіді на конкретну картку — оператор не може
     «випадково» надіслати щось у чат, який не має до неї стосунку.
  2. Перед відправкою показується передперегляд із **назвою чату**.
     Назва — головне в ньому, тому вона стоїть першою й виділена.
  3. Надсилає бот тільки після окремого натискання, і читає при цьому
     задачу з бази заново, а не довіряє даним кнопки.

Файли пересилаються за file_id — посиланням на файл у сховищі Telegram.
Сама система файлів не зберігає, як і домовлялись про чеки.
"""

from datetime import datetime, timezone
from pathlib import Path

from aiogram import Bot, F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from fxcore.enums import STATUS_LABEL, ChatRole, DealStatus, StaffRole
from fxcore.logging import get_logger
from fxcore.numbering import DEAL_NO
from fxcore.models.chat import TgChat
from fxcore.models.deal import Deal
from fxcore.repositories import deal as deal_repo
from fxcore.repositories import staff as staff_repo
from services.bot import boards, desk, notify, routing

log = get_logger("bot.proof")

router = Router(name="proof")
router.message.filter(F.chat.type.in_({"group", "supergroup"}))

NO_ID = DEAL_NO

# Передперегляд теж містить номер задачі, тому позначаємо його окремо:
# інакше відповідь на передперегляд читалась би як нове підтвердження.
PREVIEW_MARK = "📤"

# На яких статусах підтвердження від оператора доречне.
#
# До згортання етапів це був список із чотирьох; тепер відкрита задача
# одна, і єдина умова — щоб вона не була закрита. Захист від повторної
# відправки дає не статус, а sent_to_client_at.
PROOF_STAGES = tuple(DealStatus.open_statuses())

# Чекаємо підтвердження від цієї людини по цій заявці.
PROOF_STATE = "opproof"


def preview_text(deal: Deal, chat_title: str, body: str | None,
                 has_file: bool) -> str:
    """Передперегляд. Назва чату — найважливіше, тому вона перша й помітна."""
    lines = [
        f"{PREVIEW_MARK} <b>Отправить клиенту в чат «{chat_title}»?</b>",
        f"<i>{deal.public_no}</i>",
        "─────────────",
    ]
    if body:
        lines.append(body[:900])
    if has_file:
        lines.append("📎 <i>+ файл</i>")
    lines.append("─────────────")
    lines.append("<i>Проверьте название чата в первой строке, именно туда "
                 "уйдёт это сообщение. Отменить после отправки нельзя, "
                 "клиент его уже прочитает.</i>")
    return "\n".join(lines)


def preview_markup(deal: Deal) -> InlineKeyboardMarkup:
    # Дві кнопки в різних рядках, а не поруч. Це єдине місце, де бот
    # пише в чат клієнта, і відправлене вже не відкотиш — промах пальцем
    # по сусідній кнопці тут коштує повідомлення, яке клієнт прочитає.
    #
    # Підписи називають наслідок, а не дію: «Отмена» саме по собі не
    # каже, що буде скасовано — введення чи відправка.
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Отправить сообщение клиенту",
                              callback_data=f"snd:{deal.id}")],
        [InlineKeyboardButton(text="Отмена, ничего не отправлять",
                              callback_data=f"nosnd:{deal.id}")],
    ])


def _skip(reason: str, *, loud: bool = True, **ctx):
    """Відмовитись від події, лишивши слід.

    Мовчазний `raise SkipHandler` тут коштував двох кіл налагодження:
    ззовні «бот не реагує» виглядає однаково незалежно від того, яка саме
    умова не зійшлась. Тепер кожна відмова називає себе.

    loud=False — для відмов, які трапляються постійно й нормально: будь-яка
    відповідь у будь-якому клієнтському чаті проходить через цей обробник.
    Писати про них у INFO означало б утопити лог у шумі.
    """
    (log.info if loud else log.debug)("proof.skip", reason=reason, **ctx)
    raise SkipHandler


# Куди лягають докази оплати. Під роком і місяцем — так само, як рахунки:
# тека з тисячею файлів однаково нечитабельна і людині, і бекапу.
PROOF_DIR = "proofs"


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


async def _keep_file(bot: Bot, deal: Deal) -> str:
    """Зберегти квитанцію на сервер. Повертає шлях або порожньо.

    Навіщо копія, якщо повідомлення лишається в групі. Повідомлення
    лишається в Telegram, а Telegram не наш: чат можуть почистити,
    бота — видалити з групи, а питання «чим ми закрили цю заявку»
    приходить через місяці, і приходить від бухгалтерії.

    Копія живе тиждень після закриття заявки, не довше — зберігати чужі
    квитанції вічно ми не домовлялись, та й не маємо навіщо.

    Помилка тут нічого не зупиняє: підтвердження клієнту вже пішло, і
    падати через копію було б гірше за її відсутність.
    """
    if not deal.proof_file_id:
        return ""

    from fxcore.config import settings

    try:
        info = await bot.get_file(deal.proof_file_id)
        suffix = Path(info.file_path or "").suffix or ".bin"
        day = deal.created_at or now_utc()
        folder = (Path(settings.storage_dir) / PROOF_DIR
                  / f"{day:%Y}" / f"{day:%m}")
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"{deal.public_no}{suffix}"
        await bot.download_file(info.file_path, destination=str(target))
        log.info("proof.file_kept", deal=deal.public_no, path=str(target))
        return str(target)
    except Exception as exc:  # noqa: BLE001
        log.error("proof.file_keep_failed", deal=deal.public_no,
                  error=f"{type(exc).__name__}: {exc}")
        return ""


@router.message(F.reply_to_message)
async def on_operator_reply(message: Message, session: AsyncSession,
                            db_chat: TgChat, bot: Bot) -> None:
    """Оператор відповів на картку — це підтвердження операції."""
    if db_chat.role is not ChatRole.OPERATOR:
        _skip("not_operator_chat", loud=False,
              chat=db_chat.tg_chat_id, role=str(db_chat.role))

    parent = message.reply_to_message
    if not parent.from_user or not parent.from_user.is_bot:
        _skip("parent_not_from_bot", chat=db_chat.tg_chat_id)

    parent_text = parent.text or parent.caption or ""
    # відповідь на сам передперегляд — не нове підтвердження
    if PREVIEW_MARK in parent_text:
        _skip("parent_is_preview", chat=db_chat.tg_chat_id)

    m = NO_ID.search(parent_text)
    if not m:
        _skip("no_deal_number", chat=db_chat.tg_chat_id,
              parent=parent_text[:60])

    log.info("proof.reply_matched", deal=m.group(1), chat=db_chat.tg_chat_id,
             by=message.from_user.full_name if message.from_user else None)

    deal = (await session.execute(
        select(Deal).where(Deal.public_no == m.group(1))
    )).scalar_one_or_none()
    if deal is None:
        await message.reply("Заявка не найдена.")
        return

    # Відповідь на картку — підтвердження лише на кроці «Подтверждение
    # оплаты». Раніше будь-який файл відповіддю на картку (скажімо, інвойс
    # клієнта в Продажі БН) пропонувався клієнту як підтвердження оплати.
    from fxcore import flow
    if flow.steps(deal) and not flow.done(deal):
        now = flow.current(deal)
        if now is None or now.asks != "proof":
            _skip("not_proof_step", deal=deal.public_no,
                  step=now.code if now else None)

    if deal.sent_to_client_at is not None:
        await message.reply(
            f"По заявке {deal.public_no} клиенту уже отправляли "
            f"подтверждение.\n"
            "<i>Если нужно отправить ещё раз, напишите в чат клиента сами. "
            "Повторную отправку бот не делает, чтобы не задваивать "
            "выдачу.</i>"
        )
        return

    if deal.status not in PROOF_STAGES:
        await message.reply(
            f"У заявки {deal.public_no} сейчас этап "
            f"«{STATUS_LABEL[deal.status]}», и подтверждение с этого этапа "
            f"не отправляется."
        )
        return

    if not await _offer(message, session, deal):
        return

    # Відповіли саме на питання «подтверждение для клиента». Тоді воно
    # відпрацювало так само, як коли пишуть без відповіді, і має зникнути
    # разом зі станом — інакше висить над квитанцією з кнопкою «Отмена,
    # ещё не оплачено», хоча оплату вже підтверджено.
    state = await staff_repo.get_state(session, message.from_user.id)
    if state is not None and state.kind == PROOF_STATE \
            and state.deal_id == deal.id:
        if state.prompt_msg_id:
            await notify.delete(bot, message.chat.id, state.prompt_msg_id)
        await staff_repo.clear_state(session, message.from_user.id)
        await session.commit()
    elif "подтверждение для клиента" in parent_text:
        await notify.delete(bot, message.chat.id, parent.message_id)


async def _offer(message: Message, session: AsyncSession, deal: Deal,
                 *, strict: bool = True) -> bool:
    """Записати підтвердження в заявку й показати передперегляд.

    Одна функція на два входи: відповідь на картку й звичайне
    повідомлення після «Оплачено». Два входи в одну дію — це два місця,
    де вона згодом розійдеться.

    `strict` каже, як поводитись із порожнім повідомленням. У відповіді
    на картку порожнє означає «це не підтвердження» — мовчки пропускаємо.
    Після «Оплачено» бот уже спитав, тому мовчати не можна.
    """
    body = (message.text or message.caption or "").strip() or None
    file_id = kind = None
    if message.photo:
        file_id, kind = message.photo[-1].file_id, "photo"
    elif message.document:
        file_id, kind = message.document.file_id, "document"

    if not body and not file_id:
        if strict:
            _skip("empty_reply", deal=deal.public_no)
        await message.reply("Пустое сообщение отправлять нечего. Пришлите "
                            "код выдачи, хеш перевода или фото квитанции.")
        return False

    deal.operator_proof = body
    deal.proof_file_id = file_id
    deal.proof_kind = kind
    await session.commit()

    client = (await session.execute(
        select(TgChat).where(TgChat.id == deal.chat_id)
    )).scalar_one_or_none()
    if client is None:
        await message.reply("Клиентский чат для этой заявки не найден, "
                            "отправлять некуда.")
        return False

    await message.reply(
        preview_text(deal, client.title, body, bool(file_id)),
        reply_markup=preview_markup(deal),
    )
    log.info("proof.preview", deal=deal.public_no, has_file=bool(file_id),
             to_chat=client.tg_chat_id, by=message.from_user.full_name)
    return True


@router.callback_query(F.data.startswith("snd:"))
async def on_send(query: CallbackQuery, session: AsyncSession, bot: Bot) -> None:
    """Підтверджено — надсилаємо клієнту."""
    deal = await deal_repo.get_by_id(session, int(query.data.split(":")[1]))
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return

    # Звідки дозволено надсилати клієнту. Перевіряємо джерело, а не вміст
    # callback_data: кнопку можна переслати куди завгодно.
    #
    # Два місця, бо дошки зараз дві: спільна група операторів і особистий
    # діалог. У приваті чат нічого не означає — там питаємо роль людини.
    if query.message.chat.type == "private":
        role = await staff_repo.role_of(session, query.from_user.id)
        allowed = role in (StaffRole.OPERATOR, StaffRole.ADMIN)
    else:
        allowed = query.message.chat.id == await routing.board_id(
            session, ChatRole.OPERATOR)

    if not allowed:
        await query.answer("Отправлять клиенту может оператор", show_alert=True)
        return

    if deal.sent_to_client_at is not None:
        await query.answer("Уже отправлено клиенту", show_alert=True)
        return

    client = (await session.execute(
        select(TgChat).where(TgChat.id == deal.chat_id)
    )).scalar_one_or_none()
    if client is None:
        await query.answer("Клиентский чат не найден", show_alert=True)
        return

    # ── Відправка ───────────────────────────────────────────────────────────
    if deal.proof_file_id:
        msg_id = await notify.send_media(
            bot, client.tg_chat_id, deal.proof_kind or "document",
            deal.proof_file_id, deal.operator_proof, deal.public_no,
        )
    else:
        msg_id = await notify.send(
            bot, client.tg_chat_id, deal.operator_proof or "", None, deal.public_no
        )

    if msg_id is None:
        await query.answer("Не удалось отправить сообщение. Попробуйте ещё "
                           "раз, а если повторится, скажите администратору.",
                           show_alert=True)
        log.error("proof.send_failed", deal=deal.public_no, to=client.tg_chat_id)
        return

    now = datetime.now(timezone.utc)
    deal.sent_to_client_at = now
    deal.sent_to_client_msg_id = msg_id

    # Копія квитанції на сервер — після відправки, а не до неї: зберігати
    # те, що так і не пішло клієнту, не треба.
    if (kept := await _keep_file(bot, deal)):
        deal.requisites = {**(deal.requisites or {}), "_proof_path": kept}

    # Підтвердження пішло клієнту — заявка стає «Оплачено».
    #
    # Не «виконана»: гроші видані, але заявку перед клієнтом веде сапорт,
    # і закрити її має він, звіривши з чатом. Автоматичне закриття
    # прибрало б єдину пару очей між помилкою оператора й клієнтом.
    #
    # force: таблиця переходів описує кнопки, а тут дія вже відбулась —
    # етап має відповідати реальності, а не навпаки.
    if deal.status not in DealStatus.terminal():
        updated, refusal = await deal_repo.set_stage(
            session, deal.id, DealStatus.PAID,
            actor_name=query.from_user.full_name, board="OPERATOR", force=True,
        )
        if updated is None:
            log.error("proof.stage_failed", deal=deal.public_no, reason=refusal)

    # Крок операції теж завершений: підтвердження клієнту — останній із
    # них. Без цього рядка картка показувала б «осталось подтверждение»
    # уже після того, як воно пішло.
    from fxcore import flow
    #
    # І всі кроки після нього теж (у Продажі БН це «клиент подтвердил
    # зачисление»): команда попросила закривати заявку, щойно є
    # підтвердження, — сапорти часто взагалі не заходять у бот.
    if (step := flow.current(deal)) is not None and step.asks == "proof":
        flow.finish(deal)

    # І повертаємо сапорту: оператор своє зробив, далі закриття.
    #
    # Доручення не стираємо — за ним сапорт і звіряє, чи зробили саме те,
    # що просили.
    if deal.at_operator:
        await deal_repo.hand_back(session, deal,
                                  actor_name=query.from_user.full_name)

    await session.commit()
    await session.refresh(deal)
    await boards.sync(bot, session, deal)

    # Картка того, хто щойно натиснув, теж має оновитись. boards.sync
    # перемальовує дошки й таблиці, але відкрита картка живе окремо — і
    # без цього рядка оператор дивився б на неї зі старим станом одразу
    # після власної дії.
    who = await staff_repo.get(session, query.from_user.id)
    if who is not None and who.card_deal_id == deal.id:
        await desk.open_card(bot, session, who, deal)
    await session.commit()

    # Прибираємо тільки передперегляд: він відпрацював.
    #
    # Саме повідомлення оператора лишається в групі назавжди — воно і є
    # доказом оплати, заради якого ця група й заведена. Раніше бот його
    # видаляв разом із передпереглядом, і від видачі грошей у чаті не
    # лишалось нічого, крім рядка на картці.
    await notify.delete(bot, query.message.chat.id, query.message.message_id)

    # Сапорту — що клієнт отримав підтвердження: далі його хід (звірити й
    # закрити), а картка в нього оновилась тихо.
    from services.bot.handlers import opflow
    await opflow.tell_support(bot, session, deal,
                              "📨 Клиенту отправлено подтверждение",
                              skip=query.from_user.id)

    # Підтвердження — останній крок. Якщо боргу немає, заявка
    # закривається сама. Доти автозакриття жило лише в _move, а цей шлях
    # іде повз нього — і заявка лишалась «Оплачено» назавжди.
    from fxcore.enums import StaffRole
    await opflow.auto_close(bot, session, deal, by=query.from_user.id,
                            mover=StaffRole.OPERATOR)

    await query.answer(f"Отправлено в «{client.title}»")
    log.warning(
        "proof.sent_to_client",
        deal=deal.public_no, to=client.tg_chat_id, msg=msg_id,
        kind=deal.proof_kind or "text", by=query.from_user.full_name,
    )


@router.callback_query(F.data.startswith("nosnd:"))
async def on_cancel(query: CallbackQuery, session: AsyncSession, bot: Bot) -> None:
    """Скасування. Прибираємо лише передперегляд.

    Повідомлення оператора лишаємо навмисно: скасовують здебільшого тому,
    що в тексті помилка, — і його зручніше поправити, ніж набирати заново.
    """
    deal = await deal_repo.get_by_id(session, int(query.data.split(":")[1]))
    if deal is not None:
        deal.operator_proof = None
        deal.proof_file_id = None
        deal.proof_kind = None
        await session.commit()
    await notify.delete(bot, query.message.chat.id, query.message.message_id)
    await query.answer("Отменено")


# ─────────────────────────── «Оплачено» ───────────────────────────


PAID_PROMPT = (
    "💳 <b>{no}</b> · подтверждение для клиента\n"
    "<i>Напишите в этот чат код выдачи, хеш перевода или пришлите фото "
    "квитанции. Отвечать на это сообщение не нужно: бот и так знает, по "
    "какой заявке ждёт.\n\n"
    "Дальше он покажет, что именно уйдёт в чат клиента, и спросит "
    "подтверждение. Ваше сообщение останется здесь: это доказательство "
    "оплаты, и бот его не удаляет.</i>"
)


async def _may_send(session: AsyncSession, query: CallbackQuery) -> bool:
    """Чи має ця людина право звітувати по заявці звідси.

    Перевіряємо джерело, а не вміст кнопки: кнопку можна переслати куди
    завгодно, і тоді «Оплачено» натиснув би хто завгодно.
    """
    if query.message.chat.type == "private":
        role = await staff_repo.role_of(session, query.from_user.id)
        return role in (StaffRole.OPERATOR, StaffRole.ADMIN)
    return query.message.chat.id == await routing.board_id(
        session, ChatRole.OPERATOR)


async def ask_proof(message: Message, deal: Deal):
    """Поставити питання про підтвердження. Повертає надіслане повідомлення.

    Винесено окремо, бо питає його не лише кнопка «Оплачено»: у
    операціях із кроками останній крок — те саме підтвердження, і два
    тексти однієї дії розійшлися б у перший же тиждень.
    """
    return await message.reply(
        PAID_PROMPT.format(no=deal.public_no),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="Отмена, ещё не оплачено",
                                 callback_data=f"nopaid:{deal.id}")]]))


@router.callback_query(F.data.startswith("paid:"))
async def on_paid(query: CallbackQuery, session: AsyncSession,
                  bot: Bot) -> None:
    """Оператор видав гроші. Просимо підтвердження для клієнта.

    Статус тут НЕ міняється, і це навмисно. «Оплачено» означає, що
    клієнт отримав підтвердження, а не що оператор натиснув кнопку. Між
    цими двома подіями — хвилина, за яку можна передумати, помилитись
    чатом або не знайти квитанцію; заявка весь цей час має лишатись
    такою, якою була.

    Тому кнопка не робить нічого незворотного: вона лише ставить
    питання. Передумав — прибрав питання, і сліду не лишилось.
    """
    deal = await deal_repo.get_by_id(session, int(query.data.split(":")[1]))
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return

    if not await _may_send(session, query):
        await query.answer("Отправлять клиенту может оператор",
                           show_alert=True)
        return

    if deal.sent_to_client_at is not None:
        await query.answer("Клиенту уже отправляли подтверждение",
                           show_alert=True)
        return

    sent = await ask_proof(query.message, deal)

    # Запам'ятовуємо, від кого й по якій заявці чекаємо підтвердження.
    #
    # Саме тому відповідати на конкретне повідомлення більше не треба:
    # бот знає заявку з натискання кнопки, а не з того, на що саме
    # людина натиснула «відповісти». У групі з трьох операторів і
    # десятка карток вимога «відповідай саме на цю» означала, що
    # підтвердження губилось — людина писала в чат, і нічого не
    # відбувалось.
    await staff_repo.set_state(session, query.from_user.id, PROOF_STATE,
                               deal_id=deal.id,
                               prompt_msg_id=sent.message_id if sent else None)
    await session.commit()
    await query.answer("Жду подтверждение")


@router.callback_query(F.data.startswith("nopaid:"))
async def on_paid_cancel(query: CallbackQuery, session: AsyncSession,
                         bot: Bot) -> None:
    """Передумав. Прибираємо питання — більше нічого не було."""
    await staff_repo.clear_state(session, query.from_user.id)
    await session.commit()
    await notify.delete(bot, query.message.chat.id, query.message.message_id)
    await query.answer("Отменено")


@router.message()
async def on_waiting_proof(message: Message, session: AsyncSession,
                           db_chat: TgChat, bot: Bot) -> None:
    """Звичайне повідомлення в групі операторів після «Оплачено».

    Стоїть після обробника відповідей і бере лише те, на що бот сам
    чекає: є натиснуте «Оплачено», є заявка, є та сама людина. Усе інше
    в групі — звичайна балачка, і чіпати її не можна.

    Команди пропускаємо окремою умовою: /fx_repost, набраний між
    натисканням і підтвердженням, — це команда, а не хеш переказу.
    """
    if db_chat.role is not ChatRole.OPERATOR or message.from_user is None:
        raise SkipHandler

    # Команда — не хеш переказу. /fx_repost, набраний між натисканням і
    # підтвердженням, має лишитись командою.
    if (message.text or "").startswith("/"):
        raise SkipHandler

    state = await staff_repo.get_state(session, message.from_user.id)
    if state is None or state.kind != PROOF_STATE or not state.deal_id:
        raise SkipHandler

    deal = await deal_repo.get_by_id(session, state.deal_id)
    if deal is None:
        await staff_repo.clear_state(session, message.from_user.id)
        await session.commit()
        await message.reply("Заявка не найдена: её закрыли или удалили, "
                            "пока вы писали.")
        return

    if deal.sent_to_client_at is not None:
        await staff_repo.clear_state(session, message.from_user.id)
        await session.commit()
        await message.reply(f"По заявке {deal.public_no} клиенту уже "
                            f"отправляли подтверждение.")
        return

    if not await _offer(message, session, deal, strict=False):
        return

    # Питання відпрацювало — прибираємо його разом зі станом. Воно
    # висіло б над квитанцією й питало те, на що вже відповіли.
    if state.prompt_msg_id:
        await notify.delete(bot, message.chat.id, state.prompt_msg_id)
    await staff_repo.clear_state(session, message.from_user.id)
    await session.commit()
