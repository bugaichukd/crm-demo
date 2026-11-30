"""Кроки операції: одна кнопка, один хід, і хід передається вголос.

Навіщо. Раніше оператор бачив п'ять кнопок на всі випадки й сам
вирішував, на якому він кроці. А між його діями заявка висіла, і
домовлялись про неї в чаті повз бота: «реквізити дав», «гроші зайшли»,
«кидай куди виплачувати». Бот про це не знав, тому не міг ні показати
стан, ні покликати потрібну людину.

Тепер кожен крок, який передає хід іншому, сам його й кличе. Це головне
в цьому модулі — не кнопки, а те, що між кроками більше немає тиші.

Описаний поки один тип операції, «Прийом БН». Решта працює як раніше.
"""

from __future__ import annotations

from aiogram import Bot, F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from sqlalchemy.ext.asyncio import AsyncSession

import re
from decimal import Decimal, InvalidOperation

from fxcore import flow, oprecord
from fxcore.enums import ChatRole, StaffRole
from fxcore.logging import get_logger
from fxcore.models.chat import TgChat
from fxcore.repositories import deal as deal_repo
from fxcore.repositories import saved_text as texts_repo
from fxcore.repositories import staff as staff_repo
from services.bot import boards, client_say, files, notify
from services.bot.handlers import proof

log = get_logger("bot.opflow")

router = Router(name="opflow")

# Повідомлення цей роутер бере лише з груп: у приватному діалозі ті самі
# кроки роздає private.on_text, і два входи в одну дію ми вже проходили.
# Натискань це не стосується — картка саппорта живе саме в приваті.
router.message.filter(F.chat.type.in_({"group", "supergroup"}))

# Стани, у яких бот чекає тексту саме для кроку операції.
PAYIN_NEW = "op_payin"       # оператор вписує наші реквізити
PAYIN_LABEL = "op_payin_name"  # і дає їм назву, щоб зберегти
CLIENT_REQ = "op_creq"       # саппорт вписує реквізити клієнта
MONEY = "op_money"           # оператор вписує суму, яка зайшла


def _money(value) -> str:
    """Сума без зайвих нулів: 3565.0000 → «3 565», 1500.50 → «1 500,50».

    Чотири нулі після коми в «Ожидаем 3565.0000» — не дрібниця: людина
    читає це як технічний вивід і перестає довіряти числу поруч.
    """
    from decimal import Decimal
    v = Decimal(value or 0).normalize()
    whole, _, cents = f"{v:.2f}".partition(".")
    out = f"{int(whole):,}".replace(",", " ")
    return out if cents == "00" else f"{out},{cents}"


def _plain_amount(text: str) -> Decimal | None:
    """Лише число («5000», «5 000,50», «5000 +»). Інакше None."""
    raw = (text or "").strip().rstrip("+").strip().replace(" ", "").replace(",", ".")
    try:
        v = Decimal(raw)
    except InvalidOperation:
        return None
    return v if v > 0 else None


async def consume(bot: Bot, message: Message, state) -> None:
    """Прибрати питання й відповідь на нього.

    Робимо це одразу, щойно відповідь прийнято, а не після завершення
    кроку. Різниця видима: після реквізитів бот ставить ще одне
    питання — чи запамʼятати, — і якби прибирання чекало кінця кроку, у
    чаті висіли б обидва питання й відповідь між ними.

    Відповідь прибираємо теж. Вона не доказ: реквізити вже лежать на
    картці окремим блоком, а в групі зайвий рядок просто відсуває
    картку вгору. Підтвердження оплати — інша річ, і воно лишається.
    """
    if state is not None and state.prompt_msg_id:
        await notify.delete(bot, message.chat.id, state.prompt_msg_id)
    await notify.delete(bot, message.chat.id, message.message_id)


async def _call(bot: Bot, session: AsyncSession, role: StaffRole,
                text: str, skip: int | None = None) -> None:
    """Покликати тих, чий тепер хід.

    Кличемо всіх із роллю, а не когось одного: хто вільний, той і
    візьме. Мовчазна передача ходу — рівно те, через що заявки стояли
    по пів дня.
    """
    for person in await staff_repo.acting_as(session, role):
        # Того, хто щойно зробив крок, не кличемо: про свій наступний
        # хід він знає, а повідомлення самому собі — сміття в чаті.
        if person.tg_user_id == skip:
            continue
        if person.list_msg_id is None:
            # Людині, яка жодного разу не відкривала бота, Telegram
            # написати не дасть. Це не помилка, просто нікуди.
            continue
        try:
            await bot.send_message(person.tg_user_id, text)
        except Exception as exc:  # noqa: BLE001
            log.error("opflow.call_failed", to=person.tg_user_id,
                      error=str(exc))


async def operator_result(bot: Bot, session: AsyncSession, deal, *,
                          kind: str, by: str, uid: int | None,
                          reason: str | None = None) -> None:
    """Простий режим: оператор «Выполнена» / «Провалена».

    Заявку не закриваємо — остаточно вирішує сапорт (28.10, просив
    замовник). Оператор віддає її назад, його картка в групі згортається,
    сапорт отримує сповіщення.
    """
    from datetime import datetime, timezone

    from services.bot import cards

    deal.requisites = {**(deal.requisites or {}), cards.OP_RESULT: {
        "kind": kind, "by": by[:60], "reason": (reason or "")[:300] or None,
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}}
    note = {"done": "✅ Оператор выполнил",
            "back": "↩️ Оператор вернул задачу саппорту"}.get(
        kind, "❌ Оператор не выполнил задачу" + (f": {reason}" if reason else ""))
    await deal_repo.add_comment(session, deal.id, note[:2000],
                                author_name=by, board="OPERATOR")
    await deal_repo.hand_back(session, deal, actor_name=by)
    await session.commit()
    await session.refresh(deal)
    await boards.sync(bot, session, deal)
    await session.commit()
    await tell_support(
        bot, session, deal,
        {"done": f"✅ Оператор {by} выполнил. Проверьте и закройте заявку.",
         "back": f"↩️ Оператор {by} вернул задачу. Решите, что дальше."}.get(
            kind, f"❌ Оператор {by} не выполнил задачу"
            + (f": {reason}" if reason else "") + ". Решите, что дальше."),
        skip=uid)
    log.info("opflow.operator_result", deal=deal.public_no, kind=kind, by=by)


@router.callback_query(F.data.startswith("opb:"))
async def on_operator_back(query: CallbackQuery, session: AsyncSession,
                           bot: Bot) -> None:
    """«↩️ Вернуть саппорту» під карткою в групі операторів."""
    from fxcore.enums import DealStatus

    deal = await deal_repo.get_by_id(session, int(query.data[len("opb:"):]))
    if deal is None or deal.status in DealStatus.terminal():
        await query.answer("Заявка уже закрыта", show_alert=True)
        return
    staff = await staff_repo.get(session, query.from_user.id)
    await operator_result(
        bot, session, deal, kind="back",
        by=(staff.name if staff else None) or query.from_user.full_name,
        uid=query.from_user.id)
    await query.answer("Вернули саппорту")


async def tell_support(bot: Bot, session: AsyncSession, deal, what: str,
                       skip: int | None = None,
                       file: dict | None = None) -> None:
    """Сказати сапорту, що в картці щось змінилось (див. tell_role)."""
    await tell_role(bot, session, deal, StaffRole.SUPPORT, what,
                    skip=skip, file=file)


async def tell_operator(bot: Bot, session: AsyncSession, deal, what: str,
                        skip: int | None = None) -> None:
    """Сказати оператору, що сапорт щось зробив по його заявці.

    Лише якщо оператор у заявці вже є (вона в нього або він по ній щось
    робив). Інакше кожен рух сапорта по десятку ще не переданих заявок
    дзвонив би всім операторам одразу.
    """
    data = deal.requisites or {}
    if not (deal.at_operator or data.get("_operator_uid")):
        return
    await tell_role(bot, session, deal, StaffRole.OPERATOR, what, skip=skip)


async def tell_role(bot: Bot, session: AsyncSession, deal, role: StaffRole,
                    what: str, skip: int | None = None,
                    file: dict | None = None) -> None:
    """Сповіщення людині протилежної ролі в особистий чат із ботом.

    Картка там оновлюється тихо: оператор видав реквізити, а сапорт, який
    має переслати їх клієнту, про це не знає, поки сам не відкриє картку.
    І навпаки. Тому той, хто веде заявку з іншого боку, отримує короткий
    рядок із кнопкою «Открыть заявку».

    Кому: людині цієї ролі, що веде заявку; якщо такої не записано —
    усім із цією роллю. По одній заявці в людини висить ОДНЕ сповіщення:
    нове замінює попереднє, інакше за день їх набирається стос.
    """
    chat = await boards._client_chat(session, deal)
    step = flow.current(deal)
    text = (f"🔔 <b>{deal.public_no}</b> · {chat.title if chat else '—'}\n"
            f"{what}"
            + (f"\n<i>Сейчас: {step.title.lower()}.</i>" if step else ""))
    markup = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Открыть заявку",
                             callback_data=f"d:o:{deal.id}")]])

    side = "_support_uid" if role is StaffRole.SUPPORT else "_operator_uid"
    people = []
    uid = (deal.requisites or {}).get(side)
    if uid:
        person = await staff_repo.get(session, int(uid))
        if person is not None and person.list_msg_id is not None:
            people = [person]
    if not people:
        people = [p for p in await staff_repo.acting_as(session, role)
                  if p.list_msg_id is not None]
    notes = {}
    for person in people:
        if person.tg_user_id == skip:
            continue
        key = f"_note_{person.tg_user_id}"
        try:
            sent = await bot.send_message(person.tg_user_id, text,
                                          reply_markup=markup)
        except Exception as exc:  # noqa: BLE001
            log.error("opflow.tell_failed", to=person.tg_user_id,
                      role=role.value, error=str(exc))
            continue
        if (old := (deal.requisites or {}).get(key)):
            await notify.delete(bot, person.tg_user_id, int(old))
        notes[key] = sent.message_id
        if file is not None:
            from services.bot import files
            await files.send(bot, person.tg_user_id, file,
                             files.caption(deal, file, head="к заявке"))
    if notes:
        deal.requisites = {**(deal.requisites or {}), **notes}
        await session.commit()


def plus_sum(deal, body: str) -> bool:
    """«+ 9900» на кроці «USDT зашли» без питання суми — це «зайшли», а не
    оплата інвойсу (її пишуть без плюса)."""
    now = flow.current(deal)
    return (now is not None and now.asks != "money"
            and now.code in ("await_usdt", "await_pion")
            and (body or "").lstrip().startswith("+")
            and bool(_PLAIN_SUM.match(body or "")))


def _paid_total(deal):
    from fxcore import opmath
    return opmath.total((deal.requisites or {}).get("_payments"))


async def _claim(session: AsyncSession, deal, by: int | None, mover) -> None:
    """Перша дія людини по заявці: «В работе» й ім'я на картці — самі.

    Доти «Новая → В работе» була окремою кнопкою «Взять в работу», хоча
    перший же крок (тариф, реквізити) і означає, що заявку взяли. А
    оператор лишався «имя пока не известно», доки не натисне етап.
    """
    from fxcore.enums import DealStatus

    if not by or mover not in (StaffRole.SUPPORT, StaffRole.OPERATOR):
        return
    staff = await staff_repo.get(session, by)
    name = (staff.name if staff else None) or "—"
    board = "OPERATOR" if mover is StaffRole.OPERATOR else "SUPPORT"
    if deal.status is DealStatus.NEW:
        # set_stage сам запише ім'я й id того, хто взяв.
        await deal_repo.set_stage(session, deal.id, DealStatus.IN_PROGRESS,
                                  actor_name=name, board=board, actor_uid=by,
                                  force=True)
        return
    side = "_operator" if board == "OPERATOR" else "_support"
    if not (deal.requisites or {}).get(f"{side}_name"):
        deal.requisites = {**(deal.requisites or {}),
                           f"{side}_name": name, f"{side}_uid": by}


async def auto_close(bot: Bot, session: AsyncSession, deal, *,
                     by: int | None, mover) -> bool:
    """Усі кроки пройдено й боргу немає — заявка «Выполнена» сама.

    Доти після останнього кроку заявку треба було закривати руками через
    «Статус заявки», і вона висіла у списку «в роботі» з усім зробленим.
    З боргом не закриваємо: заявка лишається, доки решта не прийде.
    """
    from fxcore.enums import DealStatus

    if (not flow.done(deal) or oprecord.debt(deal) is not None
            or deal.status in DealStatus.terminal()):
        return False
    staff = await staff_repo.get(session, by) if by else None
    board = "OPERATOR" if mover is StaffRole.OPERATOR else "SUPPORT"
    closed, refusal = await deal_repo.set_stage(
        session, deal.id, DealStatus.DONE,
        actor_name=(staff.name if staff else None) or "бот",
        board=board, actor_uid=by, force=True)
    if closed is None:
        log.warning("opflow.auto_close_refused", deal=deal.public_no,
                    reason=refusal)
        return False
    await deal_repo.add_comment(
        session, deal.id, "✅ Все шаги пройдены, заявка выполнена",
        author_name="бот", board=board)
    await session.commit()
    await session.refresh(deal)
    await boards.sync(bot, session, deal)
    await session.commit()
    if mover is not StaffRole.SUPPORT:
        await tell_support(bot, session, deal,
                           "✅ Все шаги пройдены, заявка выполнена", skip=by)
    log.info("opflow.auto_closed", deal=deal.public_no)
    return True


async def _move(bot: Bot, session: AsyncSession, deal, title: str,
                by: int | None = None) -> None:
    """Перейти на наступний крок, оновити картки й покликати наступного.

    Повтор кроку сюди теж приходить — і саме тут його відрізняємо.
    Видати другі реквізити чи записати ще одне зарахування означає
    додати запис, а не посунути операцію: позначка кроку має й далі
    відповідати на питання «чого зараз чекають».
    """
    # Хто зробив крок. Якщо оператор — сапорт має про це знати, навіть
    # коли наступний хід знову за оператором: реквізити, зарахування,
    # записи оператора сапорт пересилає клієнту.
    mover = await staff_repo.acting_of(session, by) if by else None
    await _claim(session, deal, by, mover)

    data = deal.requisites or {}
    if data.get("_repeat"):
        deal.requisites = {k: v for k, v in data.items() if k != "_repeat"}
        deal.revision += 1
        await session.commit()
        await session.refresh(deal)
        await boards.sync(bot, session, deal)
        await session.commit()
        if mover is not StaffRole.SUPPORT:
            await tell_support(bot, session, deal, title, skip=by)
        else:
            await tell_operator(bot, session, deal,
                                f"Саппорт отметил: {title}", skip=by)
        return

    was = flow.current(deal)
    nxt = flow.advance(deal)
    # Що вже зробили заздалегідь, проходимо: реквізити клієнта сапорт міг
    # дати, поки гроші йшли; гроші оператор міг записати до інвойсу.
    while nxt is not None and (
            (nxt.code == "client_req"
             and oprecord.rows(deal, oprecord.CLIENT_REQ))
            or (nxt.asks == "money" and oprecord.expected(deal) is not None
                and oprecord.credited(deal) >= oprecord.expected(deal))
            # Пополнение Payoneer: усі інвойси оплатили ще до USDT.
            or (nxt.code == "pay" and deal.to_amount
                and _paid_total(deal) >= deal.to_amount)):
        nxt = flow.advance(deal)
    deal.revision += 1
    await session.commit()
    await session.refresh(deal)
    had_operator = deal.at_operator
    await boards.sync(bot, session, deal)
    await session.commit()
    # boards.sync щойно сам передав заявку оператору (auto_hand) — оператор
    # уже отримав «📝 Задача оператору», другий виклик нижче був би дублем.
    handed = not had_operator and deal.at_operator

    # Спільний крок оператора закрив сапорт («✅ Деньги зашли» тощо).
    # Оператор має знати, що це вже відмічено, — інакше натисне вдруге
    # або чекатиме того, що вже сталося. Коли наступний хід його, його
    # і так покличе _call нижче.
    if (mover is StaffRole.SUPPORT and was is not None and was.shared
            and was.actor is StaffRole.OPERATOR
            and (nxt is None or nxt.actor is not StaffRole.OPERATOR)):
        await _ping(bot, session, deal, StaffRole.OPERATOR,
                    f"Саппорт отметил: {title}")

    # І навпаки: сапорт зробив крок, а оператор, який веде заявку, має
    # про це знати, навіть якщо наступний хід не його.
    if mover is StaffRole.SUPPORT and (nxt is None
                                       or nxt.actor is not StaffRole.OPERATOR):
        await tell_operator(bot, session, deal, f"Саппорт отметил: {title}",
                            skip=by)

    if mover is not StaffRole.SUPPORT and (nxt is None
                                           or nxt.actor is not StaffRole.SUPPORT):
        # Наступний хід не сапорта (його покличе _call нижче) — але
        # дізнатись про зміну він однаково має.
        await tell_support(bot, session, deal, title, skip=by)

    if nxt is None:
        # Усі кроки пройдено — заявка закривається сама, якщо боргу немає.
        await auto_close(bot, session, deal, by=by, mover=mover)
        return
    if handed and nxt.actor is StaffRole.OPERATOR:
        return
    await _call(bot, session, nxt.actor or StaffRole.SUPPORT,
                f"🔸 <b>{deal.public_no}</b> · {title}\n"
                f"<i>Дальше: {nxt.title.lower()}.</i>\n"
                f"Открыть: /fx_find {deal.public_no}", skip=by)


