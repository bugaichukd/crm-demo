"""Нагадування про задачі, які застоялись на етапі.

Замінює попереднього сторожа мовчання. Той сигналив, якщо клієнту не
відповіли 15 хвилин — і в цьому бізнесі давав би суцільні хибні
спрацювання: за розбором переписки нормальна пауза тут доба й більше,
а відповідають зазвичай за хвилини (docs/11_CHAT_ANALYSIS.md).

Пороги були різні на кожен етап і зібрані з медіан реальної переписки.
Етапи згорнулись на вимогу замовника — лишилось одне його правило:
задача відкрита, а руху в ній немає годину.

Нагадування — одне зведення на дошку, а не картка на кожну задачу. Дошка
тепер один список, і окремі нагадування лягали б поверх нього дублями.
"""

import asyncio
from datetime import datetime, timedelta, timezone

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import select

from fxcore.db import SessionFactory
from fxcore.config import settings
from fxcore.enums import SILENT_HOURS, ChatRole, DealStatus, StaffRole
from fxcore.repositories import deal as deal_repo
from fxcore.repositories import staff as staff_repo
from fxcore.logging import get_logger
from fxcore.models.chat import TgChat
from fxcore.models.deal import Deal
from services.bot import board_list, desk, notify, routing

log = get_logger("bot.watchdog")

# Як часто обходимо заявки. Береться з настройки, щоб міняти без
# перезбірки образу; за замовчуванням година.
#
# Дрібніше не має сенсу: поріг тиші рахується в годинах, і заявка, яка
# мовчить третю годину, мовчатиме й через п'ять хвилин. Зате кожен обхід
# коштує людині повідомлення.
CHECK_EVERY = settings.watchdog_every
REMIND_AGAIN_AFTER = 24    # повторне нагадування про ту саму задачу, годин

# Стеля списку в нагадуванні. Не про зручність, а про межу Telegram:
# сто кнопок на одне повідомлення. «И ещё 3» замовник просив прибрати —
# усі заявки мають бути видні, тому обрізаємо тільки на самій межі.
REMIND_MAX = 80


def _silent_hours(deal: Deal, chat_last: datetime | None,
                  now: datetime) -> float | None:
    """Скільки годин у задачі нічого не відбувається.

    Дивимось на пізніше з двох: остання репліка в чаті клієнта й останній
    рух самої задачі. Інакше активна переписка без дій на дошці — або
    навпаки — виглядала б як тиша.
    """
    marks = [m for m in (chat_last, deal.stage_since, deal.last_activity_at) if m]
    if not marks:
        return None
    hours = (now - max(marks)).total_seconds() / 3600
    return hours if hours >= SILENT_HOURS else None


def _human(hours: float) -> str:
    if hours < 48:
        return f"{int(hours)} ч"
    return f"{int(hours // 24)} дн"


async def check_once(bot: Bot) -> int:
    """Одне зведення на дошку про задачі, у яких тиша.

    Раніше пороги були різні для кожного етапу й узяті з медіан реальної
    переписки: «реквізити надано три доби тому» відрізнялось від «видача
    готується три доби». Етапи згорнулись на вимогу замовника, і разом із
    ними зникла підстава розрізняти ці випадки. Лишилось його правило —
    година тиші при відкритій задачі.

    Зведення, а не картка на кожну задачу: дошка тепер один список, і
    вісім нагадувань поховали б його під собою.
    """
    now = datetime.now(timezone.utc)

    async with SessionFactory() as session:
        # Сторож пише тільки сапортам.
        #
        # Група операторів — канал доказів оплати, і зведення «без
        # движения: 1» у ній нікому не адресоване: оператор бачить свої
        # картки й так, а застряглі заявки розбирає сапорт. Кожне чуже
        # повідомлення там відсуває квитанції вгору.
        targets = {
            "SUPPORT": (ChatRole.SUPPORT,
                        await routing.board_id(session, ChatRole.SUPPORT)),
        }
        if not any(cid for _, cid in targets.values()):
            return 0

        rows = (await session.execute(
            select(Deal).where(Deal.status.in_(
                [s.value for s in DealStatus.open_statuses()]))
        )).scalars().all()
        if not rows:
            return 0

        last_seen = dict((await session.execute(
            select(TgChat.id, TgChat.last_message_at)
            .where(TgChat.id.in_({d.chat_id for d in rows}))
        )).all())

        quiet: dict[str, list[tuple[Deal, float]]] = {"SUPPORT": [], "OPERATOR": []}
        for deal in rows:
            hours = _silent_hours(deal, last_seen.get(deal.chat_id), now)
            if hours is None:
                continue
            # Не нагадуємо про те саме частіше разу на добу: нагадування,
            # яке приходить щогодини, перестають читати вже до обіду.
            if deal.bumped_at and (now - deal.bumped_at) < timedelta(hours=REMIND_AGAIN_AFTER):
                continue
            quiet["OPERATOR" if deal.at_operator else "SUPPORT"].append((deal, hours))

        sent = 0
        for board, items in quiet.items():
            role, chat_id = targets.get(board, (None, None))
            if not items or not chat_id:
                continue

            worst = max(items, key=lambda p: p[1])
            text = (
                f"⏰ <b>Без движения: {len(items)}</b>\n"
                f"<i>Дольше всех висит {worst[0].public_no}, уже {_human(worst[1])}. "
                f"Все они в фильтре «⚠️ Внимание».</i>"
            )
            if await notify.send(bot, chat_id, text, None, "watchdog"):
                for deal, _ in items:
                    deal.bumped_at = now
                sent += 1
                await board_list.refresh(session=session, bot=bot, role=role,
                                         bump=True, force=True)

        await session.commit()

    if sent:
        log.info("watchdog.reminders_sent", boards=sent)
    return sent


