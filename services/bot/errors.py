"""Що робити, коли обробник упав.

Найдорожчий клас помилок у цій системі — не ті, що ламають документ, а
ті, після яких бот просто мовчить. Людина натиснула кнопку, нічого не
сталося, і далі починається розслідування: де саме, на якому кроці, що
взагалі робилось. Трасування при цьому весь час лежало в лозі
контейнера — тобто відповідь була, але тільки для того, хто знає, де
дивитись.

Так уже сталося щонайменше чотири рази: відсутній атрибут у модулі,
незареєстрований шрифт, другий незареєстрований шрифт, і ще один
незареєстрований шрифт. Кожного разу симптом був однаковий — «бот не
реагує», — і кожного разу пошук починався з нуля.

Тому помилка тепер каже про себе сама:

  — у чат, де вона сталася, йде коротке «зламалось, спробуйте ще раз»:
    людині треба знати, що її дію не виконано, і більше нічого;
  — адміністраторам іде технічний текст із назвою помилки, файлом і
    рядком — рівно стільки, щоб зрозуміти, куди дивитись, і не більше;
  — у лог іде повне трасування, як і раніше.

Сам перехоплювач не має права впасти: помилка в обробнику помилок
перетворює одну поломку на дві, причому друга знову мовчазна. Тому тут
кожен крок окремо загорнутий, а невдача будь-якого з них просто означає,
що решта кроків усе одно виконається.
"""

from __future__ import annotations

import traceback

from aiogram import Bot, Dispatcher
from aiogram.types import CallbackQuery, ErrorEvent, Message

from fxcore.db import SessionFactory
from fxcore.enums import ChatRole, StaffRole
from fxcore.logging import get_logger
from fxcore.repositories import chat as chat_repo
from fxcore.repositories import staff as staff_repo

log = get_logger("bot.errors")

# Скільки символів технічного тексту віддаємо адміністратору. Повне
# трасування в чаті нечитабельне й усе одно обрізається Telegram; назви
# помилки й останнього рядка нашого коду вистачає, щоб знати, куди йти.
LIMIT = 600

SORRY = ("⚠️ <b>Что-то сломалось.</b>\n"
         "Действие не выполнено. Попробуйте ещё раз. Если ошибка повторится, "
         "скажите администратору: он уже получил подробности.")


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _where(exc: BaseException) -> str:
    """Останній кадр трасування, який належить нам.

    Не найглибший: найглибший майже завжди всередині aiogram, reportlab
    або sqlalchemy, і він каже, чим саме там незручно, а не де наша
    помилка. Потрібен останній наш — рядок, який треба відкрити.
    """
    ours = [f for f in traceback.extract_tb(exc.__traceback__)
            if "/app/services/" in f.filename or "/app/packages/" in f.filename]
    frame = ours[-1] if ours else None
    if frame is None:
        return ""
    short = frame.filename.split("/app/", 1)[-1]
    return f"{short}:{frame.lineno} в {frame.name}()"


def _chat_and_user(event: ErrorEvent) -> tuple[int | None, str, int | None]:
    """Куди відповідати, якого типу цей чат і хто натиснув."""
    update = event.update
    message: Message | None = getattr(update, "message", None)
    query: CallbackQuery | None = getattr(update, "callback_query", None)

    if query is not None and query.message is not None:
        return (query.message.chat.id, query.message.chat.type,
                query.from_user.id if query.from_user else None)
    if message is not None and message.chat is not None:
        return (message.chat.id, message.chat.type,
                message.from_user.id if message.from_user else None)
    return None, "", None


async def _may_write(chat_id: int, chat_type: str) -> bool:
    """Чи можна взагалі щось написати в цей чат.

    Головне правило системи: у чатах клієнтів бот мовчить. Єдине, що він
    там каже, — підтвердження операції, і тільки після натискання кнопки.
    Повідомлення «щось зламалось» під це не підпадає: клієнт побачив би
    технічний збій свого контрагента, а поломка при цьому все одно
    лишилась би нашою.

    Тому в групи пишемо лише там, де роль чату — дошка. Приватні чати
    безпечні за визначенням: клієнтський чат ніколи не приватний.

    Не вдалося визначити роль — мовчимо. Помилка перехоплювача не варта
    порушення головного правила, а адміністратор дізнається однаково.
    """
    if chat_type == "private":
        return True
    try:
        async with SessionFactory() as session:
            row = await chat_repo.get_by_tg_id(session, chat_id)
    except Exception:  # noqa: BLE001
        return False
    return row is not None and row.role in (ChatRole.SUPPORT, ChatRole.OPERATOR)