def _payin_keyboard(deal_id: int, saved) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(text=f"💳 {t.label[:36]}",
                                  callback_data=f"pin:{deal_id}:{t.id}")]
            for t in saved]
    rows.append([InlineKeyboardButton(text="✍️ Ввести реквизиты вручную",
                                      callback_data=f"pin:{deal_id}:new")])
    rows.append([InlineKeyboardButton(text="Отмена",
                                      callback_data="d:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data.startswith("step:"))
async def on_step(query: CallbackQuery, session: AsyncSession,
                  bot: Bot) -> None:
    """Натиснули кнопку поточного кроку."""
    deal = await deal_repo.get_by_id(session, int(query.data.split(":")[1]))
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return

    step = flow.current(deal)
    if step is None:
        await query.answer("У этой заявки нет шагов операции",
                           show_alert=True)
        return

    role = await staff_repo.role_of(session, query.from_user.id)
    if not flow.may_press(step, role):
        # Чужий крок. Відмовляємо не тому, що не довіряємо, а тому що
        # інакше в журналі буде написано, що дію зробив не той, хто її
        # зробив насправді.
        await query.answer(f"Этот шаг делает {step.waiting}.",
                           show_alert=True)
        return

    if (deal.operation_type.value == "IN_PAYPAL" and step.code == "payout"
            and not oprecord.rows(deal, oprecord.CLIENT_REQ)):
        # Картка могла бути намальована ще старою версією, з «Отправлено» —
        # перемальовуємо, щоб кнопка «Вписать кошелёк» з'явилась одразу.
        await boards.sync(bot, session, deal)
        await session.commit()
        await query.answer("Сначала нужен кошелёк клиента для выплаты USDT: "
                           "нажмите «💳 Вписать кошелёк клиента» или пусть "
                           "клиент пришлёт его в чат.", show_alert=True)
        return

    if step.asks:
        await _start_ask(query, session, bot, deal, step)
        return

    # Крок без питання — просто відзначаємо й передаємо хід.
    await _move(bot, session, deal, step.button, by=query.from_user.id)
    await query.answer("Готово")
    log.info("opflow.step", deal=deal.public_no, step=step.code,
             by=query.from_user.full_name)


async def plus(bot: Bot, session: AsyncSession, deal, staff) -> str:
    """«+» на заявку — «отримано». Повертає текст для короткого рядка.

    Закриває поточний крок, якщо він про отримання: гроші зашли (тоді
    дописує залишок суми, як кнопка «✅ Вся сумма»), інвойс прийшов,
    готівку забрали, клієнт підтвердив. На інших кроках «+» нічого не
    робить і пояснює чому — щоб «+» під «Выплачено» не став виплатою.
    """
    if oprecord.debt(deal) is not None:
        # Висить борг — «+» означає, що прийшов залишок.
        return await pay_debt(bot, session, deal, who=staff.name or "—",
                              uid=staff.tg_user_id, acting=staff.acting)
    step = flow.current(deal)
    if step is None:
        return f"{deal.public_no}: у этой заявки нет шагов, поэтому «+» отмечать нечего."
    if step.code not in oprecord.RECEIVED_STEPS:
        return (f"{deal.public_no} сейчас ждёт другого: "
                f"{step.title[:1].lower() + step.title[1:]}. "
                f"«+» отмечает только «получили».")
    if not flow.may_press(step, staff.role):
        return f"Этот шаг отмечает {step.waiting}."

    who = staff.name or "—"
    board = "OPERATOR" if staff.acting is StaffRole.OPERATOR else "SUPPORT"
    if step.asks == "money":
        want = oprecord.expected(deal)
        left = None if want is None else want - oprecord.credited(deal)
        if left is not None and left > 0:
            oprecord.add(deal, oprecord.CREDITS, str(left), who)
            await deal_repo.add_comment(
                session, deal.id, f"Зашло {_money(left)}, это вся сумма (+)",
                author_name=who, board=board)
            await client_say.say(bot, session, deal,
                                 client_say.money_text(deal, left),
                                 what="получили", note=False, by=who,
                                 actor_chat=staff.tg_user_id)
        title = f"Деньги зашли: {_money(oprecord.credited(deal))}"
    else:
        await deal_repo.add_comment(session, deal.id, f"{step.button} (+)",
                                    author_name=who, board=board)
        title = step.button
    deal.requisites = {k: v for k, v in (deal.requisites or {}).items()
                       if k != "_repeat"}
    await _move(bot, session, deal, title, by=staff.tg_user_id)
    log.info("opflow.plus", deal=deal.public_no, step=step.code, by=who)
    return f"✅ {deal.public_no}: {title}"


async def pay_debt(bot: Bot, session: AsyncSession, deal, *, who: str,
                   uid: int | None, acting, amount: Decimal | None = None) -> str:
    """Клієнт доплатив борг. amount=None — прийшов увесь залишок.

    Пише клієнту «Получили остаток …» (або «Получили … из …», якщо
    доплата знову не вся), а другій стороні — коротке сповіщення.
    """
    owed = oprecord.debt(deal)
    if owed is None:
        return f"{deal.public_no}: долга нет."
    part = owed if amount is None or amount >= owed else amount
    oprecord.add(deal, oprecord.CREDITS, str(part), who)
    left = oprecord.debt(deal)
    if left is None:
        deal.requisites = {k: v for k, v in (deal.requisites or {}).items()
                           if k != oprecord.DEBT}
        said = f"Пришёл остаток {_money(part)}, долг закрыт"
        text = client_say.money_text(deal, part, rest=True)
    else:
        said = f"Пришло {_money(part)}, долг ещё {_money(left)}"
        text = client_say.money_text(deal, part)
    await deal_repo.add_comment(session, deal.id, f"💰 {said}",
                                author_name=who, board="OPERATOR")
    await client_say.say(bot, session, deal, text, what="получили", note=False, by=who,
                         actor_chat=uid)
    deal.revision += 1
    await session.commit()
    await session.refresh(deal)
    await boards.sync(bot, session, deal)
    await session.commit()
    if acting is StaffRole.OPERATOR:
        await tell_support(bot, session, deal, f"💰 {said}", skip=uid)
    else:
        await _ping(bot, session, deal, StaffRole.OPERATOR, f"{who}: {said}")
    if left is None:
        # Борг закрито, а кроки вже пройдено — тепер заявку можна закрити.
        await auto_close(bot, session, deal, by=uid, mover=acting)
    log.info("opflow.debt_paid", deal=deal.public_no, part=str(part),
             left=str(left) if left else "0", by=who)
    return f"✅ {deal.public_no}: {said}"


@router.callback_query(F.data.startswith("debt:"))
async def on_debt(query: CallbackQuery, session: AsyncSession,
                  bot: Bot) -> None:
    """«💸 Отправлено в долг»: виплачуємо, не дочекавшись усієї суми."""
    deal = await deal_repo.get_by_id(session, int(query.data.split(":")[1]))
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return
    step = flow.current(deal)
    role = await staff_repo.role_of(session, query.from_user.id)
    # Одним натисканням — і на кроці грошей, і на кроці виплати. Доти
    # треба було «➡️ Выплачивать в долг», а потім ще «💸 Выплачено в
    # долг»: дві кнопки на одну дію.
    if step is None or not (step.code in flow.PAYOUT_STEPS
                            or step.asks == "money"):
        await query.answer("Выплатить в долг можно, пока ждём деньги, "
                           "или на шаге выплаты.", show_alert=True)
        return
    if role not in (StaffRole.OPERATOR, StaffRole.ADMIN):
        await query.answer("Выплату делает оператор.", show_alert=True)
        return
    want = oprecord.expected(deal)
    if want is None or oprecord.credited(deal) >= want:
        await query.answer("Долга нет: вся сумма уже зашла.", show_alert=True)
        return
    codes = [s.code for s in flow.steps(deal)]
    if ("client_req" in codes[codes.index(step.code):]
            and not oprecord.rows(deal, oprecord.CLIENT_REQ)):
        # Платити нема куди: спершу реквізити клієнта.
        await query.answer(
            "Сначала нужны реквизиты клиента для выплаты. Саппорт видит на "
            "карточке кнопку «💳 Вписать реквизиты клиента». Как только они "
            "появятся, нажмите «💸 Выплачено в долг» ещё раз.",
            show_alert=True)
        return
    state = await staff_repo.get_state(session, query.from_user.id)
    if state is not None and state.kind == MONEY:
        await consume(bot, query.message, state)
        await staff_repo.clear_state(session, query.from_user.id)
    # Пропускаємо крок грошей і реквізитів (вони вже є) — до виплати;
    # саму виплату закриє _move нижче.
    while (now := flow.current(deal)) is not None \
            and now.code not in flow.PAYOUT_STEPS \
            and (now.asks == "money" or now.code == "client_req"):
        flow.advance(deal)

    deal.requisites = {**{k: v for k, v in (deal.requisites or {}).items()
                          if k != "_repeat"}, oprecord.DEBT: True}
    owed = oprecord.debt(deal)
    cur = f" {deal.from_currency}" if deal.from_currency else ""
    who = query.from_user.full_name
    await deal_repo.add_comment(
        session, deal.id, f"💸 Выплачено в долг · долг клиента {_money(owed)}{cur}",
        author_name=who, board="OPERATOR")
    await _move(bot, session, deal,
                f"💸 Выплачено в долг: долг клиента {_money(owed)}{cur}",
                by=query.from_user.id)
    await query.answer("Отмечено: выплачено в долг")
    log.info("opflow.debt", deal=deal.public_no, owed=str(owed), by=who)


@router.callback_query(F.data.startswith("rest:"))
async def on_rest(query: CallbackQuery, session: AsyncSession,
                  bot: Bot) -> None:
    """«➕ Пришёл остаток» — борг закрито."""
    deal = await deal_repo.get_by_id(session, int(query.data.split(":")[1]))
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return
    role = await staff_repo.role_of(session, query.from_user.id)
    if role not in (StaffRole.SUPPORT, StaffRole.OPERATOR, StaffRole.ADMIN):
        await query.answer("Отмечает саппорт или оператор.", show_alert=True)
        return
    said = await pay_debt(bot, session, deal, who=query.from_user.full_name,
                          uid=query.from_user.id,
                          acting=await staff_repo.acting_of(session, query.from_user.id))
    await query.answer(said[:190])


@router.callback_query(F.data.startswith("ecreq:"))
async def on_early_client_req(query: CallbackQuery, session: AsyncSession,
                              bot: Bot) -> None:
    """Сапорт дає реквізити клієнта для виплати, поки гроші ще йдуть."""
    deal = await deal_repo.get_by_id(session, int(query.data.split(":")[1]))
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return
    ask = await query.message.reply(
        f"💳 <b>{deal.public_no}</b> · реквизиты клиента для выплаты\n"
        f"<i>Пришлите одним сообщением, куда выплачивать клиенту: кошелёк, "
        f"карта или счёт. Бот напечатает их на карточке слово в слово. "
        f"Оператор увидит их сразу, а когда деньги зайдут, этот шаг уже "
        f"будет выполнен.</i>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="Отмена", callback_data="d:cancel")]]))
    await staff_repo.set_state(session, query.from_user.id, CLIENT_REQ,
                               deal_id=deal.id,
                               prompt_msg_id=ask.message_id if ask else None)
    await session.commit()
    await query.answer()


@router.callback_query(F.data.startswith("cs:del:"))
async def on_unsay(query: CallbackQuery, session: AsyncSession,
                   bot: Bot) -> None:
    """«🗑 Удалить у клиента» — прибрати повідомлення бота з чату клієнта."""
    _, _, raw_id, raw_msg = query.data.split(":", 3)
    role = await staff_repo.role_of(session, query.from_user.id)
    if role not in (StaffRole.SUPPORT, StaffRole.OPERATOR, StaffRole.ADMIN):
        await query.answer("Удаляет саппорт или оператор.", show_alert=True)
        return
    deal = await deal_repo.get_by_id(session, int(raw_id))
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return
    ok = await client_say.unsay(bot, session, deal, int(raw_msg))
    who = query.from_user.full_name
    await deal_repo.add_comment(
        session, deal.id,
        "🗑 Сообщение клиенту удалено" if ok
        else "🗑 Не удалось удалить сообщение у клиента",
        author_name=who, board="OPERATOR")
    deal.revision += 1
    await session.commit()
    await session.refresh(deal)
    await boards.sync(bot, session, deal)
    await session.commit()
    if ok:
        try:
            await query.message.edit_text(
                (query.message.html_text or "") + f"\n\n🗑 <b>Удалено у клиента</b> · {who}",
                reply_markup=None)
        except Exception:  # noqa: BLE001
            pass
        await query.answer("Удалено у клиента")
    else:
        await query.answer("Не получилось удалить. Удалите сообщение в чате клиента "
                           "вручную.", show_alert=True)
    log.info("client_say.deleted", deal=deal.public_no, ok=ok, by=who)


@router.callback_query(F.data.startswith("ppd:"))
async def on_paypal_paid(query: CallbackQuery, session: AsyncSession,
                         bot: Bot) -> None:
    """PayPal: людина сама відмітила «плательщик оплатил».

    Те саме, що бот робить, коли клієнт пише «оплатил» відповіддю на
    посилання, — тільки руками: сапорт чи оператор, хто перший побачив.
    """
    import copy

    from services.bot import paypal_live

    _, raw_id, raw_i = query.data.split(":", 2)
    deal = await deal_repo.get_by_id(session, int(raw_id))
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return
    role = await staff_repo.role_of(session, query.from_user.id)
    if role not in (StaffRole.SUPPORT, StaffRole.OPERATOR, StaffRole.ADMIN):
        await query.answer("Отмечает саппорт или оператор.", show_alert=True)
        return

    payers = copy.deepcopy((deal.requisites or {}).get("_payers") or [])
    i = int(raw_i)
    if not (0 <= i < len(payers)) or payers[i].get("paid_msg") \
            or payers[i].get("got"):
        # Вже відмічено — ботом або другою людиною. Просто оновлюємо.
        await boards.sync(bot, session, deal)
        await session.commit()
        await query.answer("Уже отмечено")
        return

    staff = await staff_repo.get(session, query.from_user.id)
    who = (staff.name if staff else None) or query.from_user.full_name
    payers[i]["paid_msg"] = -1          # не повідомлення, а позначка руками
    payers[i]["paid_by"] = who
    paypal_live.apply(deal, payers)
    deal.revision += 1
    await session.commit()
    await session.refresh(deal)
    await boards.sync(bot, session, deal)
    await session.commit()

    what = f"{payers[i].get('name', '?')} оплатил"
    acting = await staff_repo.acting_of(session, query.from_user.id)
    if acting is StaffRole.OPERATOR:
        await tell_support(bot, session, deal, f"✅ {what}",
                           skip=query.from_user.id)
    else:
        await _ping(bot, session, deal, StaffRole.OPERATOR,
                    f"{who} отметил: {what}")
    await query.answer("Отмечено")
    log.info("paypal.paid_by_hand", deal=deal.public_no, payer=i, by=who)


@router.callback_query(F.data.startswith("ppg:"))
async def on_paypal_got(query: CallbackQuery, session: AsyncSession,
                        bot: Bot) -> None:
    """PayPal: «💰 … зашло» — уся заявлена платником сума надійшла.

    Інша сума — як і раніше, відповіддю в чаті клієнта на блок платника
    числом, яке зайшло («1450»).
    """
    import copy

    from fxcore import paypal
    from services.bot import paypal_live

    _, raw_id, raw_i = query.data.split(":", 2)
    deal = await deal_repo.get_by_id(session, int(raw_id))
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return
    role = await staff_repo.role_of(session, query.from_user.id)
    if role not in (StaffRole.SUPPORT, StaffRole.OPERATOR, StaffRole.ADMIN):
        await query.answer("Отмечает саппорт или оператор.", show_alert=True)
        return
    payers = copy.deepcopy((deal.requisites or {}).get("_payers") or [])
    i = int(raw_i)
    if not (0 <= i < len(payers)) or payers[i].get("got"):
        await boards.sync(bot, session, deal)
        await session.commit()
        await query.answer("Уже отмечено")
        return

    staff = await staff_repo.get(session, query.from_user.id)
    who = (staff.name if staff else None) or query.from_user.full_name
    payers[i]["got"] = payers[i]["amount"]
    payers[i]["got_msg"] = -1          # позначка руками, не повідомлення
    payers[i]["got_by"] = who
    payers[i]["state"] = ""
    before, after = paypal_live.apply(deal, payers)
    deal.revision += 1
    await session.commit()
    await session.refresh(deal)
    await boards.sync(bot, session, deal)
    await session.commit()

    what = (f"{payers[i].get('name', '?')}: зашло "
            f"{paypal.fmt(paypal.money(payers[i]['amount']))} $")
    if after == "payout" and before != "payout":
        await _call(bot, session, StaffRole.OPERATOR,
                    f"💸 <b>{deal.public_no}</b> · PayPal: можно выплачивать "
                    f"{paypal.fmt(deal.to_amount)} USDT\n"
                    f"Открыть: /fx_find {deal.public_no}")
    acting = await staff_repo.acting_of(session, query.from_user.id)
    if acting is StaffRole.OPERATOR:
        await tell_support(bot, session, deal, f"💰 {what}",
                           skip=query.from_user.id)
    else:
        await _ping(bot, session, deal, StaffRole.OPERATOR, f"{who}: {what}")
    await query.answer("Отмечено")
    log.info("paypal.got_by_hand", deal=deal.public_no, payer=i, by=who)


@router.callback_query(F.data.startswith("pin:"))
async def on_payin_pick(query: CallbackQuery, session: AsyncSession,
                        bot: Bot) -> None:
    """Обрали збережені реквізити або попросили вписати нові."""
    _, raw_id, choice = query.data.split(":", 2)
    deal = await deal_repo.get_by_id(session, int(raw_id))
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return

    await notify.delete(bot, query.message.chat.id, query.message.message_id)

    if choice == "new":
        ask = await query.message.answer(
            "📨 <b>Реквизиты для зачисления</b>\n"
            "<i>Пришлите их одним сообщением, ровно теми строками, "
            "которыми они должны уйти клиенту. Бот ничего не меняет и не "
            "сокращает.\n\n"
            "Потом предложит запомнить: в следующий раз они будут "
            "кнопкой.</i>",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="Отмена",
                                     callback_data="d:cancel")]]))
        await staff_repo.set_state(
            session, query.from_user.id, PAYIN_NEW, deal_id=deal.id,
            prompt_msg_id=ask.message_id if ask else None)
        await session.commit()
        await query.answer()
        return

    saved = await texts_repo.get(session, int(choice))
    if saved is None:
        await query.answer("Этих реквизитов больше нет в списке",
                           show_alert=True)
        return

    await texts_repo.touch(session, saved.id)
    await preview(bot, session, deal, query.message.chat.id, client_say.PAYIN,
                  saved.body)
    await query.answer(saved.label)