def _remind_text(stale: list, untaken: list) -> str | None:
    """Заголовок нагадування. None — якщо нагадувати нема про що.

    Два різні приводи, і плутати їх не можна. «Не взяли в роботу» — це
    заявка, яку ніхто не відкривав; «без відповіді» — та, яку взяли й
    забули. Перше вирішується за секунду, друге вимагає розібратись.

    Самі заявки нижче кнопками, тому тут лишились числа. Розділити їх
    підзаголовками між кнопками неможливо: у Telegram увесь текст іде
    зверху, уся клавіатура під ним, і чергувати їх нема як. Тому порядок
    кнопок повторює порядок рядків — спершу невзяті, далі без відповіді.
    """
    if not stale and not untaken:
        return None

    lines = ["⏰ <b>Напоминание</b>", ""]
    if untaken:
        lines.append(f"<b>Не взяты в работу: {len(untaken)}</b>")
    if stale:
        lines.append(f"<b>Нет ответа в чате: {len(stale)}</b>")
    lines.append("\n<i>Нажмите на строку заявки под этим сообщением, "
                 "и откроется её "
                 "карточка с кнопками. Число справа показывает, сколько "
                 "времени по заявке ничего не происходит.\n"
                 "Напоминание можно убрать кнопкой внизу, сами заявки "
                 "при этом никуда не денутся и останутся в списке.</i>")
    return "\n".join(lines)


