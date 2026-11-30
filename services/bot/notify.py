"""Надсилання карток на дошки.

Головне правило: **у чатах із клієнтами бот не пише нічого**, крім єдиного
винятку — підтвердження проведеної операції, і тільки після явного
натискання кнопки. Усе інше йде на дошки сапортів і операторів.

Адресата ці функції не обчислюють: він приходить згори, з `routing`.
Так модуль лишається без залежності від бази.
"""

import asyncio

from aiogram import Bot
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramMigrateToChat,
    TelegramRetryAfter,
)

from fxcore.logging import get_logger

log = get_logger("bot.notify")

RETRIES = 3
BACKOFF = (1, 3, 7)   # секунди між спробами

# Коли звичайну групу підвищують до супергрупи, її ID змінюється.
# Telegram повідомляє новий ID у помилці — запам'ятовуємо й далі шлемо туди,
# щоб не втратити картки до моменту, коли людина оновить .env.
_MIGRATED: dict[int, int] = {}


def resolve_chat(chat_id: int) -> int:
    """Актуальний ID з урахуванням міграції групи в супергрупу."""
    seen = set()
    while chat_id in _MIGRATED and chat_id not in seen:
        seen.add(chat_id)
        chat_id = _MIGRATED[chat_id]
    return chat_id


# Куди повідомити про міграцію, щоб вона пережила перезапуск. Ставиться
# у main.py; сам notify до бази не ходить і ходити не повинен.
_migration_sink = None


def set_migration_sink(fn) -> None:
    """Хто запише міграцію в базу. fn(old_id, new_id) — корутина."""
    global _migration_sink
    _migration_sink = fn


def remember_migration(old_id: int, new_id: int) -> None:
    """Група стала супергрупою — її id змінився.

    Словник у пам'яті рятує поточну картку, але живе рівно до перезапуску
    процесу. Тому одразу передаємо новий id туди, де його збережуть.

    Штатний шлях інший: Telegram надсилає службове повідомлення у стару
    групу, і його ловить groups.on_migrate. Але якщо саме в цю мить бот
    був вимкнений — під час розгортання, наприклад, — повідомлення бот
    не побачить ніколи, і чат лишиться зі старим id назавжди.
    """
    if _MIGRATED.get(old_id) == new_id:
        return                       # уже знаємо, не дублюємо запис

    _MIGRATED[old_id] = new_id
    log.warning("notify.chat_migrated", old=old_id, new=new_id)

    if _migration_sink is not None:
        asyncio.create_task(_migration_sink(old_id, new_id))


async def _with_retry(what: str, coro_factory, **ctx):
    """Мережа до Telegram буває недоступна на секунди — це не привід губити картку.

    Повертає результат або None, якщо всі спроби провалились.
    """
    for attempt in range(RETRIES):
        try:
            return await coro_factory()
        except TelegramMigrateToChat as exc:
            # групу підвищили до супергрупи — запам'ятовуємо новий ID
            # і повторюємо туди, не витрачаючи спробу даремно
            old = ctx.get("to")
            if old:
                remember_migration(int(old), exc.migrate_to_chat_id)
            return "migrated"
        except TelegramRetryAfter as exc:
            # Telegram сам сказав, скільки чекати
            await asyncio.sleep(exc.retry_after + 1)
        except TelegramAPIError as exc:
            msg = str(exc).lower()
            if "not modified" in msg:
                return "unchanged"
            # помилки, які повтором не лікуються
            # «can't parse entities» — помилка в розмітці тексту. Повтор її
            # не виправить, а три спроби з паузами на кожну картку тримали
            # обробник хвилинами, і решта кнопок чекала на нього.
            if any(s in msg for s in ("chat not found", "bot was blocked",
                                      "not enough rights", "message to edit not found",
                                      "can't parse entities")):
                log.error(f"{what}.permanent", error=str(exc), **ctx)
                return None
            if attempt == RETRIES - 1:
                log.error(f"{what}.failed", attempts=RETRIES, error=str(exc), **ctx)
                return None
            await asyncio.sleep(BACKOFF[attempt])
        except Exception as exc:  # noqa: BLE001  — мережеві збої aiohttp
            if attempt == RETRIES - 1:
                log.error(f"{what}.failed", attempts=RETRIES, error=str(exc), **ctx)
                return None
            log.warning(f"{what}.retry", attempt=attempt + 1, error=str(exc), **ctx)
            await asyncio.sleep(BACKOFF[attempt])
    return None


async def send(bot: Bot, target: int, text: str, markup, tag: str = "") -> int | None:
    """Надіслати повідомлення на дошку. Повертає id або None.

    Примітив: що саме надсилати, вирішує `boards`. Тут — лише доставка
    з ретраями й обробкою міграції групи в супергрупу.
    """
    for _ in range(2):
        msg = await _with_retry(
            "notify.send",
            lambda t=target: bot.send_message(
                chat_id=t, text=text, reply_markup=markup,
                disable_web_page_preview=True,
            ),
            deal=tag, to=target,
        )
        if msg == "migrated":
            new_target = resolve_chat(target)
            if new_target != target:
                target = new_target
                continue
            return None
        break

    if msg is None or isinstance(msg, str):
        return None
    log.info("notify.sent", deal=tag, to=target, msg=msg.message_id)
    return msg.message_id