async def _save_payin(bot: Bot, session: AsyncSession, deal, body: str,
                      user) -> None:
    """Реквізити — клієнту в чат, на картку — позначкою.

    Доти реквізити лягали в коментар, і сапорт пересилав їх клієнту
    руками. Тепер бот пише клієнту сам; у коментарях вони не
    дублюються — лише блок «Отправлено клиенту» на картці.
    """
    who = user.full_name if user else "—"
    oprecord.add(deal, oprecord.PAYIN, body, who)
    sent = await client_say.say(bot, session, deal,
                                client_say.text_for(client_say.PAYIN, body),
                                what="реквизиты", by=who,
                                actor_chat=user.id if user else None)
    if sent:
        title = "📨 Реквизиты отправлены клиенту"
    else:
        # Чату клієнта немає або бот не зміг написати — як раніше:
        # коментарем, і сапорт перешле сам.
        await deal_repo.add_comment(
            session, deal.id, f"Реквизиты для зачисления:\n{body.strip()}",
            author_name=who, board="OPERATOR")
        title = "Реквизиты выданы, но бот не смог отправить их клиенту. Перешлите их сами"
    await _move(bot, session, deal, title, by=user.id if user else None)
    log.info("opflow.payin_given", deal=deal.public_no,
             by=user.full_name if user else "—")


async def on_payin_text(bot: Bot, session: AsyncSession, staff,
                        message: Message, body: str) -> bool:
    """Оператор вписав реквізити руками."""
    state = await staff_repo.get_state(session, staff.tg_user_id)
    deal = (await deal_repo.get_by_id(session, state.deal_id)
            if state and state.deal_id else None)
    if deal is None:
        await notify.flash(bot, message.chat.id, seconds=20,
                           text="Заявка не найдена, начните заново с карточки.")
        return True

    if not body.strip():
        await notify.flash(bot, message.chat.id, seconds=15,
                           text="Пустое сообщение отправлять нечего.")
        return False

    # Спершу показати, як їх побачить клієнт. Відправка — після «✅»;
    # там же бот запропонує їх запам'ятати.
    await preview(bot, session, deal, message.chat.id, client_say.PAYIN,
                  body, manual=True)
    return True


async def on_payin_label(bot: Bot, session: AsyncSession, staff,
                         message: Message, body: str) -> bool:
    """Назва, під якою зберегти реквізити."""
    state = await staff_repo.get_state(session, staff.tg_user_id)
    deal = (await deal_repo.get_by_id(session, state.deal_id)
            if state and state.deal_id else None)
    body = body.strip()
    if deal is None or not body:
        return True

    # «+», «зашло», «5000» — це не назва набору, а наступна дія по заявці
    # (гроші зайшли). Людина просто не помітила питання «как назвать». Доти
    # «+» мовчки ставав назвою збережених реквізитів, а «зашло» губилось.
    if oprecord.is_plus(body) or _plain_amount(body) is not None:
        deal.requisites = {k: v for k, v in (deal.requisites or {}).items()
                           if k != "_payin_draft"}
        await staff_repo.clear_state(session, staff.tg_user_id)
        await session.commit()
        from services.bot.handlers import private
        await private._record_into_card(bot, session, staff, message)
        await notify.flash(bot, message.chat.id, seconds=15,
                           text="Реквизиты не сохранены кнопкой: вместо "
                                "названия пришла сумма, её записал в карточку.")
        return True

    draft = (deal.requisites or {}).get("_payin_draft", "")
    if draft:
        await texts_repo.save(session, texts_repo.PAYIN, body, draft)
        deal.requisites = {k: v for k, v in (deal.requisites or {}).items()
                           if k != "_payin_draft"}
        await session.commit()
        await notify.flash(bot, message.chat.id, seconds=15,
                           text=f"Запомнил: «{body}».")
    return True


@router.callback_query(F.data.startswith("pinx:"))
async def on_payin_skip(query: CallbackQuery, session: AsyncSession,
                        bot: Bot) -> None:
    """Не зберігати. Реквізити вже на картці, тож нічого не втрачено."""
    await staff_repo.clear_state(session, query.from_user.id)
    await session.commit()
    await notify.delete(bot, query.message.chat.id, query.message.message_id)
    await query.answer()


async def on_client_req(bot: Bot, session: AsyncSession, staff,
                        message: Message, body: str) -> bool:
    """Саппорт вписав реквізити клієнта для виплати."""
    state = await staff_repo.get_state(session, staff.tg_user_id)
    deal = (await deal_repo.get_by_id(session, state.deal_id)
            if state and state.deal_id else None)
    if deal is None:
        await notify.flash(bot, message.chat.id, seconds=20,
                           text="Заявка не найдена, начните заново с карточки.")
        return True

    if not body.strip():
        await notify.flash(bot, message.chat.id, seconds=15,
                           text="Пустое сообщение отправлять нечего.")
        return False

    oprecord.add(deal, oprecord.CLIENT_REQ, body, staff.name or "—")
    await deal_repo.add_comment(
        session, deal.id, f"Реквизиты клиента:\n{body.strip()}",
        author_name=staff.name or "—", board="SUPPORT")
    now = flow.current(deal)
    if now is None or now.code != "client_req":
        # Заздалегідь, поки гроші ще йдуть: крок не рухаємо, лише
        # кладемо на картку й кажемо оператору. Коли гроші зайдуть,
        # крок реквізитів пропуститься сам (див. _move).
        deal.revision += 1
        await session.commit()
        await session.refresh(deal)
        await boards.sync(bot, session, deal)
        await session.commit()
        # «Деньги ещё идут» — лише коли крок грошей справді попереду. На
        # кроці виплати (PayPal: гаманець вписали, коли все вже зайшло)
        # ця приписка вводила оператора в оману.
        early = now is not None and now.code not in flow.PAYOUT_STEPS
        await mono_to_operator(
            bot, session, deal,
            ("реквизиты клиента для выплаты (внесли заранее, деньги ещё идут):"
             if early else "реквизиты клиента для выплаты:"),
            body)
        log.info("opflow.client_req_early", deal=deal.public_no, by=staff.name)
        return True
    await _move(bot, session, deal, "Реквизиты клиента получены",
                by=staff.tg_user_id)
    await mono_to_operator(bot, session, deal,
                           "реквизиты клиента для выплаты:", body)
    log.info("opflow.client_req", deal=deal.public_no, by=staff.name)
    return True


