"""Приймання повідомлень із груп.

Чеки система більше не приймає: замовник сказав, що з ними працюють живі
співробітники (docs/09_TASK_PIPELINE.md, розділ 9). Медіа проходить повз —
не зберігається, не аналізується, у сховище не лягає.
"""

from aiogram import F, Router
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from fxcore.logging import get_logger
from fxcore.enums import ChatRole
from fxcore.models.chat import TgChat
from fxcore.repositories import chat as chat_repo
from fxcore.repositories import message as msg_repo
from fxcore.repositories import staff as staff_repo
from services.bot import routing
from services.bot.window import Debouncer

log = get_logger("bot.groups")

router = Router(name="groups")
router.message.filter(F.chat.type.in_({"group", "supergroup"}))


async def _thread_key(session: AsyncSession, message: Message, db_chat: TgChat) -> str:
    """Гілка розмови. Реплай успадковує гілку батьківського повідомлення."""
    parent_id = message.reply_to_message.message_id if message.reply_to_message else None
    return await msg_repo.resolve_thread_key(session, db_chat.id, parent_id)


def _sender_name(message: Message) -> str | None:
    if message.from_user is None:
        return None
    return message.from_user.full_name


async def _save_message(
    session: AsyncSession,
    message: Message,
    db_chat: TgChat,
    *,
    text: str | None,
    has_media: bool,
    media_type: str | None,
):
    # Режим перевірки фіксуємо в момент повідомлення, а не в момент
    # аналізу (через 20 с): інакше «/fx_unstaff» одразу після тестової
    # фрази робив її повідомленням співробітника (13.11, CL999).
    uid = message.from_user.id if message.from_user else None
    as_client = False
    if uid is not None:
        row = await staff_repo.get(session, uid)
        as_client = bool(row is not None and row.acts_as_client)
    return await msg_repo.insert_ignore_duplicate(
        session,
        chat_id=db_chat.id,
        tg_message_id=message.message_id,
        tg_user_id=message.from_user.id if message.from_user else None,
        sender_name=_sender_name(message),
        sender_username=message.from_user.username if message.from_user else None,
        text=text,
        reply_to_tg_id=(
            message.reply_to_message.message_id if message.reply_to_message else None
        ),
        thread_key=await _thread_key(session, message, db_chat),
        media_group_id=message.media_group_id,
        has_media=has_media,
        media_type=media_type,
        sent_at=message.date,
        raw={"as_client": True} if as_client else None,
    )


@router.message(F.migrate_to_chat_id)
async def on_migrate(message: Message, session: AsyncSession, db_chat: TgChat) -> None:
    """Групу підвищили до супергрупи — переносимо чат на новий id.

    Приходить у СТАРОМУ чаті, тому db_chat тут ще старий. Після переносу
    роль, дозвіл на збір і всі задачі лишаються прив'язаними до того
    самого рядка — просто з новим ідентифікатором.
    """
    new_id = message.migrate_to_chat_id
    ok = await chat_repo.migrate_id(session, db_chat.tg_chat_id, new_id)
    await session.commit()
    routing.invalidate()
    log.warning(
        "chat.migrated_to_supergroup",
        old=db_chat.tg_chat_id, new=new_id, moved=ok,
        note="тепер кнопка «В чат» працюватиме",
    )


async def _paypal(message: Message, session: AsyncSession, db_chat: TgChat,
                  saved) -> bool:
    """Віддати повідомлення пачкам PayPal. True — воно їхнє.

    Пачка працює у ВЛАСНІЙ сесії бази, а не в сесії обробника. Перший
    запуск на сервері показав чому: пачка впала на обмеженні бази, сесію
    відкотили — і відкат прострочив усе, що в ній лежало, разом із чатом
    і щойно збереженим повідомленням. Далі обробник просто звертався до
    db_chat і падав уже сам (MissingGreenlet), ховаючи справжню помилку.

    Окрема сесія означає, що збій пачки лишається збоєм пачки: обробник
    повідомлення про нього навіть не дізнається, а звичайне розпізнавання
    йде своїм ходом.
    """
    import types

    from fxcore import paypal
    from fxcore.db import SessionFactory
    from services.bot import errors, paypal_live

    # Прості значення — читаємо до будь-якої роботи з базою.
    chat = types.SimpleNamespace(id=db_chat.id, tg_chat_id=db_chat.tg_chat_id,
                                 title=db_chat.title)
    row = types.SimpleNamespace(id=saved.id, tg_message_id=saved.tg_message_id,
                                reply_to_tg_id=saved.reply_to_tg_id,
                                text=saved.text or "")
    uid = message.from_user.id if message.from_user else None

    mine = False
    try:
        async with SessionFactory() as own:
            staff = uid is not None and uid in await staff_repo.ids(own)
            mine = await paypal_live.on_message(message.bot, own, chat, row,
                                                staff=staff)
    except Exception as exc:  # noqa: BLE001
        await errors.report(message.bot, exc, "PayPal: сбой обработки сообщения")
        # Пачка не вийшла, але блок платника все одно не заявка: звичайне
        # розпізнавання взяло б індекс із адреси («IL 62704») за суму.
        mine = bool(paypal.parse_payers(row.text))

    if mine:
        try:
            async with SessionFactory() as own:
                await msg_repo.set_gate(own, row.id, [paypal_live.GATE])
                await own.commit()
        except Exception as exc:  # noqa: BLE001
            await errors.report(message.bot, exc, "PayPal: не отметил сообщение")
    return mine


