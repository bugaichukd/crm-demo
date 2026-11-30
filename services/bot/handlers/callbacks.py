"""Кнопки під картками — це і є робочий інтерфейс сапорта й оператора."""

from aiogram import Bot, F, Router
from aiogram.types import (
    CallbackQuery,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from fxcore.enums import (
    EDITABLE_FIELDS,
    OPERATION_LABEL,
    STATUS_SHORT,
    StaffRole,
    OperationType,
    PRIORITY_LABEL,
    DealStatus,
)
from fxcore.logging import get_logger
from fxcore.models.chat import TgChat
from fxcore.models.user import User
from fxcore.repositories import deal as deal_repo
from fxcore.repositories import staff as staff_repo
from services.bot import access, boards, cards, notify
from services.bot.handlers import prompts

log = get_logger("bot.callbacks")

router = Router(name="callbacks")


async def _find_user(session: AsyncSession, tg_user_id: int) -> User | None:
    res = await session.execute(select(User).where(User.tg_user_id == tg_user_id))
    return res.scalar_one_or_none()


async def _board_of(session: AsyncSession, query: CallbackQuery) -> str | None:
    """З якою дошкою людина працює.

    Раніше відповідь давала роль чату: кнопка з групи сапортів означала
    дію сапорта. У приваті ролі чату немає, і джерелом прав стає сама
    людина — тому запитуємо обидва джерела через access.board_of.
    """
    return await access.board_of(session, query.message.chat.id,
                                 query.from_user.id if query.from_user else None)


# Стеля тексту у спливному вікні Telegram.
_ALERT_LIMIT = 200


def _short(text: str | None) -> str:
    """Початок відмови для спливного вікна, решта — окремим повідомленням."""
    text = text or "Не получилось"
    return text if len(text) <= _ALERT_LIMIT else text[:_ALERT_LIMIT - 1] + "…"


async def _prompt(query: CallbackQuery, session: AsyncSession, *, kind: str,
                  deal, text: str, markup, field: str | None = None) -> None:
    """Запитати щось у людини.

    У групі бот просить відповісти на своє повідомлення: там кілька
    співрозмовників, і без явної відповіді незрозуміло, кому адресовано
    текст. У приваті співрозмовник один — і ForceReply там шкодить:
    це теж клавіатура, а вона в Telegram одна на чат, тому нижня панель
    зникала щоразу, коли бот про щось питав.

    Тому в приваті питаємо звичайним повідомленням і запам'ятовуємо, чого
    саме чекаємо. Стан у базі, а не в пам'яті: інакше після перезапуску
    людина лишилась би з питанням, на яке ніхто не реагує.
    """
    if query.message.chat.type != "private":
        await query.message.answer(text, reply_markup=markup)
        return

    sent = await query.message.answer(text,
                                      reply_markup=prompts.cancel_markup())
    await staff_repo.set_state(
        session, query.from_user.id, kind, deal_id=deal.id, field=field,
        prompt_msg_id=sent.message_id if sent else None)
    await session.commit()


async def _after_action(bot: Bot, session: AsyncSession, query: CallbackQuery,
                        deal) -> None:
    """Перемалювати картку, якщо дію зробили в приватному діалозі.

    У групі картку оновлює boards.sync — вона там живе постійно. У приваті
    картка тимчасова й належить цьому повідомленню, тож sync про неї не
    знає: без цього рядка людина натискала б кнопку й бачила старий текст.
    """
    if query.message.chat.type != "private":
        return

    from services.bot import desk

    staff = await staff_repo.get(session, query.from_user.id)
    if staff is None:
        return

    # Заявка закрилась — картку прибираємо, а не перемальовуємо.
    #
    # Досі вона лишалась на екрані з кнопками «Вернуть в работу» й
    # «Комментарий»: людина натискала «Выполнена», робота закінчувалась, а
    # картка висіла далі. За зміну таких карток набиралось десяток, і
    # оператор гортав чат повз власну зроблену роботу, щоб дістатись
    # списку. Замовник попросив, щоб після дій не лишалось нічого зайвого,
    # і це найпомітніший випадок.
    #
    # Заявка при цьому не зникає: у списку вона лишається до кінця дня
    # викресленим рядком, а далі знаходиться кнопкою «✅ Выполненные».
    # Те саме, коли оператор віддав заявку назад сапортам: у нього вона
    # більше не в роботі, і картка з кнопками «Отправить клиенту» на
    # чужій тепер задачі — це запрошення зробити те, чого робити вже не
    # треба.
    #
    # Перевіряємо саме мітку повернення, а не `at_operator`. Остання
    # хибна й на щойно взятій заявці, поки доручення ще не записалось, —
    # і картка зникала б одразу після «Взять на себя», тобто в момент,
    # коли вона найпотрібніша.
    gone = (deal.status in DealStatus.terminal()
            or (staff.acting is StaffRole.OPERATOR
                and deal.back_to_support_at is not None))

    if gone:
        if staff.card_deal_id == deal.id:
            await desk.close_card(bot, session, staff)
            await desk.refresh(bot, session, staff)
            await session.commit()
        return

    chat = (await session.execute(
        select(TgChat).where(TgChat.id == deal.chat_id)
    )).scalar_one_or_none()
    title = chat.title if chat else "—"
    client_id = chat.tg_chat_id if chat else None
    notes = await deal_repo.comments(session, deal.id, limit=cards.COMMENTS_SHOWN)

    operator = staff.acting is StaffRole.OPERATOR
    text = (cards.render_operator(deal, title, notes) if operator
            else cards.render_support(deal, title, notes))

    # Перехід у чат — рядком у тексті, як і в desk.open_card. Тут його
    # раніше не було зовсім: після будь-якої дії картка перемальовувалась
    # без нього, і посилання зникало до наступного відкриття.
    if client_id and (url := cards.chat_link(client_id, deal.source_msg_tg_id)):
        text += f'\n<a href="{url}"><b>ПЕРЕЙТИ В ЧАТ КЛИЕНТА</b></a>'

    await notify.edit(bot, query.message.chat.id, query.message.message_id,
                      text, cards.card_actions(deal, staff.acting),
                      deal.public_no)


@router.callback_query(F.data.startswith("st:"))
async def on_stage(query: CallbackQuery, session: AsyncSession, bot: Bot) -> None:
    """Перевести задачу на наступний етап."""
    _, raw_id, raw_status = query.data.split(":", 2)

    board = await _board_of(session, query)
    if board is None:
        await query.answer("Эта кнопка работает только на досках", show_alert=True)
        return

    await staff_repo.remember(session, query.from_user.id,
                              query.from_user.full_name, query.message.chat.id)

    try:
        target = DealStatus(raw_status)
    except ValueError:
        await query.answer("Неизвестный этап", show_alert=True)
        return

    # Передача оператору — окрема дія, а не етап.
    #
    # До згортання етапів вона збігалася з переходом на AWAIT_CREDIT, і
    # текст завдання питався там. Тепер етап один, і прив'язувати запит
    # до нього не можна: сапорт натискав би «Взять в работу» й отримував
    # питання про завдання оператору, якого ще не збирався кликати.
    #
    # Тому передача живе в меню окремою кнопкою (task:), а тут лишається
    # чистий перехід.

    if (cards.simple() and board == "OPERATOR"
            and target is DealStatus.DONE):
        # Простий режим: оператор «Выполнена» — заявку віддаємо сапорту,
        # закриває вона в нього (див. opflow.operator_result).
        from services.bot.handlers import opflow
        found = await deal_repo.get_by_id(session, int(raw_id))
        if found is None or found.status in DealStatus.terminal():
            await query.answer("Заявка уже закрыта", show_alert=True)
            return
        staff = await staff_repo.get(session, query.from_user.id)
        await opflow.operator_result(
            bot, session, found, kind="done",
            by=(staff.name if staff else None) or query.from_user.full_name,
            uid=query.from_user.id)
        await _after_action(bot, session, query, found)
        await query.answer("Передано саппорту на проверку")
        return

    deal, refusal = await deal_repo.set_stage(
        session, int(raw_id), target,
        actor_name=query.from_user.full_name,
        board=board,
        actor_nick=query.from_user.username,
        user_id=(u.id if (u := await _find_user(session, query.from_user.id)) else None),
        # Простий режим: «Выполнена» закриває з будь-якого стану.
        force=cards.simple() and (target in DealStatus.terminal()
                                  or target is DealStatus.IN_PROGRESS),
    )
    if deal is None:
        # Telegram обрізає спливне вікно на двохстах символах — довший
        # текст він не показує, а відхиляє запит цілком, і людина бачить
        # мовчання замість пояснення. Тому детальні відмови йдуть
        # повідомленням, а у вікні лишається початок.
        await query.answer(_short(refusal), show_alert=True)
        if refusal and len(refusal) > _ALERT_LIMIT:
            await notify.flash(bot, query.message.chat.id, refusal, seconds=25)
        return

    await session.commit()
    await session.refresh(deal)

    # Одна дія міняє картку на обох дошках: сапорт має бачити, що оператор
    # уже взявся, і навпаки. Інакше кожен дивиться у свою половину правди.
    await boards.sync(bot, session, deal)
    await session.commit()

    await _after_action(bot, session, query, deal)
    await query.answer(f"{deal.public_no}: {STATUS_SHORT.get(target, target.value)}")
    log.info("deal.stage", deal=deal.public_no, to=target.value,
             board=board, by=query.from_user.full_name)


@router.callback_query(F.data.startswith("menu:"))
async def on_menu(query: CallbackQuery, session: AsyncSession) -> None:
    """Кнопка «⋯» на картці — корінь меню."""
    deal = await deal_repo.get_by_id(session, int(query.data.split(":")[1]))
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return
    await query.message.edit_reply_markup(reply_markup=cards.support_menu(deal))
    await query.answer()


@router.callback_query(F.data.startswith("m:"))
async def on_screen(query: CallbackQuery, session: AsyncSession) -> None:
    """Перехід між екранами меню.

    Один обробник на всі екрани, а не десяток однакових: додати екран
    має означати рядок у SCREENS, а не новий обробник, який хтось забуде
    зареєструвати.

    Міняємо тільки клавіатуру — текст картки лишається на місці, щоб вона
    не «стрибала» у стрічці, поки людина ходить по меню.
    """
    _, raw_id, screen = query.data.split(":", 2)
    deal = await deal_repo.get_by_id(session, int(raw_id))
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return

    # Корінь меню в оператора інший — у нього немає кнопки «⋯», дії
    # стоять просто на картці. Тому «← Назад» із розділу веде його не в
    # сапортівське меню, а на саму картку.
    #
    # Саме тут і був баг: екрани будувались завжди в сапортівському
    # вигляді, і оператор після «Статус → Назад» отримував чужі кнопки
    # «В чат / Ещё», а свою дію етапу втрачав.
    # У приваті кореня-меню не існує: дії стоять просто під карткою.
    # Без цього рядка «Данные → Назад» відкривало ще одне меню поверх
    # картки — той самий зайвий екран, на який скаржився замовник.
    if screen == "root" and (query.message.chat.type == "private"
                             or await _board_of(session, query) == "OPERATOR"):
        await query.message.edit_reply_markup(
            reply_markup=await _card_keyboard(session, deal, query))
        await query.answer()
        return

    build = cards.SCREENS.get(screen)
    if build is None:
        await query.answer("Неизвестный раздел", show_alert=True)
        return

    await query.message.edit_reply_markup(reply_markup=build(deal))
    await query.answer()


async def _card_keyboard(session: AsyncSession, deal, query: CallbackQuery):
    """Клавіатура самої картки — тієї дошки, з якої натиснули.

    Одна функція на обидві дошки: інакше кожне повернення «назад»
    доводилось би писати двічі, і одна з копій рано чи пізно відстала б.
    """
    chat = (await session.execute(
        select(TgChat).where(TgChat.id == deal.chat_id)
    )).scalar_one_or_none()
    client_id = chat.tg_chat_id if chat else None

    # У приваті в картки свій набір кнопок — той самий, що ставить
    # desk.open_card. Раніше тут поверталось None: дії жили на нижній
    # панелі, і картка була чистим текстом. Дії повернулись під картку,
    # а «Назад» ще вело до порожнечі — і виглядало це так, ніби кнопки
    # зникли назавжди.
    if query.message.chat.type == "private":
        return cards.card_actions(
            deal, await staff_repo.acting_of(session, query.from_user.id))

    board = await _board_of(session, query)
    return (cards.operator_keyboard(deal, client_id) if board == "OPERATOR"
            else cards.support_keyboard(deal, client_id))


@router.callback_query(F.data.startswith("back:"))
async def on_back(query: CallbackQuery, session: AsyncSession) -> None:
    """Повернення з меню на картку — тієї дошки, де натиснули."""
    deal = await deal_repo.get_by_id(session, int(query.data.split(":")[1]))
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return
    await query.message.edit_reply_markup(
        reply_markup=await _card_keyboard(session, deal, query))
    await query.answer()


@router.callback_query(F.data.startswith("flip:"))
async def on_flip(query: CallbackQuery, session: AsyncSession, bot: Bot) -> None:
    """Виправити напрямок, який система вгадала неправильно."""
    deal = await deal_repo.flip_direction(
        session, int(query.data.split(":")[1]), query.from_user.full_name
    )
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return

    await session.commit()
    await session.refresh(deal)
    await boards.sync(bot, session, deal)
    await session.commit()

    await _after_action(bot, session, query, deal)
    await query.answer("Направление развёрнуто")
    log.info("deal.direction_flipped", deal=deal.public_no, by=query.from_user.full_name)


@router.callback_query(F.data.startswith("task:"))
async def on_task_edit(query: CallbackQuery, session: AsyncSession) -> None:
    """Переписати завдання оператору — воно живе довше за один перехід."""
    deal = await deal_repo.get_by_id(session, int(query.data.split(":")[1]))
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return
    await _prompt(query, session, kind="task", deal=deal,
                  text=prompts.prompt_text(deal),
                  markup=prompts.prompt_markup())
    await query.answer("Напишите задачу оператору")


@router.callback_query(F.data.startswith("ask:"))
async def on_ask_reason(query: CallbackQuery, session: AsyncSession) -> None:
    """Дії, які потребують пояснення, спершу питають причину.

    Закрити угоду одним дотиком було б швидше, але тоді через місяць ніхто
    не скаже, чому саме вона закрита. Одне речення в момент дії коштує
    п'яти секунд і зберігає всю історію.
    """
    _, raw_id, target = query.data.split(":", 2)
    deal = await deal_repo.get_by_id(session, int(raw_id))
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return
    await _prompt(query, session, kind="reason", deal=deal, field=target,
                  text=prompts.reason_text(deal, target),
                  markup=prompts.reason_markup())
    await query.answer("Напишите причину")


# ── Правки даних ─────────────────────────────────────────────────────────
#
# Усі кнопки нижче міняють тільки клавіатуру або відкривають запит тексту.
# Жодна з них не пише в базу «за замовчуванням»: підменю, відкрите
# помилково, не має нічого змінювати.

@router.callback_query(F.data.startswith("edit:"))
async def on_edit_menu(query: CallbackQuery, session: AsyncSession) -> None:
    deal = await deal_repo.get_by_id(session, int(query.data.split(":")[1]))
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return
    await query.message.edit_reply_markup(reply_markup=cards.edit_menu(deal))
    await query.answer()


@router.callback_query(F.data.startswith("fld:"))
async def on_field(query: CallbackQuery, session: AsyncSession) -> None:
    """Запит нового значення поля."""
    _, raw_id, field = query.data.split(":", 2)
    deal = await deal_repo.get_by_id(session, int(raw_id))
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return
    if field not in EDITABLE_FIELDS:
        await query.answer("Это поле не редактируется", show_alert=True)
        return
    await _prompt(query, session, kind="field", deal=deal, field=field,
                  text=prompts.field_text(deal, field),
                  markup=prompts.field_markup(field))
    await query.answer(EDITABLE_FIELDS[field])


@router.callback_query(F.data.startswith("cmt:"))
async def on_comment_ask(query: CallbackQuery, session: AsyncSession) -> None:
    deal = await deal_repo.get_by_id(session, int(query.data.split(":")[1]))
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return
    await _prompt(query, session, kind="comment", deal=deal,
                  text=prompts.comment_text(deal),
                  markup=prompts.comment_markup())
    await query.answer("Напишите комментарий")


@router.callback_query(F.data.startswith("opm:"))
async def on_operation_ask(query: CallbackQuery, session: AsyncSession) -> None:
    """Стара кнопка «тип операції» з уже надісланих карток.

    Раніше вона питала номер зі списку. Тепер тип обирається кнопками,
    і ця веде туди ж — інакше картка, надіслана до зміни, мовчала б.
    """
    deal = await deal_repo.get_by_id(session, int(query.data.split(":")[1]))
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return
    await query.message.edit_reply_markup(reply_markup=cards.optype_menu(deal))
    await query.answer()


@router.callback_query(F.data.startswith("opt:"))
async def on_operation_set(query: CallbackQuery, session: AsyncSession,
                           bot: Bot) -> None:
    """Тип операції обрано кнопкою."""
    _, raw_id, value = query.data.split(":", 2)
    try:
        chosen = OperationType(value)
    except ValueError:
        await query.answer("Неизвестный тип", show_alert=True)
        return

    deal = await deal_repo.set_operation(
        session, int(raw_id), chosen, actor_name=query.from_user.full_name)
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return

    await session.commit()
    await session.refresh(deal)
    await boards.sync(bot, session, deal)
    await session.commit()

    # Спершу перемальовуємо саму картку — тип видно в її тексті, — і лише
    # потім повертаємо клавіатуру вибору: інакше людина бачить крапку
    # біля нового пункту, а рядок «Тип сделки» лишається старим.
    await _after_action(bot, session, query, deal)
    if cards.simple():
        # Простий режим: тип обрано — одразу назад до кнопок картки.
        # _after_action/boards.sync могли вже перемалювати картку з тими
        # самими кнопками — тоді Telegram каже «not modified», це не збій.
        try:
            await query.message.edit_reply_markup(
                reply_markup=await _card_keyboard(session, deal, query))
        except Exception as exc:  # noqa: BLE001
            if "not modified" not in str(exc):
                raise
    else:
        await query.message.edit_reply_markup(reply_markup=cards.optype_menu(deal))
    await query.answer(OPERATION_LABEL[chosen])
    log.info("deal.operation_set", deal=deal.public_no, to=chosen.value,
             by=query.from_user.full_name)


@router.callback_query(F.data.startswith("prm:"))
async def on_priority_menu(query: CallbackQuery, session: AsyncSession) -> None:
    """Стара кнопка «пріоритет» зі вже надісланих карток.

    Окремого екрана вибору більше немає — обидва рівні стоять просто в
    меню типу операції. Кнопка могла лишитись у картці, надісланій до
    зміни, тому ведемо її туди, де вибір тепер живе, замість того щоб
    мовчки нічого не зробити.
    """
    deal = await deal_repo.get_by_id(session, int(query.data.split(":")[1]))
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return
    await query.message.edit_reply_markup(reply_markup=cards.kind_menu(deal))
    await query.answer()


@router.callback_query(F.data.startswith("prio:"))
async def on_priority_set(query: CallbackQuery, session: AsyncSession, bot: Bot) -> None:
    _, raw_id, raw_value = query.data.split(":", 2)
    deal = await deal_repo.set_priority(session, int(raw_id), int(raw_value),
                                        actor_name=query.from_user.full_name)
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return
    await session.commit()
    await session.refresh(deal)
    await boards.sync(bot, session, deal)
    await session.commit()
    # Терміновість видно в тексті картки, а не в меню: без перемальовки
    # людина міняла пріоритет і не бачила жодної зміни, крім крапки біля
    # кнопки. Замовник просив, щоб зміна була видна одразу.
    await _after_action(bot, session, query, deal)
    await query.message.edit_reply_markup(reply_markup=cards.kind_menu(deal))
    await query.answer(PRIORITY_LABEL[int(raw_value)])
    log.info("deal.priority_set", deal=deal.public_no, to=int(raw_value),
             by=query.from_user.full_name)


@router.callback_query(F.data.startswith("rev:"))
async def on_review(query: CallbackQuery, session: AsyncSession, bot: Bot) -> None:
    """Сапорт відповів, чи клієнт лишив відгук."""
    _, raw_id, raw_value = query.data.split(":", 2)
    deal = await deal_repo.get_by_id(session, int(raw_id))
    if deal is None:
        await query.answer("Заявка не найдена", show_alert=True)
        return

    deal.review_left = raw_value == "1"
    await session.commit()
    await session.refresh(deal)
    await boards.sync(bot, session, deal)
    await session.commit()

    await query.answer("Отзыв есть" if deal.review_left else "Отметил: нужно запросить")
    log.info("deal.review", deal=deal.public_no, left=deal.review_left,
             by=query.from_user.full_name)