async def _start_ask(query: CallbackQuery, session: AsyncSession, bot: Bot,
                     deal, step) -> None:
    """Поставити питання кроку.

    Окремо від обробника кнопки, бо те саме питання ставить і повтор
    кроку. Два тексти однієї дії розійшлися б у перший же тиждень.
    """
    if step.asks == "payin":
        saved = await texts_repo.all_of(session, texts_repo.PAYIN)
        await query.message.reply(
            f"📨 <b>{deal.public_no}</b> · реквизиты для зачисления\n"
            f"<i>Выберите сохранённые или впишите новые. Бот сразу "
            f"отправит их в чат клиента. Если ошиблись, под карточкой будет "
            f"кнопка «🗑 Удалить у клиента».</i>",
            reply_markup=_payin_keyboard(deal.id, saved))
        await query.answer()
        return

    if step.asks == "client_req":
        ask = await query.message.reply(
            f"💳 <b>{deal.public_no}</b> · реквизиты клиента\n"
            f"<i>Пришлите одним сообщением, куда выплачивать: кошелёк, "
            f"карта, счёт. Бот напечатает их на карточке слово в слово и "
            f"позовёт оператора.</i>",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="Отмена",
                                     callback_data="d:cancel")]]))
        await staff_repo.set_state(
            session, query.from_user.id, CLIENT_REQ, deal_id=deal.id,
            prompt_msg_id=ask.message_id if ask else None)
        await session.commit()
        await query.answer()
        return

    if step.asks == "client_inv":
        ask = await query.message.reply(
            f"📄 <b>{deal.public_no}</b> · инвойс клиента\n"
            f"<i>Пришлите PDF инвойса, который дал клиент: в личке с ботом "
            f"просто файлом, в группе ответом на карточку. Он ляжет на "
            f"карточку и уйдёт оператору: платить он будет именно по нему. "
            f"Если файла нет, нажмите «Без файла, дальше».</i>",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="Без файла, дальше",
                                      callback_data=f"cinv:{deal.id}")],
                [InlineKeyboardButton(text="Отмена", callback_data="d:cancel")]]))
        await staff_repo.set_state(session, query.from_user.id, "client_inv",
                                   deal_id=deal.id,
                                   prompt_msg_id=ask.message_id if ask else None)
        await session.commit()
        await query.answer()
        return

    if step.asks == "money":
        want = oprecord.expected(deal)
        got = oprecord.credited(deal)
        left = None if want is None else want - got

        head = (f"Ожидаем {_money(want)}, уже зашло {_money(got)}."
                if want is not None else f"Уже зашло {_money(got)}.")

        # Кнопка «далі» є завжди, і це головне.
        #
        # Спершу вона з'являлась тільки за наявності залишку — і коли вся
        # сума вже зарахована, крок ставав глухим кутом: іти далі нічим,
        # а вписати можна лише ще одне зарахування. Саме так воно й
        # виглядало збоку: «де кнопка».
        rows = []
        if left is not None and left > 0:
            # Найчастіший випадок — зайшло рівно скільки чекали. Набирати
            # це число руками щоразу безглуздо: воно вже є на картці.
            rows.append([InlineKeyboardButton(
                text=f"✅ Зашла вся сумма: {_money(left)}",
                callback_data=f"allin:{deal.id}")])

        else:
            # Залишку немає: або все зараховано, або суми в заявці немає
            # зовсім. В обох випадках рішення «цього досить» за людиною.
            rows.append([InlineKeyboardButton(
                text="✅ Всё зашло, дальше",
                callback_data=f"enough:{deal.id}")])
        rows.append([InlineKeyboardButton(text="Отмена",
                                          callback_data="d:cancel")])

        ask = await query.message.reply(
            f"✅ <b>{deal.public_no}</b> · сколько зашло\n"
            f"<i>{head}\n\n"
            f"Нажмите кнопку, если зашло всё, или пришлите сумму этого "
            f"платежа. Деньги часто приходят частями, поэтому бот "
            f"складывает их, а не заменяет: пока не набралось, заявка "
            f"стоит на этом шаге.</i>",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
        await staff_repo.set_state(
            session, query.from_user.id, MONEY, deal_id=deal.id,
            prompt_msg_id=ask.message_id if ask else None)
        await session.commit()
        await query.answer()
        return

    if step.asks == "pp_handover":
        # Прием PayPal: сапорт звірив платників і віддає пачку оператору.
        from services.bot import paypal_live
        u = query.from_user
        # Звірив і передав — значить, заявку взяли: «Новая» → «В работе»,
        # як на будь-якому першому кроці (доти пачка так і лишалась
        # «Новой» вже в оператора).
        await _claim(session, deal, u.id,
                     await staff_repo.acting_of(session, u.id))
        await session.commit()
        await paypal_live.hand_over(bot, session, deal, who=u.full_name,
                                    nick=u.username, uid=u.id)
        await query.answer("Передано оператору")
        log.info("opflow.step", deal=deal.public_no, step=step.code,
                 by=u.full_name)
        return

    if step.asks == "proof":
        if deal.sent_to_client_at is not None:
            # Підтвердження вже пішло раніше — крок просто закриваємо,
            # інакше заявка застрягала тут назавжди.
            await _move(bot, session, deal,
                        "📄 Подтверждение уже было отправлено клиенту",
                        by=query.from_user.id)
            await query.answer("Подтверждение уже было отправлено, шаг закрыт")
            return
        sent = await proof.ask_proof(query.message, deal)
        await staff_repo.set_state(session, query.from_user.id,
                                   proof.PROOF_STATE, deal_id=deal.id,
                                   prompt_msg_id=sent.message_id if sent
                                   else None)
        await session.commit()
        await query.answer("Жду подтверждение")
        return


async def on_money(bot: Bot, session: AsyncSession, staff, message: Message,
                   body: str) -> bool:
    """Оператор вписав суму, яка зайшла."""
    state = await staff_repo.get_state(session, staff.tg_user_id)
    deal = (await deal_repo.get_by_id(session, state.deal_id)
            if state and state.deal_id else None)
    if deal is None:
        await notify.flash(bot, message.chat.id, seconds=20,
                           text="Заявка не найдена, начните заново с карточки.")
        return True

    if oprecord.is_plus(body):
        now = flow.current(deal)
        want = oprecord.expected(deal)
        if (now is not None and now.asks != "money" and flow.money_ahead(deal)
                and want is not None and want > oprecord.credited(deal)):
            # Гроші заздалегідь: «+» — уся решта, поточний крок не чіпаємо.
            await credit(bot, session, deal, staff,
                         want - oprecord.credited(deal), message.chat.id)
            return True
        # «+» у відповідь на «сколько зашло» — уся решта суми.
        said = await plus(bot, session, deal, staff)
        await notify.flash(bot, message.chat.id, text=said, seconds=10)
        return True

    raw = body.strip().replace(" ", "").replace(",", ".")
    try:
        amount = Decimal(raw)
    except InvalidOperation:
        await notify.flash(
            bot, message.chat.id, seconds=20,
            text=f"«{body.strip()[:40]}» не похоже на сумму. Пришлите число, "
                 f"например 1500 или 1500.50.")
        return False
    if amount <= 0:
        await notify.flash(bot, message.chat.id, seconds=15,
                           text="Сумма должна быть больше нуля.")
        return False

    await credit(bot, session, deal, staff, amount, message.chat.id)
    return True


async def credit(bot: Bot, session: AsyncSession, deal, staff,
                 amount: Decimal, chat_id: int | None) -> None:
    """Записати, що зайшло, — з питання суми, відповіддю на картку чи
    повідомленням при відкритій картці. Набралось — крок далі."""
    who = staff.name or "—"
    oprecord.add(deal, oprecord.CREDITS, str(amount),
                 who)
    got = oprecord.credited(deal)
    want = oprecord.expected(deal)
    now = flow.current(deal)
    if now is None or now.asks != "money":
        # Заздалегідь: крок грошей ще попереду. Записуємо й кажемо
        # клієнту, а крок пропуститься сам, коли до нього дійдуть.
        await client_say.say(bot, session, deal,
                             client_say.money_text(deal, amount),
                             what="получили", note=False, by=who,
                             actor_chat=staff.tg_user_id)
        await deal_repo.add_comment(
            session, deal.id,
            f"Зашло {_money(amount)}" + (f" из {_money(want)}" if want else "")
            + " (заранее)", author_name=who, board="OPERATOR")
        deal.revision += 1
        await session.commit()
        await session.refresh(deal)
        await boards.sync(bot, session, deal)
        await session.commit()
        left = "" if want is None or got >= want else \
            f" Не хватает {_money(want - got)}."
        if chat_id:
            await notify.flash(bot, chat_id, seconds=15,
                             text=f"✅ {deal.public_no}: записал {_money(amount)}."
                                  f"{left} Шаг «{(flow.money_ahead(deal) or now).title}» "
                                  f"пройдёт сам, когда до него дойдём.")
        return
    await client_say.say(bot, session, deal, client_say.money_text(deal, amount),
                         what="получили", note=False, by=staff.name or "—",
                         actor_chat=staff.tg_user_id)

    await deal_repo.add_comment(
        session, deal.id, f"Зашло {amount}" + (f" из {want}" if want else ""),
        author_name=who,
        board="OPERATOR")

    # Набралось — ідемо далі. Не набралось — лишаємось тут і кажемо,
    # скільки бракує. Рішення «цього досить» лишається за людиною:
    # клієнт міг домовитись на меншу суму, і бот про це не знає.
    # Перебір теж можливий: клієнт прислав більше. Це не помилка, і
    # зупиняти через це операцію безглуздо — просто йдемо далі.
    if want is not None and got < want:
        # Часткове зарахування — це не повтор кроку, а його продовження.
        deal.requisites = {k: v for k, v in (deal.requisites or {}).items()
                           if k != "_repeat"}
        deal.revision += 1
        await session.commit()
        await session.refresh(deal)
        await boards.sync(bot, session, deal)
        await session.commit()
        if not chat_id:
            # Записали з чату клієнта: питання «ждём остальное / в долг»
            # там не ставимо — клієнт його не має бачити. Воно є на картці.
            return
        sent = await bot.send_message(
            chat_id,
            f"✅ <i>Записал {_money(amount)}. Всего зашло {_money(got)} из "
            f"{_money(want)}, не хватает {_money(want - got)}.</i>\n"
            f"<i>Если ждём остальное, заявка останется на этом шаге, и "
            f"остаток можно будет записать позже. Если вы уже выплатили "
            f"клиенту, не дожидаясь остатка, нажмите «💸 Выплачено в "
            f"долг»: на карточке появится долг клиента.</i>",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="⏳ Ждём остальное",
                                      callback_data="d:cancel")],
                [InlineKeyboardButton(text="💸 Выплачено в долг",
                                      callback_data=f"debt:{deal.id}")],
                [InlineKeyboardButton(
                    text="Клиент заплатил меньше по договорённости",
                    callback_data=f"enough:{deal.id}")]]))
        boards.track(deal, chat_id, sent.message_id)
        await session.commit()
        return

    await _move(bot, session, deal, f"Деньги зашли: {_money(got)}",
                by=staff.tg_user_id)


@router.callback_query(F.data.startswith("cinv:"))
async def on_client_invoice_nofile(query: CallbackQuery, session: AsyncSession,
                                   bot: Bot) -> None:
    """«Без файла, дальше» — інвойс клієнта отримали, але файла немає."""
    deal = await deal_repo.get_by_id(session, int(query.data.split(":")[1]))
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return
    state = await staff_repo.get_state(session, query.from_user.id)
    await consume(bot, query.message, state)
    await staff_repo.clear_state(session, query.from_user.id)
    now = flow.current(deal)
    if now is None or now.code != flow.INVOICE_IN:
        await query.answer("Этот шаг уже пройден.")
        return
    await _move(bot, session, deal, "📄 Инвойс клиента получен (без файла)",
                by=query.from_user.id)
    await query.answer("Готово")


@router.callback_query(F.data.startswith("skip:"))
async def on_skip_terms(query: CallbackQuery, session: AsyncSession,
                        bot: Bot) -> None:
    """«⏭ Следующий шаг» — тариф і розрахунок необов'язкові.

    Їх часто пишуть клієнту прямо в чат, і дублювати в бот не треба.
    Суми на картці лишаються порожні — їх можна вписати пізніше через
    «Редактировать данные».
    """
    deal = await deal_repo.get_by_id(session, int(query.data.split(":")[1]))
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return
    step = flow.current(deal)
    role = await staff_repo.role_of(session, query.from_user.id)
    if step is None or step.code not in flow.TERMS_STEPS:
        await query.answer("Этот шаг уже пройден.")
        return
    if not flow.may_press(step, role):
        await query.answer(f"Этот шаг делает {step.waiting}.", show_alert=True)
        return
    await deal_repo.add_comment(
        session, deal.id, f"⏭ Шаг «{step.title}» пропущен",
        author_name=query.from_user.full_name,
        board="OPERATOR" if role is StaffRole.OPERATOR else "SUPPORT")
    await _move(bot, session, deal, f"⏭ {step.title}: пропущено",
                by=query.from_user.id)
    await query.answer("Шаг пропущен")


@router.callback_query(F.data.startswith("emoney:"))
async def on_early_money(query: CallbackQuery, session: AsyncSession,
                         bot: Bot) -> None:
    """Гроші прийшли раніше, ніж черга дійшла до кроку грошей."""
    deal = await deal_repo.get_by_id(session, int(query.data.split(":")[1]))
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return
    step = flow.money_ahead(deal)
    role = await staff_repo.role_of(session, query.from_user.id)
    if step is None:
        await query.answer("Сейчас записывать деньги нечего.", show_alert=True)
        return
    if not flow.may_press(step, role):
        await query.answer(f"Этот шаг делает {step.waiting}.", show_alert=True)
        return
    await _start_ask(query, session, bot, deal, step)


@router.callback_query(F.data.startswith("indebt:"))
async def on_indebt(query: CallbackQuery, session: AsyncSession,
                    bot: Bot) -> None:
    """Зайшла частина, а виплачуємо вже — у борг. Борг ставить виплата."""
    deal = await deal_repo.get_by_id(session, int(query.data.split(":")[1]))
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return
    role = await staff_repo.role_of(session, query.from_user.id)
    if role not in (StaffRole.OPERATOR, StaffRole.ADMIN):
        await query.answer("Выплату в долг решает оператор.", show_alert=True)
        return
    state = await staff_repo.get_state(session, query.from_user.id)
    await consume(bot, query.message, state)
    await staff_repo.clear_state(session, query.from_user.id)
    await deal_repo.add_comment(
        session, deal.id,
        f"Решили выплачивать в долг: зашло {_money(oprecord.credited(deal))}",
        author_name=query.from_user.full_name, board="OPERATOR")
    await _move(bot, session, deal,
                f"Зашло {_money(oprecord.credited(deal))}, выплачиваем в долг",
                by=query.from_user.id)
    await query.answer("Дальше: выплата в долг")


@router.callback_query(F.data.startswith("enough:"))
async def on_enough(query: CallbackQuery, session: AsyncSession,
                    bot: Bot) -> None:
    """Зайшло менше, ніж чекали, але цього досить.

    Рішення людини, а не бота: клієнт міг домовитись на меншу суму, і
    наполягати на арифметиці тут означало б тримати заявку через те, що
    система знає гірше за того, хто розмовляв із клієнтом.
    """
    deal = await deal_repo.get_by_id(session, int(query.data.split(":")[1]))
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return

    state = await staff_repo.get_state(session, query.from_user.id)
    await consume(bot, query.message, state)
    await staff_repo.clear_state(session, query.from_user.id)

    await _move(bot, session, deal,
                f"Деньги зашли: {_money(oprecord.credited(deal))}",
                by=query.from_user.id)
    await query.answer("Готово")


