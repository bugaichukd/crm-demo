"""Виклик старших: казначея на консультацію, керівника на проблему.

Статуси «Проблема» і «Консультация» існують від міграції 015, але досі
нікого не кликали: сапорт ставив позначку, і задача просто стояла з нею,
поки хтось випадково не подивиться на дошку. Тобто позначка означала
«я покликав», а насправді не кликала нікого — найгірший різновид тихої
поломки, бо людина впевнена, що зробила крок.

Чому виклик живе тут, а не в місцях, де змінюється стан. Точок зміни
п'ять: групова картка, панель у приваті, відповідь на запит причини,
підтвердження оператора, меню статусів. Виклик, вписаний у кожну з них,
рано чи пізно з'явився б у чотирьох.

Тому єдиний вхід — boards.sync, який і так виконується після кожної
зміни. Ціна такого рішення — sync викликається десятки разів за життя
задачі, а покликати треба один раз; тому в задачі є escalated_at, і
рішення приймається за ним, а не за тим, звідки нас покликали.

Побічна вигода: якщо доставка не вдалась, escalated_at лишиться
порожнім, і наступна ж перемальовка картки спробує ще раз.
"""

from datetime import datetime, timezone

from aiogram import Bot
from sqlalchemy.ext.asyncio import AsyncSession

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from fxcore.enums import (
    ESCALATE_TO,
    STAFF_ROLE_RU,
    STATUS_ICON,
    STATUS_SHORT,
    StaffRole,
)
from fxcore.logging import get_logger
from fxcore.models.deal import Deal
from fxcore.repositories import staff as staff_repo
from services.bot import cards, notify

log = get_logger("bot.escalate")


def _text(deal: Deal, title: str, client_url: str | None) -> str:
    """Що саме бачить той, кого покликали.

    Достатньо, щоб зрозуміти справу не відкриваючи нічого: хто клієнт,
    скільки грошей, чому покликали й хто покликав. Решта — за посиланням.
    """
    who = (deal.requisites or {}).get("_support_name") or "—"
    amount = cards.short_amount(deal)

    lines = [
        f"{STATUS_ICON[deal.status]} <b>{STATUS_SHORT[deal.status]}</b>"
        f" · {deal.public_no}",
        f"{title} · {amount}" if amount else title,
    ]
    if deal.hold_reason:
        lines.append(f"<i>{deal.hold_reason[:200]}</i>")
    lines.append(f"<i>позвал: {who}</i>")
    if client_url:
        lines.append(f'<a href="{client_url}">↗ перейти в чат клиента</a>')
    return "\n".join(lines)