@router.message(F.photo | F.document)
async def on_staff_file(message: Message, session: AsyncSession,
                        db_chat: TgChat) -> None:
    """Наші кинули клієнту платіжку файлом чи скріном — підтвердження.

    Файли клієнтів сюди не потрапляють: SkipHandler віддає їх далі
    (підпис PayPal, інвойси) як і раніше.
    """
    from aiogram.dispatcher.event.bases import SkipHandler

    from services.bot import errors
    from services.bot.handlers import opflow

    if db_chat.role is not ChatRole.CLIENT or not db_chat.is_enabled:
        raise SkipHandler
    uid = message.from_user.id if message.from_user else None
    if uid is None or uid not in await staff_repo.ids(session):
        raise SkipHandler
    try:
        if await opflow.proof_from_client_chat(message.bot, session, db_chat,
                                               message):
            return
    except Exception as exc:  # noqa: BLE001
        await session.rollback()
        await errors.report(message.bot, exc, "Подтверждение из чата клиента")
    raise SkipHandler


@router.message(F.caption)
async def on_caption(message: Message, session: AsyncSession,
                     db_chat: TgChat) -> None:
    """Фото чи файл із підписом у чаті клієнта.

    Медіа система не зберігає — так домовлено. Виняток один: клієнт
    підтверджує оплату PayPal скріном, і дата, ім'я, сума й посилання
    стоять саме в підписі до нього. Без цього ✅ «оплатил» не ставилось
    би ніколи. Зберігаємо лише тоді, коли підпис справді стосується
    пачки, — решта медіа, як і раніше, проходить повз.
    """
    if db_chat.role in (ChatRole.SUPPORT, ChatRole.OPERATOR):
        return
    if not db_chat.is_enabled:
        return

    from fxcore import paypal
    caption = message.caption or ""
    if not (paypal.link_tokens(caption) or paypal.parse_payers(caption)
            or paypal.parse_arrived(caption) or paypal.parse_state(caption)):
        return

    saved = await _save_message(
        session, message, db_chat, text=caption, has_media=True,
        media_type="photo" if message.photo else "document")
    if saved is None:
        return
    await session.commit()
    if not await _paypal(message, session, db_chat, saved):
        # Не наше — прибирати рядок не треба, але й у аналіз він не піде:
        # підпис до медіа раніше не зберігався, і змінювати це заради
        # одного випадку не варто.
        await msg_repo.set_gate(session, saved.id, ["MEDIA"])
        await session.commit()


@router.message(F.text)
async def on_text(
    message: Message, session: AsyncSession, db_chat: TgChat, debouncer: Debouncer
) -> None:
    # Хто пише на дошці — той наш співробітник. Запам'ятовуємо, щоб потім
    # не приймати його повідомлення в клієнтському чаті за заявку клієнта.
    if db_chat.role in (ChatRole.SUPPORT, ChatRole.OPERATOR) and message.from_user:
        await staff_repo.remember(
            session, message.from_user.id,
            message.from_user.full_name, db_chat.tg_chat_id,
        )
        await session.commit()
        return  # на дошках нічого не аналізуємо, там немає заявок

    if not db_chat.is_enabled:
        return  # чат не увімкнено — мовчимо й нічого не зберігаємо

    saved = await _save_message(
        session, message, db_chat, text=message.text, has_media=False, media_type=None
    )
    if saved is None:
        return  # дубль апдейту

    await chat_repo.touch_last_message(session, db_chat.id, message.date)

    # Прием PayPal іде повз вікно аналізу: див. paypal_live. Спершу
    # фіксуємо саме повідомлення — збій пачки не має його відкотити.
    await session.commit()

    # Неробочий час: клієнт один раз отримує відповідь, коли ми відповімо.
    try:
        from services.bot import after_hours
        uid = message.from_user.id if message.from_user else None
        staff_now = (uid is not None and uid in await staff_repo.ids(session)
                     and not (saved.raw or {}).get("as_client"))
        await after_hours.maybe_reply(message, session, db_chat,
                                      from_staff=staff_now)
    except Exception:  # noqa: BLE001
        await session.rollback()
        log.exception("after_hours.failed")

    await _paypal(message, session, db_chat, saved)

    # Наші написали клієнту тариф, курс чи розрахунок — бот бере це в
    # картку й закриває крок «тариф и расчёт» (див. opflow.from_client_chat).
    from services.bot import errors
    from services.bot.handlers import opflow
    try:
        # Хеш переказу від наших — підтвердження виплати, заявка
        # закривається сама (opflow.proof_from_client_chat).
        if await opflow.proof_from_client_chat(message.bot, session, db_chat,
                                               message):
            # Хеш — не запит клієнта: у вікно аналізу він не йде, інакше
            # «Отправили 10 638 USDT …» ставало новою заявкою на цю суму.
            await msg_repo.set_gate(session, saved.id, ["PROOF"])
            await session.commit()
        elif not await opflow.from_client_chat(message.bot, session, db_chat,
                                               message):
            # Клієнт прислав інвойси для оплати (Пополнение Payoneer).
            uid = message.from_user.id if message.from_user else None
            if uid not in await staff_repo.ids(session):
                if not await opflow.invoices_from_client(message.bot, session,
                                                         db_chat, message):
                    # Клієнт кинув свій гаманець USDT для виплати.
                    await opflow.wallet_from_client(message.bot, session,
                                                    db_chat, message)
    except Exception as exc:  # noqa: BLE001
        await session.rollback()
        await errors.report(message.bot, exc, "Тариф или инвойсы из чата клиента")

    # таймер тиші: аналіз запуститься, коли чат затихне
    pending = debouncer.bump(db_chat.id, db_chat.debounce_seconds)

    log.info(
        "msg.saved",
        chat=db_chat.tg_chat_id,
        msg_id=saved.id,
        pending=pending,
        thread=saved.thread_key,
    )