@router.callback_query(F.data.startswith("steps:"))
async def on_steps_menu(query: CallbackQuery, session: AsyncSession,
                        bot: Bot) -> None:
    """Кроки, які вже минули, але їх можна повторити."""
    deal = await deal_repo.get_by_id(session, int(query.data.split(":")[1]))
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return

    rows = [[InlineKeyboardButton(text=f"↻ {s.button}",
                                  callback_data=f"again:{deal.id}:{s.code}")]
            for s in flow.passed(deal)]
    if flow.current(deal) is not None and flow.passed(deal):
        rows.append([InlineKeyboardButton(text="← Шаг назад",
                                          callback_data=f"stepback:{deal.id}")])
    if not rows:
        await query.answer("Повторять пока нечего", show_alert=True)
        return

    rows.append([InlineKeyboardButton(text="Закрыть",
                                      callback_data="d:cancel")])
    await query.message.reply(
        f"⋯ <b>{deal.public_no}</b> · шаги операции\n"
        f"<i>Повторить можно то, что уже прошли: выдать ещё реквизиты, "
        f"записать ещё зачисление. Текущий шаг от этого не сдвинется.</i>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    await query.answer()


@router.callback_query(F.data.startswith("again:"))
async def on_again(query: CallbackQuery, session: AsyncSession,
                   bot: Bot) -> None:
    """Повторити крок, який уже минув."""
    _, raw_id, code = query.data.split(":", 2)
    deal = await deal_repo.get_by_id(session, int(raw_id))
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return

    step = next((s for s in flow.passed(deal) if s.code == code), None)
    if step is None:
        await query.answer("Этот шаг сейчас повторить нельзя",
                           show_alert=True)
        return

    role = await staff_repo.role_of(session, query.from_user.id)
    if not flow.may_press(step, role):
        await query.answer(f"Этот шаг делает {step.waiting}.", show_alert=True)
        return

    await notify.delete(bot, query.message.chat.id, query.message.message_id)
    # Позначаємо, що це повтор: після нього крок уперед не рухається.
    deal.requisites = {**(deal.requisites or {}), "_repeat": code}
    await session.commit()
    await _start_ask(query, session, bot, deal, step)


@router.callback_query(F.data.startswith("stepback:"))
async def on_step_back(query: CallbackQuery, session: AsyncSession,
                       bot: Bot) -> None:
    """Відкотити на крок назад — для помилкового натискання."""
    deal = await deal_repo.get_by_id(session, int(query.data.split(":")[1]))
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return

    prev = flow.back(deal)
    if prev is None:
        await query.answer("Назад уже некуда", show_alert=True)
        return

    deal.revision += 1
    await deal_repo.add_revision(
        session, deal, {"шаг откачен": prev.code,
                        "кто": query.from_user.full_name}, "HUMAN")
    await session.commit()
    await session.refresh(deal)
    await boards.sync(bot, session, deal)
    await session.commit()
    await notify.delete(bot, query.message.chat.id, query.message.message_id)
    await query.answer(f"Вернул на: {prev.title}")
    log.warning("opflow.step_back", deal=deal.public_no, to=prev.code,
                by=query.from_user.full_name)


# ─────────────── те саме, але в групі операторів ───────────────
#
# Кроки оператор робить там, де бачить картку, — у групі. А роздача
# текстових відповідей жила тільки в приватному діалозі, і повідомлення
# з реквізитами в групі не потрапляло нікуди: бот питав і мовчав.
#
# Та сама помилка вже була з підтвердженням оплати, і лікується так
# само: беремо лише те, на що бот сам чекає від цієї людини.

# ── запис у картку ───────────────────────────────────────────────────
#
# Крок-запис закривається не кнопкою, а тим, що людина написала. Це
# прохання замовника, і воно слушне: оператор і так пише «KR, 5к, 0,55%»
# у чат, і змушувати його спершу натиснути кнопку, щоб написати те саме,
# означає додати роботи, а не зняти.
#
# Небезпека тут одна, і вона серйозна: записати текст не в ту заявку. У
# групі операторів одночасно висить кілька карток, і помилка буде тихою —
# реквізити ляжуть у чужу операцію, а побачить це той, кому прийдуть
# гроші. Тому прив'язка навмисне скупа на здогадки.

# Текст, який чекає, поки людина скаже, до якої він заявки. Тримаємо в
# пам'яті процесу: вибір триває секунди, а повідомлення лишається в чаті
# й після перезапуску — загубити його неможливо, можна лише перепитати.
_pending: dict[int, tuple[str, int]] = {}


async def _by_card(session: AsyncSession, chat: TgChat,
                   msg_id: int):
    """Заявка, чия картка — це повідомлення, на яке відповіли."""
    field = ("operator_card_msg_id" if chat.role is ChatRole.OPERATOR
             else "support_card_msg_id")
    for deal in await deal_repo.all_open(session):
        if getattr(deal, field, None) == msg_id:
            return deal
    return None


async def _awaiting(session: AsyncSession, role: StaffRole) -> list:
    """Заявки, у яких поточний крок приймає текст, — для цієї ролі.

    Свої — ті, де крок за цією роллю. Але питаючи «к какой заявке?»,
    показуємо й чужі кроки-записи: оператор може написати місто видачі
    замість сапорта, і заявка, що чекає саме цього, мусить бути в списку.
    Раніше її там не було — бо крок сапорта, — і оператор бачив лише
    давні заявки, а потрібної серед них не знаходив.

    Найновіші першими: список показує кілька штук, і раніше обрізались
    якраз свіжі (заявки йшли від найстарішої).
    """
    out = []
    for deal in await deal_repo.all_open(session):
        step = flow.current(deal)
        if step is None or not (step.writes or step.accepts):
            continue
        # Оператору — лише ті, що справді в нього на дошці. Інакше в
        # списку стояли б давні заявки, яких там давно немає.
        if role is StaffRole.OPERATOR and not deal.at_operator:
            continue
        out.append(deal)
    out.sort(key=lambda d: d.id, reverse=True)
    return out


ASK_SHOWN = 6


async def _ask_which(session: AsyncSession, deals: list) -> InlineKeyboardMarkup:
    """Кнопки «к какой заявке»: номер і клієнт — номер сам по собі нічого
    не каже, коли їх кілька."""
    titles = {}
    for d in deals[:ASK_SHOWN]:
        chat = await boards._client_chat(session, d)
        titles[d.id] = (chat.title if chat else "")[:22]
    rows = [[InlineKeyboardButton(
                text=f"№ {d.public_no} · {titles.get(d.id) or '—'}",
                callback_data=f"rec:{d.id}")]
            for d in deals[:ASK_SHOWN]]
    rows.append([InlineKeyboardButton(text="Это не в заявку",
                                      callback_data="rec:no")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _ping(bot: Bot, session: AsyncSession, deal, role: StaffRole,
                body: str) -> None:
    """Коротким рядком — тому, чий тепер хід, відповіддю на його картку.

    Не нова картка. Нова картка на кожен запис — це той самий потік
    дублів, який ми вже одного разу прибирали: за день їх набирається
    стільки, що справжню заявку в них не видно.

    Картка одна й оновлюється на місці, а цей рядок лише показує, що в
    ній зʼявилось нове, і дає туди доїхати одним дотиком.
    """
    from services.bot import routing

    board = ChatRole.SUPPORT if role is StaffRole.SUPPORT else ChatRole.OPERATOR
    target = await routing.board_id(session, board)
    if not target:
        return
    card = (deal.support_card_msg_id if board is ChatRole.SUPPORT
            else deal.operator_card_msg_id)
    import html as _html
    text = f"💬 <b>{deal.public_no}</b> · {_html.escape(body[:300], quote=False)}"
    sent = None
    try:
        sent = await bot.send_message(target, text, reply_to_message_id=card)
    except Exception:  # noqa: BLE001
        # Картку могли видалити руками — тоді шлемо без прив'язки, бо
        # сам текст важливіший за те, до чого він прикріплений.
        try:
            sent = await bot.send_message(target, text)
        except Exception as exc:  # noqa: BLE001
            log.error("opflow.ping_failed", deal=deal.public_no, error=str(exc))

    # Під карткою — лише ОСТАННІЙ такий рядок. Попередній прибираємо:
    # усе, що в ньому було, вже є на самій картці, а стос «Саппорт
    # отметил… / Пришло… / Пришёл остаток…» замовник назвав сміттям.
    key = f"_ping_{board.value}"
    old = (deal.requisites or {}).get(key)
    if old:
        await notify.delete(bot, target, int(old))
    if sent is not None:
        deal.requisites = {**(deal.requisites or {}), key: sent.message_id}
        boards.track(deal, target, sent.message_id)
        await session.commit()


AUTO_BY = "автоматически"

# Що робить оператор на кожному кроці — дієсловом, як доручення.
# Кроки сапорта (тариф, реквізити клієнта) в автоматичну задачу не
# потрапляють: сапорт може зробити їх будь-коли, зокрема заздалегідь, і
# «затем нужны реквизиты клиента» в задачі оператора лише плутало.
OPERATOR_ACTION = {
    "payin": "выдать клиенту наши реквизиты для оплаты",
    "await_money": "отметить, сколько денег зашло нам на счёт",
    "await_usdt": "отметить, сколько USDT зашло нам на кошелёк",
    "await_pion": "отметить, что Payoneer от клиента зашёл нам",
    "payout": "выплатить клиенту деньги",
    "to_china": "передать оплату Китаю",
    "proof": "отправить клиенту подтверждение оплаты",
    "company": "написать, с какой нашей компании платим, сумму и тариф",
    "wallet": "дать наш кошелёк для приёма USDT от клиента",
    "requisites": "дать клиенту реквизиты Payoneer для оплаты",
    "pickup": "забрать наличные у клиента",
    "cards": "написать карты и суммы, которые нужно оплатить",
    "paid": "отметить, что партнёр оплатил все карты",
    "pay": "оплатить инвойсы клиента",
    "links": "сделать ссылки на оплату для каждого плательщика",
}

# Де той самий код кроку означає інше — уточнюємо за типом операції.
OPERATOR_ACTION_BY_OP = {
    ("OUT_BANK", "payout"): "отправить клиенту платёж с нашей компании",
    ("OUT_UAH", "proof"): "отправить партнёру расчёт USDT",
    ("OUT_CASH_USDT", "proof"): "отправить клиенту хеш перевода USDT",
    ("IN_BANK_CASH", "proof"): "отправить клиенту код выдачи наличных",
    ("IN_PAYONEER_CASH", "proof"): "отправить клиенту код выдачи наличных",
    ("IN_USDT_CASH", "proof"): "отправить клиенту код выдачи наличных",
}


def _action(deal, step) -> str:
    """Що зробити оператору на цьому кроці — конкретно, з сумою, де вона є."""
    from services.bot import cards

    act = OPERATOR_ACTION_BY_OP.get(
        (deal.operation_type.name, step.code),
        OPERATOR_ACTION.get(step.code, step.title[:1].lower() + step.title[1:]))
    if step.code in flow.PAYOUT_STEPS and deal.to_amount:
        act += f" ({cards.money(deal.to_amount)} {deal.to_currency or ''})".replace(" )", ")")
    return act


def auto_task_text(deal, step) -> str:
    """«Задача: отметить, сколько денег зашло нам на счёт, выплатить
    клиенту деньги (9 850 USDT) и отправить клиенту подтверждение оплаты.»

    Лише кроки оператора, від поточного. Кроки сапорта (тариф, реквізити
    клієнта) сюди не потрапляють: сапорт може зробити їх будь-коли.
    """
    steps = flow.steps(deal)
    acts = [_action(deal, s) for s in steps[steps.index(step):]
            if s.actor is StaffRole.OPERATOR]
    if not acts:
        return "Задача: по шагам на карточке."
    said = acts[0] if len(acts) == 1 else f"{', '.join(acts[:-1])} и {acts[-1]}"
    return f"Задача: {said}."


async def auto_hand(bot: Bot, session: AsyncSession, deal) -> bool:
    """Черга дійшла до оператора — заявка йде йому сама.

    Доти заявка з'являлась в операторів лише після «Задача оператору», і
    якщо сапорт забував натиснути, крок оператора стояв, а оператор про
    нього не знав. Тепер — щойно поточний крок операторський. Поки крок
    сапорта (тариф, інвойс), дошку операторів не чіпаємо: там має бути
    лише те, що від них потрібно зараз.

    «Задача оператору» лишається: нею сапорт дописує своє доручення
    (воно замінить автоматичний текст) або передає заявку раніше.
    """
    from fxcore.enums import DealStatus, OperationType
    from services.bot import escalate

    # Простий режим: оператору передає лише сапорт кнопкою «Передать
    # оператору». Доти будь-яка зміна статусу («В работе» тощо) сама
    # кидала заявку оператору, бо в повному режимі наступний крок
    # операторський (12.11, команда).
    from services.bot import cards as _cards
    if _cards.simple():
        return False

    step = flow.current(deal)
    # Лише після того, як сапорт заявку взяв («В работе»). «Новую»
    # оператору не віддаємо ніколи: спершу сапорт звіряє, чи бот правильно
    # прочитав чат, — 18.10 «будет у вас 50000 долларов?» пішло оператору
    # з сумою не на тому боці раніше, ніж сапорт її побачив.
    if (step is None or step.actor is not StaffRole.OPERATOR
            or deal.at_operator
            # Пауза, проблема, консультація — ні.
            or deal.status is not DealStatus.IN_PROGRESS
            # Оператор сам повернув заявку сапорту — не перекидаємо назад.
            or deal.back_to_support_at is not None
            # PayPal іде оператору через «✅ Всё верно, передать оператору».
            or deal.operation_type is OperationType.IN_PAYPAL
            # Прибрали з операторів руками (scripts/undo_auto_hand.py).
            or (deal.requisites or {}).get("_no_auto_hand")):
        return False

    text = auto_task_text(deal, step)

    await deal_repo.hand_to_operator(session, deal, text, actor_name=AUTO_BY)
    deal.requisites = {**(deal.requisites or {}), "_auto_hand": True}
    await session.commit()
    await session.refresh(deal)
    await boards.sync(bot, session, deal)
    await session.commit()
    chat = await boards._client_chat(session, deal)
    await escalate.to_operator(bot, session, deal,
                               chat.title if chat else "—", AUTO_BY)
    log.info("opflow.auto_hand", deal=deal.public_no, step=step.code)
    return True


async def mono_to_operator(bot: Bot, session: AsyncSession, deal, title: str,
                           body: str) -> None:
    """Реквізити, за якими платить оператор, — окремим повідомленням,
    моноширинним, щоб скопіювати одним дотиком.

    Окремо від пінгу: пінг під карткою лишається лише останній і
    прибирається, а за цим повідомленням оператор платить, тож воно
    має стояти, доки не знадобиться.
    """
    import html as _html
    from services.bot import routing

    target = await routing.board_id(session, ChatRole.OPERATOR)
    if not target:
        return
    text = (f"💳 <b>{deal.public_no}</b> · {title}\n"
            f"<code>{_html.escape(body.strip()[:1500], quote=False)}</code>")
    sent = None
    try:
        sent = await bot.send_message(target, text,
                                      reply_to_message_id=deal.operator_card_msg_id)
    except Exception:  # noqa: BLE001
        try:
            sent = await bot.send_message(target, text)
        except Exception as exc:  # noqa: BLE001
            log.error("opflow.mono_failed", deal=deal.public_no, error=str(exc))
    if sent is not None:
        boards.track(deal, target, sent.message_id)
        await session.commit()


async def _cny_terms(session: AsyncSession, deal, body: str) -> str | None:
    """Оплата CNY: курс і тариф із запису → сума в доларах. None — усе гаразд.

    Інакше — текст, що саме не так. Тоді крок не закривається: картка
    без курсу далі рахувала б нічого, а оператор давав би реквізити на
    суму, якої немає.
    """
    from fxcore import cny
    from fxcore.enums import PaymentMethod

    rate, tariff = cny.parse_terms(body)
    if rate is None or tariff is None:
        return ("Не нашёл в записи курс и тариф. Напишите, например: "
                "«курс 6,62, тариф 2%».")
    deal.rate = rate
    deal.tariff = tariff
    if deal.to_amount is not None and deal.to_currency == "CNY":
        deal.from_amount = cny.usd(deal.to_amount, rate, tariff)
        deal.from_currency = "USD"
        deal.from_method = PaymentMethod.PAYONEER
    # Курс і тариф записала людина, суму порахував бот із них — сумнів
    # розпізнавання («разобрал не полностью») тут більше нічого не значить,
    # і попередження на картці лише лякало б.
    deal.review_reasons = [r for r in (deal.review_reasons or [])
                           if r not in ("INCOMPLETE", "LOW_CONFIDENCE")]
    # Розпізнавання наступної репліки клієнта не має переписати ні курс,
    # ні суми: інакше «курс × сума» без тарифу зіпсувала б юані.
    for field in ("rate", "tariff", "from_amount", "to_amount"):
        await deal_repo._lock(session, deal.id, field, None)
    return None


async def _lock_all(session: AsyncSession, deal, *fields: str) -> None:
    """Замкнути поля від розпізнавання: їх поставила людина своїм записом."""
    for field in fields:
        await deal_repo._lock(session, deal.id, field, None)


def _add_rows(deal, key: str, values) -> list[str]:
    rows = [*((deal.requisites or {}).get(key) or []), *(str(v) for v in values)]
    deal.requisites = {**(deal.requisites or {}), key: rows}
    return rows


async def _hook(session: AsyncSession, deal, step, body: str
                ) -> tuple[str | None, bool]:
    """Що запис означає для заявки. Повертає (попередження, закрити крок).

    Більшість кроків-записів закриваються самим записом. Але в деяких
    операціях текст — це числа, з яких щось рахується, і тоді запис або
    не годиться (немає потрібних чисел — крок стоїть, людині пояснюємо),
    або годиться, але кроку ще не досить (оплачено не все).
    """
    from fxcore import opmath
    from fxcore.enums import OperationType, PaymentMethod

    if step is None:
        return None, True
    op, code = deal.operation_type, step.code

    if op is OperationType.IN_PAYONEER and code == "terms":
        # «5000-2% = 4900» або «2%»: тариф і скільки USDT виплатити.
        found = [v for v in opmath.amounts(body) if v >= 10]
        if (pct := opmath.tariff(body)) is not None:
            deal.tariff = abs(pct)
        if len(found) >= 2:
            deal.from_amount, deal.from_currency = found[0], "USD"
            deal.to_amount, deal.to_currency = found[-1], "USDT"
        elif deal.tariff is not None and deal.from_amount:
            deal.to_amount = opmath.after_tariff(deal.from_amount, deal.tariff)
            deal.to_currency = "USDT"
        elif deal.tariff is None:
            return ("Не нашёл тариф. Напишите, например: «5000-2% = 4900» "
                    "или «2%»."), False
        _trust(deal)
        await _lock_all(session, deal, "tariff", "from_amount", "to_amount")
        return None, True

    if op is OperationType.IN_BANK and code == "terms":
        # «тариф 1,5%, к выплате 9850 USDT» — і тариф, і що клієнт отримує.
        if (pct := opmath.tariff(body)) is not None:
            deal.tariff = pct
        amount, cur = opmath.issue(body)
        if (m := re.search(r"(?i)\b(usdt|юсдт|eur|евро|євро|usd|uah|грн)\b",
                           body)) and not cur:
            cur = {"юсдт": "USDT", "евро": "EUR", "євро": "EUR",
                   "грн": "UAH"}.get(m.group(1).lower(), m.group(1).upper())
        if amount is None:
            # «1.5% 9850» — просто число без валюти: це сума до виплати.
            # Тариф прибирає сама opmath.amounts, тож тут лишається 9850.
            found = [v for v in opmath.amounts(body) if v >= 10]
            amount = found[-1] if found else None
        if amount is None and deal.tariff is not None and deal.from_amount:
            # Суми не написали — рахуємо за стандартом команди:
            # Расход = Сумма приёма × (1 − Тариф), не долари — за курсом.
            if (r := opmath.rate_in(body)) is not None:
                deal.rate = r
            amount = opmath.buy_total(deal.from_amount, deal.from_currency,
                                      deal.tariff, opmath.rate_in(body))
            if amount is None:
                _trust(deal)
                await _lock_all(session, deal, "tariff")
                return (f"Сумма в {deal.from_currency}: допишите курс, "
                        f"например «курс 1,0835», и бот посчитает выплату "
                        f"в USDT."), False
        cur = cur or deal.to_currency or "USDT"
        if amount is not None and cur != deal.from_currency:
            deal.to_amount, deal.to_currency = amount, cur
        elif cur != deal.from_currency:
            deal.to_currency = cur
        _trust(deal)
        await _lock_all(session, deal, "tariff", "to_amount", "to_currency")
        return None, True

    if op is OperationType.OUT_BANK and code == "company":
        # «кр 79999 -0.7»: компанія, її активний баланс і тариф. Компанія й
        # баланс — для людей (лишаються в записі на картці), бот їх не
        # запам'ятовує. Йому потрібна лише математика: тариф і скільки
        # USDT платить клієнт. Велике число — баланс, а не сума угоди.
        terms = opmath.company_terms(body)
        if terms["tariff"] is not None:
            deal.tariff = terms["tariff"]
        if terms["receives"] and terms["pays"]:
            # Розрахунок написали самі: «5671.04/0.9945 = 5702.403».
            deal.to_amount = terms["receives"]
            deal.from_amount, deal.from_currency = terms["pays"], "USDT"
        elif deal.to_amount and deal.tariff:
            # Стандарт команди: Приём = Сумма продажи / (1 − Тариф) + ПП;
            # не долари — спершу за курсом із запису («курс 1,0835»).
            if (r := opmath.rate_in(body)) is not None:
                deal.rate = r
            total = opmath.sell_total(deal.to_amount, deal.to_currency,
                                      deal.tariff, opmath.rate_in(body),
                                      opmath.fee(body))
            if total is None:
                _trust(deal)
                await _lock_all(session, deal, "tariff")
                return (f"Сумма в {deal.to_currency}: допишите курс, "
                        f"например «курс 1,0835», и бот посчитает, сколько "
                        f"USDT получить с клиента."), False
            deal.from_amount = total
            deal.from_currency = "USDT"
        _trust(deal)
        await _lock_all(session, deal, "tariff", "from_amount", "to_amount")
        return None, True

    if op is OperationType.OUT_CNY and code == "rate":
        warn = await _cny_terms(session, deal, body)
        return warn, warn is None

    if op is OperationType.OUT_PAYONEER:
        if code == "terms":
            total, pct = opmath.payoneer_terms(body)
            if total is None or pct is None:
                return ("Не нашёл сумму и тариф. Напишите, например: "
                        "«10000 1%»."), False
            deal.to_amount, deal.to_currency = total, "USD"
            deal.to_method = PaymentMethod.PAYONEER
            deal.from_amount = opmath.after_tariff(total, pct)
            deal.from_currency = "USDT"
            deal.tariff = pct
            _trust(deal)
            await _lock_all(session, deal, "from_amount", "to_amount", "tariff")
            return None, True
        if code in ("await_usdt", "pay"):
            # «await_usdt» тут теж: оплата в борг, до того як зайшов USDT.
            paid_now = [v for v in opmath.amounts(body) if v >= 10]
            if not paid_now:
                return (("Не нашёл сумму оплаченного инвойса. Напишите "
                         "число, например «814»."), False) if code == "pay"                     else (None, False)
            rows = _add_rows(deal, "_payments", paid_now)
            full = deal.to_amount
            done = full is not None and opmath.total(rows) >= full
            return None, code == "pay" and done

    if op is OperationType.OUT_UAH:
        if code == "rate":
            r = opmath.rate(body, Decimal("20"), Decimal("80"))
            if r is None:
                return ("Не нашёл курс. Напишите, например: «45,05»."), False
            deal.rate = r
            _trust(deal)
            _uah_recount(deal)
            await _lock_all(session, deal, "rate", "from_amount", "to_amount")
            return None, True
        if code in ("cards", "paid"):
            sums = opmath.uah(body)
            if not sums:
                return (("Не нашёл сумму в гривне. Напишите карту и сумму, "
                         "например «4441… 15200 грн»."), False)                     if code == "cards" else (None, False)
            _add_rows(deal, "_uah", sums)
            _uah_recount(deal)
            await _lock_all(session, deal, "from_amount", "to_amount")
            return None, code == "cards"

    if op in (OperationType.IN_CASH_CASH, OperationType.OUT_CASH_USDT) \
            and code == "terms":
        # Умови з кількох частин бот не рахує, але суму до видачі, курс і
        # тариф із запису бере на картку: інакше картка й далі питала б
        # «какую валюту он получает», хоча сапорт це щойно написав.
        amount, cur = opmath.issue(body)
        if amount is not None:
            deal.to_amount = amount
            if cur:
                deal.to_currency = cur
            elif op is OperationType.OUT_CASH_USDT:
                # CASH USDT видає завжди USDT — навіть коли валюту не
                # дописали.
                deal.to_currency = "USDT"
        if (pct := opmath.tariff(body)) is not None:
            deal.tariff = pct
        if (r := opmath.course(body)) is not None and r > 0:
            deal.rate = r
        _trust(deal)
        await _lock_all(session, deal, "to_amount", "to_currency", "rate",
                        "tariff")
        return None, True

    return None, True


def _trust(deal) -> None:
    """Суми поставила людина своїм записом — сумнів розпізнавання знято.

    «⚠️ Бот разобрал переписку не полностью» стосується того, що бот сам
    прочитав із чату. Коли сума й тариф записані людиною, попередження
    лише лякає: перевіряти вже нічого.
    """
    deal.review_reasons = [r for r in (deal.review_reasons or [])
                           if r not in ("INCOMPLETE", "LOW_CONFIDENCE")]


def _uah_recount(deal) -> None:
    """Гривні по картках і USDT до розрахунку за курсом партнера."""
    from fxcore import opmath

    total = opmath.total((deal.requisites or {}).get("_uah"))
    if total > 0:
        deal.to_amount, deal.to_currency = total, "UAH"
        if deal.rate:
            deal.from_amount = opmath.by_rate(total, deal.rate)
            deal.from_currency = "USDT"


# ── перед відправкою клієнту — показати й спитати ─────────────────
#
# Замовник попросив: «хочу підтвердження того, що я відправляю в чат
# клієнта». Реквізити й гаманець спершу показуються так, як їх побачить
# клієнт, і йдуть у його чат лише після «✅ Отправить клиенту».
DRAFT = "_say_draft"
PREVIEW = "__preview__"     # record() не записав, а показав чернетку


async def preview(bot: Bot, session: AsyncSession, deal, chat_id: int,
                  code: str, body: str, *, manual: bool = False) -> None:
    import html as _html
    deal.requisites = {**(deal.requisites or {}),
                       DRAFT: {"code": code, "body": body.strip(),
                               "manual": manual}}
    await session.commit()
    chat = await boards._client_chat(session, deal)
    title = _html.escape(chat.title) if chat and chat.title else "клиента"
    sent = await notify.send(
        bot, chat_id,
        f"👀 <b>{deal.public_no}</b> · так это увидит клиент в чате «{title}»:"
        f"\n\n{client_say.text_for(code, body)}",
        InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ Отправить клиенту",
                                  callback_data=f"cs:ok:{deal.id}")],
            [InlineKeyboardButton(text="✖️ Отмена",
                                  callback_data=f"cs:no:{deal.id}")]]),
        deal.public_no)
    boards.track(deal, chat_id, sent)
    await session.commit()