async def to_operator(bot: Bot, session: AsyncSession, deal: Deal,
                      title: str, by: str,
                      client_url: str | None = None, *,
                      edited: bool = False,
                      new_files: list[dict] | None = None) -> int:
    """Сказати операторам, що їм передали заявку.

    Доки працювали групові дошки, передача була видима сама собою: у
    операторів з'являлась картка. Дошки вимкнули — і передача стала
    беззвучною. Сапорт писав завдання й вважав, що передав; оператор про
    це не дізнавався, поки не відкриє список і не здогадається туди
    подивитись.

    Кличемо всіх операторів, а не одного: хто вільний, той і візьме.
    """
    from services.bot import files

    amount = cards.short_amount(deal)
    # Задачу міняють скільки завгодно разів — і оператор має бачити, що
    # це нова версія, а не дубль старої.
    head = "✏️ <b>Задачу изменили</b>" if edited else "📝 <b>Задача оператору</b>"
    text = (f"{head} · {deal.public_no}\n"
            f"{title}{f' · {amount}' if amount else ''}\n"
            f"{deal.operator_task_text[:300]}\n"
            f"<i>передал: {by}</i>")
    if client_url:
        text += f'\n<a href="{client_url}"><b>ПЕРЕЙТИ В ЧАТ КЛИЕНТА</b></a>'
    markup = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Открыть заявку",
                             callback_data=f"d:o:{deal.id}")]])

    # Файл, який сапорт приклав до задачі. Йде окремим повідомленням і
    # ПІСЛЯ тексту: Telegram не дає прикріпити кнопку до документа так,
    # щоб вона лишилась під самим текстом задачі, а розривати «що робити»
    # і «відкрити заявку» гірше, ніж додати ще одне повідомлення.
    # Які файли слати: при першій передачі — усі файли задачі, при зміні
    # — лише щойно додані (решту оператор уже отримав).
    # Разом із задачею — інвойс клієнта, якщо він уже є (Прием БН):
    # платити клієнт буде саме за ним, і оператор має його бачити.
    attached = ((files.all_of(deal, files.TASK)
                 + files.all_of(deal, files.INVOICE)) if new_files is None
                else new_files)

    sent = 0
    # Усім, хто зараз працює оператором — і тим, хто дивиться очима
    # оператора (view_as). За самою роллю в базі адміністратор у режимі
    # оператора задачі не отримував.
    for person in await staff_repo.acting_as(session, StaffRole.OPERATOR):
        # Людині, яка ще жодного разу не відкривала бота, Telegram
        # написати не дасть — це не помилка, просто нікуди.
        if person.list_msg_id is None:
            continue
        if await notify.send(bot, person.tg_user_id, text, markup, deal.public_no):
            sent += 1
            for one in attached:
                # Посилання в чат клієнта повторюємо в підписі файлу:
                # файл стоїть у стрічці нижче за текст задачі, і саме він
                # перед очима, коли оператор вирішує йти в чат.
                caption = files.caption(deal, one, head="к задаче")
                if client_url:
                    caption += f'\n<a href="{client_url}">ПЕРЕЙТИ В ЧАТ КЛИЕНТА</a>'
                await files.send(bot, person.tg_user_id, one, caption)

    if not sent:
        # Мовчати тут не можна: сапорт натиснув «передать» і вважає, що
        # передав, а не дійшло нікому.
        log.warning("handover.nobody", deal=deal.public_no,
                    hint="нет операторов, открывших бота: проверьте /fx_team")
    log.info("handover.sent", deal=deal.public_no, delivered=sent)
    return sent


async def file_to_board(bot: Bot, session: AsyncSession, deal: Deal,
                        new_files: list[dict] | None = None) -> bool:
    """Файли задачі — на дошку операторів, відповіддю на картку заявки."""
    from services.bot import files

    sent = False
    for one in (files.all_of(deal, files.TASK) if new_files is None
                else new_files):
        if await files.to_board(bot, session, deal, one,
                                files.caption(deal, one, head="к задаче")):
            sent = True
    if sent:
        log.info("handover.file_to_board", deal=deal.public_no)
    return sent


async def maybe(bot: Bot, session: AsyncSession, deal: Deal, title: str,
                client_url: str | None) -> None:
    """Покликати, якщо стан цього вимагає і ще не кликали."""
    role = ESCALATE_TO.get(deal.status)
    if role is None or deal.escalated_at is not None:
        return

    people = await staff_repo.with_role(session, role)
    if not people:
        # Роль є, людей у ній немає. Мовчати тут не можна: сапорт
        # натиснув «Проблема» і вважає, що покликав, а не покликав ніхто.
        # Тому кажемо це вголос у лозі й позначаємо задачу як оброблену —
        # інакше кожна перемальовка картки писала б той самий рядок.
        deal.escalated_at = datetime.now(timezone.utc)
        log.warning("escalate.nobody", deal=deal.public_no,
                    status=deal.status.value, role=role.value,
                    hint=f"нет ни одного, кто был бы {STAFF_ROLE_RU[role]}: /fx_grant")
        return

    text = _text(deal, title, client_url)
    sent = 0
    for person in people:
        if await notify.send(bot, person.tg_user_id, text, None, deal.public_no):
            sent += 1

    if sent:
        deal.escalated_at = datetime.now(timezone.utc)
    log.info("escalate.sent", deal=deal.public_no, status=deal.status.value,
             role=role.value, people=len(people), delivered=sent)