async def _admins(skip: int | None) -> list[int]:
    """Кому надсилати технічний текст.

    Своя сесія, а не та, що була в обробнику: та вже відкотилась разом із
    винятком, і працювати з нею не можна. Тут це особливо важливо, бо
    найчастіша причина падіння — якраз база.
    """
    try:
        async with SessionFactory() as session:
            rows = await staff_repo.with_role(session, StaffRole.ADMIN)
            return [a.tg_user_id for a in rows if a.tg_user_id != skip]
    except Exception:  # noqa: BLE001
        return []


async def report(bot: Bot, exc: BaseException, label: str) -> None:
    """Сказати адміністраторам про помилку, яку обробник сам перехопив.

    Перехоплену помилку на кшталт збою пачки PayPal бот не має права
    пропустити далі — інакше разом із пачкою зупинилось би й звичайне
    розпізнавання. Але й мовчати не можна: саме так перехоплена помилка
    й ховається. Перший збій пачки ми побачили лише тому, що лог-рядок
    про неї сам упав і дійшов сюди вже чужою помилкою, без оригіналу.
    """
    where = _where(exc)
    log.error("caught.failed", label=label,
              error=f"{type(exc).__name__}: {exc}", where=where,
              trace="".join(traceback.format_exception(
                  type(exc), exc, exc.__traceback__))[-4000:])
    detail = _escape(f"{type(exc).__name__}: {exc}")[:LIMIT]
    text = (f"🔧 <b>{_escape(label)}</b>\n<code>{detail}</code>"
            + (f"\n\n{_escape(where)}" if where else ""))
    for admin in await _admins(skip=None):
        try:
            await bot.send_message(admin, text)
        except Exception:  # noqa: BLE001
            pass


def attach(dp: Dispatcher, bot_name: str) -> None:
    """Повісити перехоплювач на диспетчер. Робиться один раз на старті."""

    @dp.errors()
    async def on_error(event: ErrorEvent, bot: Bot) -> bool:
        exc = event.exception
        where = _where(exc)

        # Лог — перший і безумовний. Усе інше може не вийти (Telegram
        # недоступний, база лежить), а запис лишиться.
        log.error("handler.failed", bot=bot_name,
                  error=f"{type(exc).__name__}: {exc}", where=where,
                  trace="".join(traceback.format_exception(
                      type(exc), exc, exc.__traceback__))[-4000:])

        chat, kind, user = _chat_and_user(event)

        # Людині — коротко. Але тільки туди, де нам узагалі можна писати:
        # у чаті клієнта бот мовчить, і технічний збій цього не змінює.
        if chat is not None and await _may_write(chat, kind):
            try:
                await bot.send_message(chat, SORRY)
            except Exception:  # noqa: BLE001
                pass

        detail = _escape(f"{type(exc).__name__}: {exc}")[:LIMIT]
        text = (f"🔧 <b>{bot_name}: упал обработчик</b>\n"
                f"<code>{detail}</code>"
                + (f"\n\n{_escape(where)}" if where else ""))

        for admin in await _admins(skip=None):
            # Якщо адміністратор і є той, хто натиснув, і сталося це в
            # його особистому чаті, коротке повідомлення туди вже пішло.
            # Технічне теж потрібне — але одним повідомленням нижче, а не
            # замість: коротке каже «дію не виконано», технічне каже чому.
            try:
                await bot.send_message(admin, text)
            except Exception:  # noqa: BLE001
                pass

        # True означає «помилку оброблено»: aiogram не друкуватиме
        # трасування вдруге, бо воно вже в лозі, у нашому форматі.
        return True