async def preview_file(bot: Bot, session: AsyncSession, deal, chat_id: int,
                       file: dict) -> None:
    """Інвойс клієнту — спершу показати, і лише після «✅» відправити."""
    import html as _html
    deal.requisites = {**(deal.requisites or {}),
                       DRAFT: {"code": "invoice", "file": file}}
    await session.commit()
    from services.bot import cards

    chat = await boards._client_chat(session, deal)
    title = _html.escape(chat.title) if chat and chat.title else "клиента"
    rows = [[InlineKeyboardButton(text="✅ Отправить клиенту",
                                  callback_data=f"cs:ok:{deal.id}")]]
    # Або людина відправить сама, у чаті клієнта, своїми словами.
    if chat and (url := cards.chat_link(chat.tg_chat_id, None)):
        rows.append([InlineKeyboardButton(text="↗ Отправлю сам в чате клиента",
                                          url=url)])
    rows.append([InlineKeyboardButton(text="👌 Уже отправили сами",
                                      callback_data=f"cs:no:{deal.id}")])
    sent = await client_say.send_file(
        bot, chat_id, file,
        f"👀 <b>{deal.public_no}</b> · так это увидит клиент в чате «{title}»:"
        f"\n\n{client_say.INVOICE_CAPTION}",
        InlineKeyboardMarkup(inline_keyboard=rows))
    boards.track(deal, chat_id, sent)
    await session.commit()


async def _send_written(bot: Bot, session: AsyncSession, deal, staff, step,
                        body: str) -> bool:
    """Гаманець чи реквізити Payoneer — клієнту, на картку, і крок далі."""
    who = staff.name or "—"
    oprecord.add(deal, oprecord.PAYIN, body, who)
    sent = await client_say.say(
        bot, session, deal, client_say.text_for(step.code, body),
        what="кошелёк" if step.code == client_say.WALLET else "реквизиты",
        by=who, actor_chat=staff.tg_user_id)
    if not sent:
        await deal_repo.add_comment(
            session, deal.id, f"{step.title}: {body}"[:2000], author_name=who,
            board="OPERATOR" if staff.acting is StaffRole.OPERATOR else "SUPPORT")
    await session.commit()
    title = (f"📨 {step.title}: отправлено клиенту" if sent
             else f"{step.title}: бот не смог отправить это клиенту, перешлите сами")
    await _move(bot, session, deal, title, by=staff.tg_user_id)
    return True


@router.callback_query(F.data.startswith("cs:ok:") | F.data.startswith("cs:no:"))
async def on_preview_answer(query: CallbackQuery, session: AsyncSession,
                            bot: Bot) -> None:
    """«✅ Отправить клиенту» або «✖️ Отмена» під чернеткою."""
    _, verb, raw_id = query.data.split(":", 2)
    deal = await deal_repo.get_by_id(session, int(raw_id))
    draft = (deal.requisites or {}).get(DRAFT) if deal else None
    if deal is None or not draft:
        await notify.delete(bot, query.message.chat.id, query.message.message_id)
        await query.answer("Уже отправлено или отменено")
        return
    deal.requisites = {k: v for k, v in (deal.requisites or {}).items()
                       if k != DRAFT}
    if verb == "no":
        if draft["code"] == "invoice":
            # «Уже отправили сами» — інвойс лишається тут як файл, у
            # заявці — слід, що клієнт його має.
            await deal_repo.add_comment(
                session, deal.id, "🧾 Инвойс клиенту отправили сами",
                author_name=query.from_user.full_name, board="SUPPORT")
            deal.revision += 1
            await session.commit()
            await session.refresh(deal)
            await boards.sync(bot, session, deal)
            await session.commit()
            try:
                await query.message.edit_caption(
                    caption=f"🧾 <b>{deal.public_no}</b> · инвойс клиенту "
                            f"отправили сами", reply_markup=None)
            except Exception:  # noqa: BLE001
                pass
            await query.answer("Отмечено")
            return
        await session.commit()
        await notify.delete(bot, query.message.chat.id, query.message.message_id)
        await query.answer("Не отправлено")
        return

    if draft["code"] == "invoice":
        # Інвойс: крок уже закритий (рахунок зроблено), лишилось відправити.
        sent = await client_say.say(
            bot, session, deal, client_say.INVOICE_CAPTION, what="инвойс",
            by=query.from_user.full_name, actor_chat=query.from_user.id,
            file=draft["file"])
        await deal_repo.add_comment(
            session, deal.id,
            "🧾 Инвойс отправлен клиенту" if sent
            else "🧾 Инвойс не удалось отправить клиенту, перешлите его вручную",
            author_name=query.from_user.full_name, board="SUPPORT")
        deal.revision += 1
        await session.commit()
        await session.refresh(deal)
        await boards.sync(bot, session, deal)
        await session.commit()
        try:
            await query.message.edit_caption(
                caption=(f"✅ <b>{deal.public_no}</b> · инвойс отправлен клиенту"
                         if sent else f"⚠️ <b>{deal.public_no}</b> · не удалось "
                         f"отправить, перешлите инвойс клиенту вручную"),
                reply_markup=None)
        except Exception:  # noqa: BLE001
            pass
        await query.answer("Отправлено клиенту" if sent else "Не удалось",
                           show_alert=not sent)
        return

    role = await staff_repo.role_of(session, query.from_user.id)
    step = flow.current(deal)
    if step is None or step.code != draft["code"] or not flow.may_press(step, role):
        await session.commit()
        await notify.delete(bot, query.message.chat.id, query.message.message_id)
        await query.answer("Этот шаг уже пройден, поэтому бот ничего не отправил.",
                           show_alert=True)
        return

    body, text = draft["body"], client_say.text_for(draft["code"], draft["body"])
    if draft["code"] == client_say.PAYIN:
        await _save_payin(bot, session, deal, body, query.from_user)
    else:
        staff = await staff_repo.get(session, query.from_user.id)
        await _send_written(bot, session, deal, staff, step, body)
    if query.message.chat.type in ("group", "supergroup"):
        # У групі операторів під карткою вже стоїть «📨 отправлено клиенту»
        # з кнопкою «🗑 Удалить у клиента» (client_say.say). Перегляд,
        # переписаний на «✅ отправлено клиенту», був другим таким самим
        # повідомленням — замовник називає це сміттям. Прибираємо.
        await notify.delete(bot, query.message.chat.id, query.message.message_id)
    else:
        try:
            await query.message.edit_text(
                f"✅ <b>{deal.public_no}</b> · отправлено клиенту:\n\n{text}",
                reply_markup=None)
        except Exception:  # noqa: BLE001
            pass
    await query.answer("Отправлено клиенту")

    if draft["code"] == client_say.PAYIN and draft.get("manual"):
        # Реквізити вписали руками — запропонувати запам'ятати.
        deal.requisites = {**(deal.requisites or {}), "_payin_draft": body}
        await session.commit()
        ask = await query.message.answer(
            "💾 <i>Запомнить эти реквизиты, чтобы в следующий раз они были "
            "кнопкой? Пришлите короткое название, например «Приват UAH», "
            "или нажмите «Не нужно».</i>",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="Не нужно",
                                     callback_data=f"pinx:{deal.id}")]]))
        await staff_repo.set_state(session, query.from_user.id, PAYIN_LABEL,
                                   deal_id=deal.id,
                                   prompt_msg_id=ask.message_id if ask else None)
        await session.commit()