def _remind_keyboard(untaken: list, stale: list,
                     titles: dict[int, str]) -> InlineKeyboardMarkup:
    """Кожна заявка — окрема кнопка, зверху вниз.

    Були номери через кому й «и ещё 3». Номер через кому нічого не
    відкриває: щоб дійти до заявки, її доводилось шукати руками в
    списку. Тепер натискання відкриває картку тим самим шляхом, що й
    із дошки — обробник один на обидва місця.

    Замість статусу тут вік: у нагадуванні питання не «де вона», а
    «скільки вже висить», і саме цього числа бракувало.
    """
    rows = [
        [InlineKeyboardButton(
            text=f"{deal.public_no} | {desk._client(titles.get(deal.chat_id, '—'))}"
                 f" | {_human(hours)}",
            callback_data=f"d:o:{deal.id}")]
        for deal, hours in [*untaken, *stale][:REMIND_MAX]
    ]
    rows.append([InlineKeyboardButton(
        text="Скрыть напоминание, заявки останутся",
        callback_data="rm:hide")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def remind_private(bot: Bot, session, now: datetime) -> int:
    """Нагадування в особисті діалоги.

    Одне на людину, і нове замінює попереднє. Це та сама вимога, що й до
    дошки: у чаті має бути видно стан справ, а не історію того, скільки
    разів бот про них згадував.
    """
    rows = (await session.execute(
        select(Deal).where(Deal.status.in_(
            [s.value for s in DealStatus.open_statuses()]))
    )).scalars().all()

    last_seen = dict((await session.execute(
        select(TgChat.id, TgChat.last_message_at)
        .where(TgChat.id.in_({d.chat_id for d in rows}))
    )).all()) if rows else {}

    buckets: dict[str, tuple[list, list]] = {"SUPPORT": ([], []), "OPERATOR": ([], [])}
    for deal in rows:
        hours = _silent_hours(deal, last_seen.get(deal.chat_id), now)
        if hours is None:
            continue
        stale, untaken = buckets["OPERATOR" if deal.at_operator else "SUPPORT"]
        (untaken if deal.status is DealStatus.NEW else stale).append((deal, hours))

    titles = dict((await session.execute(
        select(TgChat.id, TgChat.title)
        .where(TgChat.id.in_({d.chat_id for d in rows}))
    )).all()) if rows else {}

    sent = 0
    for role in (StaffRole.SUPPORT, StaffRole.OPERATOR, StaffRole.ADMIN):
        for staff in await staff_repo.with_role(session, role):
            board = "OPERATOR" if staff.acting is StaffRole.OPERATOR else "SUPPORT"
            stale, untaken = buckets[board]
            text = _remind_text(stale, untaken)

            # Старе прибираємо завжди — навіть коли нового немає. Інакше
            # нагадування про вже розібрані заявки висіло б до вечора.
            if staff.remind_msg_id:
                await notify.delete(bot, staff.tg_user_id, staff.remind_msg_id)
                staff.remind_msg_id = None

            # Людині, яка ще жодного разу не відкривала бота, писати не
            # можна: Telegram не дозволяє боту почати діалог першим.
            if text is None or staff.list_msg_id is None:
                continue

            # Не частіше, ніж раз на проміжок, і рахуємо це за годинником,
            # а не за кількістю обходів.
            #
            # Сторож починає роботу з повного обходу, тому кожен
            # перезапуск бота був ще одним нагадуванням. У день, коли
            # оновлення виходять десятками, людина отримувала їх
            # десятками — і виглядало це як зламаний таймер.
            if (staff.remind_sent_at
                    and (now - staff.remind_sent_at).total_seconds()
                    < CHECK_EVERY * 0.9):
                continue

            msg_id = await notify.send(
                bot, staff.tg_user_id, text,
                _remind_keyboard(untaken, stale, titles), "remind")
            if msg_id:
                staff.remind_msg_id = msg_id
                staff.remind_sent_at = now
                sent += 1

    return sent


# Скільки днів закрита задача лишається видимою на дошці згорнутим рядком.
# Тиждень — щоб понеділковий розбір п'ятничних угод ще щось знаходив.
KEEP_CLOSED_DAYS = 7

# Скільки днів після закриття заявки на сервері лишається копія
# квитанції. Домовлено із замовником: у чаті доказ вічний, на диску —
# тиждень.
KEEP_PROOF_DAYS = 7


async def cleanup_closed(bot: Bot) -> int:
    """Прибрати з дошок згорнуті рядки давно закритих задач.

    Самі задачі лишаються в базі назавжди — прибираємо лише повідомлення.
    Дошка має показувати роботу, а не архів: через місяць згорнуті рядки
    складають більшу її частину, і серед них губиться те, що в роботі.

    Видалити чуже повідомлення бот може лише з правом адміністратора; без
    нього рядок просто лишиться, і це не привід зупиняти решту.
    """
    edge = datetime.now(timezone.utc) - timedelta(days=KEEP_CLOSED_DAYS)
    removed = 0

    async with SessionFactory() as session:
        support = await routing.board_id(session, ChatRole.SUPPORT)
        operator = await routing.board_id(session, ChatRole.OPERATOR)

        for deal in await deal_repo.collapsed_before(session, edge):
            if support and deal.support_card_msg_id:
                await notify.delete(bot, support, deal.support_card_msg_id)
                deal.support_card_msg_id = None
                removed += 1
            if operator and deal.operator_card_msg_id:
                await notify.delete(bot, operator, deal.operator_card_msg_id)
                deal.operator_card_msg_id = None
                removed += 1

        await session.commit()

    if removed:
        log.info("watchdog.cleaned", messages=removed, older_than_days=KEEP_CLOSED_DAYS)
    return removed


async def cleanup_proofs() -> int:
    """Прибрати з диска квитанції давно закритих заявок.

    Домовленість проста: доказ оплати живе в чаті операторів вічно, а
    копія на сервері — тиждень після закриття заявки. Копія потрібна на
    випадок, коли Telegram нам більше не доступний: чат почистили, бота
    прибрали з групи. Через тиждень після закриття така потреба вже не
    виникає, а чужі квитанції без потреби ми не зберігаємо.

    Рахуємо саме від закриття, а не від надсилання: заявка може тижнями
    висіти в «Оплачено», і файл потрібен усі ці дні.

    Запис про шлях прибираємо разом із файлом — інакше картка посилалась
    би на те, чого вже немає.
    """
    from pathlib import Path

    edge = datetime.now(timezone.utc) - timedelta(days=KEEP_PROOF_DAYS)
    removed = 0

    async with SessionFactory() as session:
        for deal in await deal_repo.closed_before(session, edge):
            path = (deal.requisites or {}).get("_proof_path")
            if not path:
                continue
            try:
                Path(path).unlink(missing_ok=True)
            except OSError as exc:
                log.error("watchdog.proof_unlink_failed", deal=deal.public_no,
                          error=str(exc))
                continue
            rest = {k: v for k, v in (deal.requisites or {}).items()
                    if k != "_proof_path"}
            deal.requisites = rest
            removed += 1
        await session.commit()

    if removed:
        log.info("watchdog.proofs_cleaned", files=removed,
                 older_than_days=KEEP_PROOF_DAYS)
    return removed


async def run(bot: Bot) -> None:
    log.info("watchdog.started", every=CHECK_EVERY, silent_hours=SILENT_HOURS)
    while True:
        try:
            await check_once(bot)
            async with SessionFactory() as session:
                await remind_private(bot, session, datetime.now(timezone.utc))
                await session.commit()
            await cleanup_closed(bot)
            await cleanup_proofs()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            # Сторож не має права впасти назавжди через одну помилку:
            # він тихо перестав би працювати, і ніхто б цього не помітив.
            log.error("watchdog.failed", error=str(exc))
        await asyncio.sleep(CHECK_EVERY)