async def send_media(bot: Bot, target: int, kind: str, file_id: str,
                     caption: str | None = None, tag: str = "") -> int | None:
    """Переслати файл. kind — photo або document.

    Фото, надіслане як документ, через send_photo не пройде і навпаки:
    Telegram розрізняє їх за способом завантаження, а не за вмістом.
    Тому спосіб зберігаємо разом із file_id.
    """
    def _call(to: int):
        if kind == "photo":
            return bot.send_photo(chat_id=to, photo=file_id, caption=caption)
        return bot.send_document(chat_id=to, document=file_id, caption=caption)

    msg = await _with_retry("notify.media", lambda: _call(target),
                            deal=tag, to=target)
    if msg == "migrated":
        new_target = resolve_chat(target)
        if new_target != target:
            msg = await _with_retry("notify.media", lambda: _call(new_target),
                                    deal=tag, to=new_target)

    if msg is None or isinstance(msg, str):
        return None
    log.info("notify.media_sent", deal=tag, to=target, kind=kind, msg=msg.message_id)
    return msg.message_id


async def delete(bot: Bot, target: int, message_id: int) -> bool:
    """Прибрати повідомлення. Провал — не помилка.

    Бот може видаляти свої повідомлення перші 48 годин, а чужі — лише маючи
    право адміністратора. Ми прибираємо службову переписку одразу після
    використання, тобто в межах секунд, тож обмеження не заважає. Якщо прав
    немає — просто лишиться зайвий рядок, ламати через це нічого не можна.
    """
    try:
        await bot.delete_message(chat_id=target, message_id=message_id)
        return True
    except Exception as exc:  # noqa: BLE001
        log.debug("notify.delete_failed", to=target, msg=message_id, error=str(exc))
        return False


async def delete_after(bot: Bot, target: int, seconds: float, *message_ids: int) -> None:
    """Прибрати повідомлення через кілька секунд, у фоні.

    Потрібно для службових відповідей у КЛІЄНТСЬКИХ чатах. `/fx_on` виконують
    саме там, і відповідь «Сбор включён, бот будет создавать задачи» бачить
    клієнт — тобто ми повідомляємо йому, що читаємо його переписку.
    Прибрати відповідь одразу теж не можна: той, хто виконав команду, має
    зрозуміти, що вона спрацювала. Тому пауза й видалення.
    """
    async def _later() -> None:
        await asyncio.sleep(seconds)
        for mid in message_ids:
            await delete(bot, target, mid)

    asyncio.create_task(_later())


async def flash(bot: Bot, target: int, text: str, seconds: float = 8) -> None:
    """Сказати щось і прибрати за собою.

    Для відповідей, які нічого не питають: «сначала откройте заявку»,
    «доступа нет», «уже отправляли». Кожна з них корисна рівно одну
    секунду, а лишається в чаті назавжди — і за день дошка тоне серед
    двох десятків таких реплік.

    Домовленість із замовником проста: у чаті живуть панель і дошка,
    решта зникає сама.
    """
    msg = await _with_retry("notify.flash",
                            lambda: bot.send_message(chat_id=target, text=text),
                            to=target)
    if msg is None or isinstance(msg, str):
        return
    await delete_after(bot, target, seconds, msg.message_id)


async def edit_markup(bot: Bot, target: int, message_id: int, markup,
                      tag: str = "") -> bool:
    """Змінити лише кнопки, лишивши текст.

    Окремо від edit(), бо той вимагає текст: передати туди None означало б
    стерти вміст повідомлення. Потрібно там, де людина ходить по меню й
    сама картка не змінюється — інакше вона «стрибала» б у стрічці.
    """
    result = await _with_retry(
        "notify.edit_markup",
        lambda: bot.edit_message_reply_markup(
            chat_id=target, message_id=message_id, reply_markup=markup),
        deal=tag, to=target,
    )
    return result is not None and not isinstance(result, str)


async def edit_caption(bot: Bot, target: int, message_id: int, caption: str,
                       markup=None, tag: str = "") -> bool:
    """Змінити підпис до файла.

    Окремо від edit(), бо повідомлення з документом тексту не має — у
    нього підпис, і edit_message_text на ньому не працює.

    Потрібне там, де файл треба позначити недійсним. Видалити його не
    вийде: Telegram дозволяє боту видаляти повідомлення лише перші сорок
    вісім годин, а рахунок перероблюють і через тиждень. Підпис же
    редагується завжди.
    """
    result = await _with_retry(
        "notify.edit_caption",
        lambda: bot.edit_message_caption(
            chat_id=target, message_id=message_id, caption=caption,
            reply_markup=markup),
        deal=tag, to=target,
    )
    return result is not None and not isinstance(result, str)


async def edit(bot: Bot, target: int, message_id: int, text: str,
               markup, tag: str = "") -> bool:
    """Оновити картку на місці. False — якщо повідомлення вже немає."""
    result = await _with_retry(
        "notify.edit",
        lambda: bot.edit_message_text(
            chat_id=target, message_id=message_id, text=text,
            reply_markup=markup, disable_web_page_preview=True,
        ),
        deal=tag, to=target,
    )
    # "unchanged" означає, що текст той самий — картка актуальна, це успіх
    return result is not None