async def from_client_chat(bot: Bot, session: AsyncSession, db_chat,
                           message) -> bool:
    """Наші написали клієнту баланси, тариф чи розрахунок — у картку.

    Сапорт чи оператор пише це клієнту в чат так чи так. Дублювати в
    бот — зайва робота, тому бот читає з чату сам: бере математику й
    закриває крок «тариф и расчёт». Клієнт бачить лише те, що написали
    люди, бот у його чат нічого не додає.
    """
    from sqlalchemy import select

    from fxcore import opmath
    from fxcore.enums import DealStatus
    from fxcore.models.deal import Deal

    uid = message.from_user.id if message.from_user else None
    text = (message.text or "").strip()
    if not uid or not text:
        return False
    if uid not in await staff_repo.ids(session):
        return False
    rows = (await session.execute(
        select(Deal).where(Deal.chat_id == db_chat.id,
                           Deal.status.notin_(DealStatus.terminal()))
        .order_by(Deal.id.desc()).limit(10))).scalars().all()
    staff = await staff_repo.get(session, uid)
    if staff is None:
        return False
    if not opmath.looks_like_terms(text):
        # Не тариф — можливо, інший крок, який наші роблять прямо в чаті:
        # гаманець, «+ / 9,900» (USDT зайшли), сума оплаченого інвойсу.
        return await _chat_action(bot, session, rows, staff, text)
    deal = next((d for d in rows if (st := flow.current(d)) is not None
                 and st.code in flow.TERMS_STEPS), None)
    if deal is None:
        return await _paypal_tariff(bot, session, rows, staff, text)
    if deal.status is DealStatus.NEW:
        # Заявку ще ніхто не взяв. Лише записуємо розрахунок на картку, а
        # крок не рухаємо: інакше перше ж «тариф 0,8%» у робочому чаті
        # брало заявку в роботу й передавало оператору повз сапорта
        # (20.10 так у групу операторів пішли чотири живі заявки).
        step = flow.current(deal)
        before = deal.tariff
        await _hook(session, deal, step, text)
        from fxcore.repositories import tariff as tariff_repo
        await tariff_repo.note(session, deal, source="chat", text=text,
                               author=staff.name, before=before)
        await deal_repo.add_comment(
            session, deal.id, f"{step.title} (из чата клиента): {text}"[:2000],
            author_name=staff.name or "—",
            board="OPERATOR" if staff.acting is StaffRole.OPERATOR else "SUPPORT")
        deal.revision += 1
        await session.commit()
        await session.refresh(deal)
        await boards.sync(bot, session, deal)
        await session.commit()
        log.info("opflow.terms_from_chat_noted", deal=deal.public_no)
        return True
    warn = await record(bot, session, deal, staff, text,
                        source="из чата клиента")
    log.info("opflow.terms_from_chat", deal=deal.public_no,
             closed=warn is None, by=staff.name)
    return True


# Хеш переказу: TRON (64 hex) чи EVM (0x + 64 hex), голий або в посиланні
# на tronscan/etherscan/bscscan.
_TX_HASH = re.compile(r"(?<![0-9A-Fa-f])(?:0x)?[0-9A-Fa-f]{64}(?![0-9A-Fa-f])")
# Кроки, на яких хеш чи файл від наших у чаті клієнта — це підтвердження
# виплати: гроші вже можна (або вже) відправляти.
# «pay» (Пополнение Payoneer) тут немає навмисно: скрін там — оплата
# одного інвойсу з кількох, а не кінець угоди.
_PROOF_AT = frozenset({"payout", "to_china", "proof", "client_ok"})


async def proof_from_client_chat(bot: Bot, session: AsyncSession, db_chat,
                                 message) -> bool:
    """Наші кинули клієнту хеш чи платіжку — заявка закривається сама.

    Сапорти й оператори часто взагалі не заходять у бот: виплатили,
    скинули хеш у чат клієнта й пішли далі. Заявка через це висіла
    «в работе» з усім зробленим. Тепер бот бачить підтвердження в чаті
    сам: відмічає виплату, записує підтвердження й закриває заявку
    (якщо немає боргу — тоді лишається відкритою до остатку).
    """
    from datetime import datetime, timezone

    from sqlalchemy import select

    from fxcore.enums import DealStatus
    from fxcore.models.deal import Deal

    uid = message.from_user.id if message.from_user else None
    if not uid or uid not in await staff_repo.ids(session):
        return False
    text = (message.text or message.caption or "").strip()
    is_file = bool(message.photo or message.document)
    tx = _TX_HASH.search(text)
    if not (tx or is_file):
        return False

    rows = (await session.execute(
        select(Deal).where(Deal.chat_id == db_chat.id,
                           Deal.status.notin_(DealStatus.terminal()))
        .order_by(Deal.id))).scalars().all()
    ready = [d for d in rows if (st := flow.current(d)) is not None
             and st.code in _PROOF_AT]
    if not ready:
        return False
    if len(ready) > 1:
        # Кілька заявок чекають виплати. Беремо ту, чия сума є в тексті;
        # інакше не вгадуємо — краще лишити руками, ніж закрити не ту.
        from fxcore import opmath
        sums = set(opmath.amounts(text))
        hit = [d for d in ready if d.to_amount is not None
               and d.to_amount.quantize(Decimal("0.01")) in
               {v.quantize(Decimal("0.01")) for v in sums}]
        if len(hit) != 1:
            log.info("opflow.proof_ambiguous", chat=db_chat.tg_chat_id,
                     deals=[d.public_no for d in ready])
            return False
        ready = hit
    deal = ready[0]

    staff = await staff_repo.get(session, uid)
    who = (staff.name if staff else None) or "—"
    await _claim(session, deal, uid,
                 staff.acting if staff else StaffRole.OPERATOR)

    # Решта кроків пройдена: хеш означає, що гроші вже пішли.
    flow.finish(deal)
    deal.sent_to_client_at = datetime.now(timezone.utc)
    deal.sent_to_client_msg_id = message.message_id
    if is_file:
        deal.proof_kind = "photo" if message.photo else "document"
        deal.proof_file_id = (message.photo[-1].file_id if message.photo
                              else message.document.file_id)
    else:
        deal.proof_kind = "text"
    what = f"хеш {tx.group(0)}" if tx else (
        "платёжка" + (f": {text[:200]}" if text else ""))
    await deal_repo.add_comment(
        session, deal.id, f"📄 Подтверждение в чате клиента: {what}"[:2000],
        author_name=who,
        board="OPERATOR" if staff and staff.acting is StaffRole.OPERATOR
        else "SUPPORT")
    if deal.at_operator:
        await deal_repo.hand_back(session, deal, actor_name=who)
    deal.revision += 1
    await session.commit()
    await session.refresh(deal)
    await boards.sync(bot, session, deal)
    await session.commit()
    mover = staff.acting if staff else StaffRole.OPERATOR
    closed = await auto_close(bot, session, deal, by=uid, mover=mover)
    note = (f"📄 {who} отправил клиенту подтверждение"
            + ("" if closed else ". Заявка не закрыта: по ней ещё долг."))
    if not closed:
        await tell_support(bot, session, deal, note, skip=uid)
    if mover is StaffRole.SUPPORT:
        await tell_operator(bot, session, deal, note, skip=uid)
    log.info("opflow.proof_from_chat", deal=deal.public_no, by=who,
             kind="hash" if tx else "file")
    return True


async def _paypal_tariff(bot: Bot, session: AsyncSession, rows, staff,
                         text: str) -> bool:
    """«тариф 1,5%» чи «10000-1,5% = 9850» у чаті — тариф пачки PayPal.

    Пачка PayPal кроку тарифу не має (її перший крок — перевірка тарифу
    й платників), тому шукаємо її окремо: відкрита пачка цього чату, яку
    ще не виплатили.
    """
    from fxcore import opmath, paypal
    from fxcore.enums import OperationType
    from services.bot import paypal_live

    pct = opmath.tariff(text)
    if pct is None:
        return False
    deal = next((d for d in rows
                 if d.operation_type is OperationType.IN_PAYPAL
                 and ((d.requisites or {}).get("_step") or "check")
                 in paypal.BEFORE_PAYOUT), None)
    if deal is None:
        return False
    before = deal.tariff if (deal.requisites or {}).get(paypal.TARIFF_SET) else None
    await paypal_live.set_tariff(session, deal, pct)
    from fxcore.repositories import tariff as tariff_repo
    await tariff_repo.note(session, deal, source="chat", text=text,
                           author=staff.name, before=before)
    await deal_repo.add_comment(
        session, deal.id, f"Тариф (из чата клиента): {text}"[:2000],
        author_name=staff.name or "—",
        board="OPERATOR" if staff.acting is StaffRole.OPERATOR else "SUPPORT")
    deal.revision += 1
    await session.commit()
    await session.refresh(deal)
    await boards.sync(bot, session, deal)
    await session.commit()
    log.info("opflow.paypal_tariff", deal=deal.public_no, tariff=str(pct))
    return True


async def add_invoices(bot: Bot, session: AsyncSession, deal, text: str,
                       *, who: str, board: str, source: str = "") -> int:
    """Інвойси клієнта (Пополнение Payoneer) — на картку. Повертає скільки.

    Крок не рухаємо: інвойси приходять коли завгодно — до USDT, після,
    частинами. Їх видно на картці оператора блоком, звідки зручно копіювати.
    """
    from fxcore import opmath
    from fxcore.enums import OperationType

    if deal.operation_type is not OperationType.OUT_PAYONEER:
        return 0
    found = opmath.parse_invoices(text)
    if not found:
        return 0
    have = list((deal.requisites or {}).get("_invoices") or [])
    known = {(i.get("email"), i.get("number")) for i in have}
    new = [i for i in found if (i["email"], i["number"]) not in known]
    if not new:
        return 0
    deal.requisites = {**(deal.requisites or {}), "_invoices": have + new}
    await deal_repo.add_comment(
        session, deal.id,
        f"💳 Инвойсы клиента для оплаты: {len(new)}"
        + (f" ({source})" if source else ""), author_name=who, board=board)
    deal.revision += 1
    await session.commit()
    await session.refresh(deal)
    await boards.sync(bot, session, deal)
    await session.commit()
    return len(new)


async def wallet_from_client(bot: Bot, session: AsyncSession, db_chat,
                             message) -> bool:
    """Клієнт кинув у чат свій гаманець USDT — це реквізити для виплати.

    Лише для заявок, де ми платимо клієнту в USDT і реквізитів ще немає.
    Кладемо на картку, оператору — окремо моноширинним, щоб скопіювати;
    якщо заявка вже чекає саме реквізитів клієнта, крок закривається.
    """
    from sqlalchemy import select

    from fxcore.enums import DealStatus
    from fxcore.models.deal import Deal

    text = (message.text or "").strip()
    m = _WALLET_RX.search(text)
    if not m:
        return False
    rows = (await session.execute(
        select(Deal).where(Deal.chat_id == db_chat.id,
                           Deal.status.notin_(DealStatus.terminal()))
        .order_by(Deal.id.desc()).limit(5))).scalars().all()
    from fxcore.enums import OperationType

    def fits(d) -> bool:
        return (("client_req" in [s.code for s in flow.steps(d)]
                 or d.operation_type is OperationType.IN_PAYPAL)
                and d.to_currency in (None, "USDT")
                and not oprecord.rows(d, oprecord.CLIENT_REQ))

    def waits(d) -> bool:
        """Саме зараз чекає гаманця: крок реквізитів або виплата PayPal."""
        now = flow.current(d)
        return now is not None and (
            now.code == "client_req"
            or (d.operation_type is OperationType.IN_PAYPAL and now.code == "payout"))

    # Спершу заявка, яка саме чекає гаманця; лише потім — найсвіжіша з
    # тих, кому він знадобиться. Інакше гаманець ішов у новішу заявку, а
    # виплата в старшій так і стояла (20.10, 201026-31).
    rows = [d for d in rows if fits(d)]
    deal = next((d for d in rows if waits(d)), rows[0] if rows else None)
    if deal is None:
        return False
    oprecord.add(deal, oprecord.CLIENT_REQ, m.group(1), "клиент")
    await deal_repo.add_comment(
        session, deal.id, f"Реквизиты клиента (из чата клиента): {m.group(1)}",
        author_name="клиент", board="SUPPORT")
    deal.revision += 1
    await session.commit()
    now = flow.current(deal)
    if now is not None and now.code == "client_req":
        await _move(bot, session, deal, "Реквизиты клиента получены из чата",
                    by=None)
    else:
        await session.refresh(deal)
        await boards.sync(bot, session, deal)
        await session.commit()
    await mono_to_operator(bot, session, deal,
                           "кошелёк клиента для выплаты USDT (из чата клиента):",
                           m.group(1))
    log.info("opflow.wallet_from_client", deal=deal.public_no)
    return True


async def invoices_from_client(bot: Bot, session: AsyncSession, db_chat,
                               message) -> bool:
    """Клієнт прислав у чат свої інвойси — на картку відкритої заявки."""
    from sqlalchemy import select

    from fxcore import opmath
    from fxcore.enums import DealStatus, OperationType
    from fxcore.models.deal import Deal

    text = (message.text or "").strip()
    if not text or not opmath.parse_invoices(text):
        return False
    deal = (await session.execute(
        select(Deal).where(Deal.chat_id == db_chat.id,
                           Deal.operation_type == OperationType.OUT_PAYONEER,
                           Deal.status.notin_(DealStatus.terminal()))
        .order_by(Deal.id.desc()).limit(1))).scalar_one_or_none()
    if deal is None:
        return False
    return bool(await add_invoices(bot, session, deal, text, who="клиент",
                                   board="SUPPORT", source="из чата клиента"))


_WALLET_RX = re.compile(r"\b(T[1-9A-HJ-NP-Za-km-z]{33}|0x[0-9a-fA-F]{40})\b")
_PLAIN_SUM = re.compile(r"^\s*\+?\s*[\d][\d\s.,]*\s*(?:usd|usdt|\$|дол\w*)?\s*$",
                        re.I)


async def _chat_action(bot: Bot, session: AsyncSession, deals, staff,
                       text: str) -> bool:
    """Крок, зроблений нашими прямо в чаті клієнта, — лише для заявок у роботі.

    «Новую» не чіпаємо: її ще не взяв сапорт. Тут нічого не надсилаємо
    клієнту — усе вже написали люди.
    """
    from fxcore import opmath
    from fxcore.enums import DealStatus

    for deal in deals:
        # Інвойси клієнта — дані, а не крок: кладемо на картку будь-якої
        # відкритої заявки «Пополнение Payoneer», навіть «Новой».
        who0 = staff.name or "—"
        if await add_invoices(bot, session, deal, text, who=who0,
                              board="OPERATOR" if staff.acting is StaffRole.OPERATOR
                              else "SUPPORT", source="из чата клиента"):
            return True
        if deal.status is not DealStatus.IN_PROGRESS:
            continue
        step = flow.current(deal)
        if step is None or not flow.may_press(step, staff.role):
            continue
        who = staff.name or "—"
        board = "OPERATOR" if staff.acting is StaffRole.OPERATOR else "SUPPORT"

        if step.code == "wallet" and (m := _WALLET_RX.search(text)):
            oprecord.add(deal, oprecord.PAYIN, m.group(1), who)
            await deal_repo.add_comment(
                session, deal.id,
                f"{step.title} (из чата клиента): {m.group(1)}",
                author_name=who, board=board)
            await session.commit()
            await _move(bot, session, deal,
                        f"{step.title}: написали клиенту в чат", by=staff.tg_user_id)
            return True

        received = step.asks == "money" or step.code in ("await_usdt", "await_pion")
        if received and (oprecord.is_plus(text) or (
                text.lstrip().startswith("+") and _PLAIN_SUM.match(text))):
            found = opmath.amounts(text)
            amount = found[0] if found else None
            if step.asks == "money":
                want = oprecord.expected(deal)
                if amount is None and want is not None:
                    amount = want - oprecord.credited(deal)
                if amount and amount > 0:
                    await credit(bot, session, deal, staff, amount, None)
                    return True
                continue
            await deal_repo.add_comment(
                session, deal.id,
                f"{step.button} (из чата клиента)"
                + (f": {_money(amount)}" if amount else ""),
                author_name=who, board=board)
            await session.commit()
            await _move(bot, session, deal,
                        f"{step.button}" + (f": {_money(amount)}" if amount else ""),
                        by=staff.tg_user_id)
            return True

        if step.code in ("pay", "await_usdt") and _PLAIN_SUM.match(text) \
                and not text.lstrip().startswith("+") \
                and deal.operation_type.value == "OUT_PAYONEER":
            await record(bot, session, deal, staff, text,
                         source="из чата клиента")
            return True
    return False


async def record(bot: Bot, session: AsyncSession, deal, staff,
                 body: str, chat_id: int | None = None,
                 source: str | None = None) -> str | None:
    """Записати текст у картку й передати хід далі.

    Запис лягає коментарем — тією самою стрічкою, яку картка вже показує.
    Окреме сховище тут було б третім місцем, де лежить те саме.

    Повертає текст для людини, якщо запис не закрив крок (скажімо, у
    записі не знайшовся курс), інакше None.
    """
    step = flow.current(deal)
    label = step.title if step is not None else "Запись"
    if step is not None and step.code == flow.INVOICE_OUT:
        label = "🧾 Инвойс клиенту"
    if source:
        label = f"{label} ({source})"
    tariff_before = deal.tariff
    warn, close = await _hook(session, deal, step, body)

    # Гаманець і реквізити Payoneer — одразу клієнту. У коментар їх не
    # кладемо: на картці вони стоять блоком «Отправлено клиенту».
    if (step is not None and step.writes and close
            and step.code in client_say.TO_CLIENT_STEPS):
        if chat_id is not None:
            # Спершу показати, як це побачить клієнт, і дочекатися «✅».
            await preview(bot, session, deal, chat_id, step.code, body)
            return PREVIEW
        if await _send_written(bot, session, deal, staff, step, body):
            return None

    # Пачка PayPal: посилання, написані в картку, — це посилання
    # платникам, а не просто коментар.
    if (deal.requisites or {}).get("_payers") is not None:
        from fxcore import opmath
        from services.bot import paypal_live
        if paypal_live.links_from_card(deal, body, None):
            label = "Ссылки"
        elif (pct := opmath.tariff(body)) is not None:
            # «1,5%» ответом на картку — тариф пачки.
            await paypal_live.set_tariff(session, deal, pct)
            label = "Тариф"

    # Тариф змінився — в історію клієнта (див. repositories/tariff.py).
    # Лише коли в записі справді є тариф (або він змінився): інакше перший
    # же «+» чи гаманець записав би в історію тариф, який поставив бот.
    from fxcore import opmath as _om
    from fxcore.repositories import tariff as tariff_repo
    if deal.tariff != tariff_before or _om.tariff(body) is not None:
        await tariff_repo.note(
            session, deal, source="chat" if source else "card", text=body,
            author=staff.name, before=tariff_before)

    await deal_repo.add_comment(
        session, deal.id, f"{label}: {body}"[:2000],
        author_name=staff.name or "—",
        board="OPERATOR" if staff.acting is StaffRole.OPERATOR else "SUPPORT",
        user_id=None)
    await session.commit()

    if step is not None and step.writes and close:
        # Крок саме цього й чекав — він закритий.
        await _move(bot, session, deal, label, by=staff.tg_user_id)
        if step.code == "client_wallet":
            # Гаманець клієнта — оператор переказує на нього USDT.
            await mono_to_operator(bot, session, deal,
                                   "кошелёк клиента для USDT:", body)
        nxt = flow.current(deal)
        # Пінг на дошку — лише коли хід перейшов до ІНШОЇ сторони. Коли
        # оператор записав кошелёк і наступний крок теж його, рядок
        # «💬 … кошелек тест» на його ж дошці нічого не повідомляв — це
        # той самий текст, який він щойно написав, тільки вдруге.
        if (nxt is not None and nxt.actor is not None
                and nxt.actor is not staff.acting):
            # Той самий рядок, що й на коментар: у картці зʼявилось нове,
            # і туди можна доїхати одним дотиком. _move кличе рольовим
            # повідомленням у приват, а це — на дошку, де картка й лежить.
            await _ping(bot, session, deal, nxt.actor, f"{staff.name}: {body}")
    else:
        # Просто коментар: крок не рухаємо, але друга сторона має знати.
        deal.revision += 1
        await session.commit()
        await session.refresh(deal)
        await boards.sync(bot, session, deal)
        await session.commit()
        other = (StaffRole.SUPPORT if staff.acting is StaffRole.OPERATOR
                 else StaffRole.OPERATOR)
        await _ping(bot, session, deal, other, f"{staff.name}: {body}")
        if other is StaffRole.SUPPORT:
            await tell_support(bot, session, deal,
                               f"💬 {staff.name}: {body[:300]}",
                               skip=staff.tg_user_id)
        else:
            await tell_operator(bot, session, deal,
                                f"💬 {staff.name}: {body[:300]}",
                                skip=staff.tg_user_id)

    log.info("opflow.record", deal=deal.public_no,
             step=step.code if step else "—", by=staff.name, warn=warn)
    return warn


@router.callback_query(F.data.startswith("rec:"))
async def on_record_pick(query: CallbackQuery, session: AsyncSession,
                         bot: Bot) -> None:
    """Сказали, до якої заявки був той текст."""
    choice = query.data[len("rec:"):]
    body, source = _pending.pop(query.from_user.id, ("", 0))
    await notify.delete(bot, query.message.chat.id, query.message.message_id)

    if choice == "no" or not body:
        await query.answer("Хорошо, мимо заявок")
        return

    deal = await deal_repo.get_by_id(session, int(choice))
    staff = await staff_repo.get(session, query.from_user.id)
    if deal is None or staff is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return

    warn = await record(bot, session, deal, staff, body,
                        chat_id=query.message.chat.id)
    if warn == PREVIEW:
        warn = None
    if source:
        await notify.delete(bot, query.message.chat.id, source)
    if warn:
        await query.answer(warn, show_alert=True)
    else:
        await query.answer(f"Записано в {deal.public_no}")


STEPS_IN_GROUP = {
    PAYIN_NEW: "on_payin_text",
    PAYIN_LABEL: "on_payin_label",
    MONEY: "on_money",
    CLIENT_REQ: "on_client_req",
}



async def _tidy(bot: Bot, message: Message, deal, warn: str | None = None
                ) -> None:
    """Прибрати записаний текст із групи.

    Він уже лежить у картці коментарем — і саме там його шукають. У
    групі ж він лишався другою копією між картками, і за повний цикл
    однієї заявки таких рядків набиралось пів екрана. Так само, як
    прибираються відповіді на питання кроків (див. consume).

    Підтвердження оплати сюди не потрапляє: його бере інший обробник,
    і воно лишається в групі як доказ.
    """
    await notify.delete(bot, message.chat.id, message.message_id)
    if warn == PREVIEW:
        return      # під повідомленням уже чернетка з «✅ Отправить клиенту»
    await notify.flash(bot, message.chat.id, seconds=20 if warn else 8,
                       text=(f"✍️ Записано в {deal.public_no} комментарием. "
                             f"{warn}" if warn
                             else f"✍️ Записано в {deal.public_no}"))


async def _maybe_record(bot: Bot, session: AsyncSession, message: Message,
                        staff, db_chat: TgChat, body: str) -> bool:
    """Чи це запис у картку. True — записали.

    Лише відповідь на картку. Група операторів — це ще й звичайний чат:
    люди там домовляються, уточнюють, жартують. Доти бот намагався
    вгадати, до якої заявки належить репліка без відповіді, — записував
    мовчки, коли кандидат був один, і питав «Это к какой заявке?», коли
    їх було кілька. Замовник попросив інакше: писати в групі вільно, а в
    картку — тільки відповіддю на неї. Тут немає чого вгадувати: людина
    сама вказала пальцем.
    """
    parent = message.reply_to_message
    if parent is None:
        return False
    deal = await _by_card(session, db_chat, parent.message_id)
    if deal is None:
        # Відповідь не на картку (на чиюсь репліку) — це розмова.
        return False

    attached = files.of(message)
    if attached is not None:
        # Файл відповіддю на картку — до заявки, і одразу сапорту.
        now = flow.current(deal)
        invoice = now is not None and now.code in flow.FILE_STEPS
        row = files.add(deal, attached, by=staff.name or "—",
                        purpose=files.INVOICE if invoice else files.COMMENT,
                        note=body)
        name = row.get("name") or ("фото" if row["kind"] == "photo" else "файл")
        await deal_repo.add_comment(
            session, deal.id, f"📎 {name}" + (f": {body}" if body else ""),
            author_name=staff.name or "—", board="OPERATOR")
        deal.revision += 1
        await session.commit()
        await session.refresh(deal)
        await boards.sync(bot, session, deal)
        await session.commit()
        await tell_support(bot, session, deal, f"📎 {staff.name} приложил {name}",
                           skip=staff.tg_user_id, file=row)
        if invoice and now.code == flow.INVOICE_OUT:
            await _move(bot, session, deal, "🧾 Инвойс клиенту выставлен",
                        by=staff.tg_user_id)
            await preview_file(bot, session, deal, message.chat.id, attached)
        elif invoice:
            await _move(bot, session, deal, "📄 Инвойс клиента получен",
                        by=staff.tg_user_id)
        # Сам файл у групі лишаємо: це те, що оператор показав, і він
        # уже стоїть відповіддю під карткою.
        return True

    if not body:
        return False
    if (n := await add_invoices(bot, session, deal, body, who=staff.name or "—",
                                board="OPERATOR")):
        await notify.delete(bot, message.chat.id, message.message_id)
        await notify.flash(bot, message.chat.id, seconds=10,
                           text=f"💳 {deal.public_no}: инвойсов добавлено: {n}")
        return True
    if oprecord.is_plus(body) or plus_sum(deal, body):
        said = await plus(bot, session, deal, staff)
        await notify.delete(bot, message.chat.id, message.message_id)
        await notify.flash(bot, message.chat.id, text=said, seconds=12)
        return True
    now = flow.current(deal)
    money_step = (now if now is not None and now.asks == "money"
                  else flow.money_ahead(deal))
    if (money_step is not None and (part := _plain_amount(body))
            and flow.may_press(money_step, staff.role)):
        # Крок грошей, а відповіли на картку числом — стільки й зайшло.
        await notify.delete(bot, message.chat.id, message.message_id)
        await credit(bot, session, deal, staff, part, message.chat.id)
        return True
    if oprecord.debt(deal) is not None and (part := _plain_amount(body)):
        # Висить борг, а відповіли на картку числом — це доплата.
        said = await pay_debt(bot, session, deal, who=staff.name or "—",
                              uid=staff.tg_user_id, acting=staff.acting,
                              amount=part)
        await notify.delete(bot, message.chat.id, message.message_id)
        await notify.flash(bot, message.chat.id, text=said, seconds=12)
        return True
    warn = await record(bot, session, deal, staff, body,
                        chat_id=message.chat.id)
    await _tidy(bot, message, deal, warn)
    return True


@router.message()
async def on_group_text(message: Message, session: AsyncSession,
                        db_chat: TgChat, bot: Bot) -> None:
    """Відповідь на питання кроку, написана в групі."""
    if db_chat.role is not ChatRole.OPERATOR or message.from_user is None:
        raise SkipHandler
    if (message.text or "").startswith("/"):
        raise SkipHandler

    staff = await staff_repo.get(session, message.from_user.id)
    if staff is None or staff.role is StaffRole.NONE:
        raise SkipHandler

    state = await staff_repo.get_state(session, message.from_user.id)
    name = STEPS_IN_GROUP.get(state.kind) if state else None

    # Бот чогось чекає від людини, і це питання не з кроків операції —
    # найчастіше «подтверждение для клиента» після «Оплачено». Тоді текст
    # належить тому питанню, а не запису в картку.
    #
    # Без цього рядка «пруф» після «Оплачено» перехоплював запис у картку:
    # бот питав «Это к какой заявке?» і пропонував чужі заявки, що чекали
    # запису від оператора, а підтвердження так і не доходило.
    if state is not None and name is None:
        raise SkipHandler

    if name is None:
        body = (message.text or message.caption or "").strip()
        if await _maybe_record(bot, session, message, staff, db_chat, body):
            return

        # Відповідь під питанням, яке вже відпрацювало. Раніше вона тонула
        # в тиші, і це читалось як «бот зламався» — хоча крок уже пройдено.
        #
        # Відповідаємо лише тоді, коли це справді схоже на відповідь: у
        # групі операторів люди ще й просто розмовляють.
        parent = message.reply_to_message
        if (parent is not None and parent.from_user
                and parent.from_user.is_bot
                and "сколько зашло" in (parent.text or "")):
            await notify.flash(
                bot, message.chat.id, seconds=20,
                text="Этот вопрос уже отработал. Чтобы записать ещё одно "
                     "зачисление, нажмите «⋯ Шаги операции» на карточке.")
        raise SkipHandler

    body = (message.text or message.caption or "").strip()
    done = await globals()[name](bot, session, staff, message, body)
    await consume(bot, message, state)

    if done:
        await staff_repo.clear_state(session, message.from_user.id)
        await session.commit()


@router.callback_query(F.data.startswith("allin:"))
async def on_all_in(query: CallbackQuery, session: AsyncSession,
                    bot: Bot) -> None:
    """Зайшло рівно скільки чекали — одним дотиком.

    Найчастіший випадок, і набирати це число руками щоразу безглуздо:
    воно вже стоїть на картці. Кнопка дописує саме **залишок**, а не
    всю суму заявки: частина могла зайти раніше.
    """
    deal = await deal_repo.get_by_id(session, int(query.data.split(":")[1]))
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return

    want = oprecord.expected(deal)
    if want is None:
        await query.answer("В заявке не указана сумма. Впишите её вручную",
                           show_alert=True)
        return

    left = want - oprecord.credited(deal)
    if left <= 0:
        await query.answer("Вся сумма уже зачтена", show_alert=True)
        return

    state = await staff_repo.get_state(session, query.from_user.id)
    await consume(bot, query.message, state)
    await staff_repo.clear_state(session, query.from_user.id)

    now = flow.current(deal)
    if now is None or now.asks != "money":
        # Гроші заздалегідь (до інвойсу): записуємо, а поточний крок не
        # чіпаємо — крок грошей пропуститься сам.
        staff = await staff_repo.get(session, query.from_user.id)
        if staff is not None:
            await credit(bot, session, deal, staff, left, query.message.chat.id)
        await query.answer("Записано")
        return

    oprecord.add(deal, oprecord.CREDITS, str(left), query.from_user.full_name)
    await deal_repo.add_comment(
        session, deal.id, f"Зашло {_money(left)}, это вся сумма",
        author_name=query.from_user.full_name, board="OPERATOR")
    await client_say.say(bot, session, deal, client_say.money_text(deal, left),
                         what="получили", note=False, by=query.from_user.full_name,
                         actor_chat=query.from_user.id)
    await _move(bot, session, deal, f"Деньги зашли: {_money(want)}",
                by=query.from_user.id)
    await query.answer("Готово")
    log.info("opflow.all_in", deal=deal.public_no, amount=str(left),
             by=query.from_user.full_name)
