"""Синхронізація картки задачі на обох дошках.

Одна дія міняє стан для двох команд одразу: коли оператор тисне «Зашли»,
сапорт має це побачити, не питаючи. Тому будь-яка зміна етапу проходить
через `sync` — а не через редагування того повідомлення, на якому натиснули.

Різниця принципова. Якщо оновлювати лише натиснуту картку, друга дошка
тихо відстає, і кожна команда дивиться у свою половину правди. Такі
розбіжності не падають і не логуються — просто одного дня хтось діє за
застарілими даними.
"""

from aiogram import Bot
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from fxcore.enums import ChatRole, DealStatus
from fxcore.logging import get_logger
from fxcore.models.chat import TgChat
from fxcore.models.deal import Deal
from fxcore.repositories import deal as deal_repo
from services.bot import cards, escalate, notify, routing

log = get_logger("bot.boards")

# З якого етапу задача з'являється на дошці операторів. Раніше — не треба:
# поки клієнт не заплатив, оператору нічого робити, а картка вже висіла б.
# Після згортання етапів статус більше не каже, чия задача. Оператор
# бачить її тоді, коли вона справді його: він узяв її сам або сапорт
# передав із текстом завдання.
def _at_operator_stage(deal: Deal) -> bool:
    return deal.at_operator and deal.status not in DealStatus.terminal()


def shown_to_operator(deal: Deal) -> bool:
    """Чи має задача бути на дошці операторів.

    Пауза окремо. ON_HOLD доступна з будь-якого етапу, і коли сапорт ставив
    на паузу задачу, яка до операторів ще не доходила, у них з'являлась
    картка невідомо звідки. Тому пауза показується операторам лише тоді,
    коли задача в них уже була — це видно по operator_card_msg_id.
    """
    if _at_operator_stage(deal):
        return True

    # «Оплачено» лишається в операторів, хоч заявка вже повернулась
    # сапорту. Причина в доказі: квитанція надіслана ВІДПОВІДДЮ на цю
    # картку, і прибравши картку, ми лишили б у групі відповідь на
    # видалене повідомлення — доказ без того, до чого він належить.
    #
    # Піде вона звідти разом з усіма іншими: через тиждень після
    # закриття заявки, прибиранням сторожа.
    if deal.status is DealStatus.PAID:
        return True
    # Пауза, проблема й консультація доступні з будь-якого етапу. Якщо
    # задача до операторів ще не доходила, показувати їм її не треба —
    # у них з'явилась би картка невідомо звідки. Ознака того, що доходила,
    # одна: картка в них уже є.
    return (deal.status in (DealStatus.ON_HOLD, DealStatus.PROBLEM,
                            DealStatus.CONSULTATION)
            and deal.operator_card_msg_id is not None)


async def _client_chat(session: AsyncSession, deal: Deal) -> TgChat | None:
    return (await session.execute(
        select(TgChat).where(TgChat.id == deal.chat_id)
    )).scalar_one_or_none()


async def sync(bot: Bot, session: AsyncSession, deal: Deal,
               *, bump: bool = False, list_bump: bool = False) -> None:
    """Привести дошки до стану задачі — і передати її оператору, якщо час.

    Передача тут, бо сюди сходяться всі зміни: створення заявки, крок,
    зміна типу. Коли черга доходить до кроку оператора, а заявки в нього
    ще немає, вона йде туди сама, без «Задача оператору» (див.
    opflow.auto_hand).
    """
    await _sync(bot, session, deal, bump=bump, list_bump=list_bump)
    from services.bot.handlers import opflow
    try:
        await opflow.auto_hand(bot, session, deal)
    except Exception as exc:  # noqa: BLE001
        log.error("boards.auto_hand_failed", deal=deal.public_no, error=str(exc))


async def _sync(bot: Bot, session: AsyncSession, deal: Deal,
                *, bump: bool = False, list_bump: bool = False) -> None:
    """Привести обидві дошки до поточного стану задачі.

    bump — перенести картку сапортів униз чату замість редагування на місці.
    Потрібно там, де людина щойно щось зробила й дивиться в кінець стрічки:
    оновлена картка внизу замінює собою окреме повідомлення «готово».
    Одне повідомлення на задачу замість чотирьох.
    """
    chat = await _client_chat(session, deal)
    title = chat.title if chat else "—"
    client_id = chat.tg_chat_id if chat else None

    await deal_repo.ensure_source_msg(session, deal)

    # «Проблема» й «Консультация» — це виклик по допомогу, а не позначка.
    # Кличемо тут, бо сюди сходяться всі зміни стану; повторів не буде —
    # рішення приймається за deal.escalated_at, див. escalate.
    await escalate.maybe(
        bot, session, deal, title,
        cards.chat_link(client_id, deal.source_msg_tg_id) if client_id else None)

    # Коментарі потрібні обом дошкам, тому читаємо один раз тут, а не
    # всередині кожного render_*: рендер лишається чистою функцією, яку
    # можна перевірити без бази.
    notes = await deal_repo.comments(session, deal.id, limit=cards.COMMENTS_SHOWN)

    # ── Дошка сапортів ──────────────────────────────────────────────────────
    support = await routing.board_id(session, ChatRole.SUPPORT)
    if support:
        closed = deal.status in DealStatus.terminal()
        text = (cards.render_collapsed(deal, title) if closed
                else cards.render_support(deal, title, notes))
        markup = (cards.review_keyboard(deal) if closed
                  else cards.support_keyboard(deal, client_id))

        # Чи була картка до цього виклику. Без цього прапорця bump на
        # закритій задачі видаляв стару картку й не слав нову: умова нижче
        # забороняє створювати картки для вже закритих задач, і після
        # видалення падала саме в неї. Ззовні це виглядало так, ніби бот
        # проковтнув задачу разом із причиною, яку щойно написала людина.
        had_card = deal.support_card_msg_id is not None

        if had_card and bump:
            # стару картку прибираємо, нову шлемо вниз — інакше в чаті
            # лишиться два описи однієї задачі
            await notify.delete(bot, support, deal.support_card_msg_id)
            deal.support_card_msg_id = None

        if deal.support_card_msg_id:
            ok = await notify.edit(bot, support, deal.support_card_msg_id,
                                   text, markup, deal.public_no)
            if ok:
                await deal_repo.set_card_ref(session, deal.id, deal.support_card_msg_id)
            else:
                # картку могли видалити руками — надсилаємо нову замість того,
                # щоб мовчки лишити дошку без задачі
                msg_id = await notify.send(bot, support, text, markup, deal.public_no)
                if msg_id:
                    await deal_repo.set_card_ref(session, deal.id, msg_id)
        elif not closed or had_card:
            # not closed — звичайна нова задача.
            # had_card — картка щойно була і її прибрав bump: закрита задача
            # має лишити по собі згорнутий рядок, а не порожнє місце.
            msg_id = await notify.send(bot, support, text, markup, deal.public_no)
            if msg_id:
                await deal_repo.set_card_ref(session, deal.id, msg_id)

        if closed and deal.collapsed_at is None:
            from datetime import datetime, timezone
            deal.collapsed_at = datetime.now(timezone.utc)

    # ── Відкриті картки в приваті ───────────────────────────────────────────
    #
    # Дошки оновлювались, а картка, яку людина тримає відкритою в
    # особистому чаті з ботом, — ні. Оператор записав крок, хід перейшов
    # до сапорта, а в сапорта перед очима лишалась стара картка зі старим
    # кроком. Саме туди людина дивиться найчастіше.
    from services.bot import desk
    await desk.refresh_cards(bot, session, deal)

    # ── Дошка операторів ────────────────────────────────────────────────────
    operator = await routing.board_id(session, ChatRole.OPERATOR)
    if not operator:
        await _sync_lists(bot, session, list_bump)
        return

    async def _done():
        await _sync_lists(bot, session, list_bump)

    # Оператор зробив усі свої кроки (або заявку закрито) — його картка
    # згортається в один рядок, а під нею одним повідомленням лишається
    # усе про задачу. Дошка не росте, а потрібне не губиться.
    if deal.operator_card_msg_id and (
            cards.operator_finished(deal)
            or deal.status in DealStatus.terminal()):
        # Одне повідомлення на всю задачу: згорнутий рядок, а під ним у
        # тій самій картці — підсумок. Усе службове навколо прибираємо.
        finished = (deal.status is DealStatus.DONE
                    or cards.operator_finished(deal))
        text = (cards.operator_summary(deal, title, notes) if finished
                else cards.render_operator_collapsed(deal, title))
        await notify.edit(bot, operator, deal.operator_card_msg_id, text,
                          None, deal.public_no)
        old = (deal.requisites or {}).get("_op_summary")
        if old:
            # Окремий підсумок зі старої версії — тепер він у самій картці.
            await notify.delete(bot, operator, int(old))
            deal.requisites = {k: v for k, v in (deal.requisites or {}).items()
                               if k != "_op_summary"}
        if (deal.requisites or {}).get(TRACK):
            await purge(bot, deal)
        await session.commit()
        await _done()
        return

    if not shown_to_operator(deal):
        # Задача не в зоні операторів. Далі важливо розрізняти два випадки,
        # бо виглядають вони однаково, а означають протилежне.
        if not deal.operator_card_msg_id:
            await _done()
            return

        if deal.status in DealStatus.terminal():
            # Закрита — згортаємо в один рядок. Слід лишається: оператор
            # брав у ній участь, і в історії дошки це видно.
            await notify.edit(bot, operator, deal.operator_card_msg_id,
                              cards.render_collapsed(deal, title), None, deal.public_no)
            # Кнопку відгуку показуємо тільки сапортам: питання про
            # враження клієнта — їхня частина роботи, а не оператора.
            await _done()
            return

        # Відкрита, але повернулась до сапортів — прибираємо з дошки зовсім.
        # Згортати не можна: згорнутий рядок виглядає як закрита справа, і
        # оператор бачив би «виконану» задачу, яка насправді в роботі.
        await notify.delete(bot, operator, deal.operator_card_msg_id)
        deal.operator_card_msg_id = None
        log.info("boards.operator_card_removed", deal=deal.public_no,
                 status=deal.status.value)
        await _done()
        return

    text = cards.render_operator(deal, title, notes)
    markup = cards.operator_keyboard(deal, client_id)

    if deal.operator_card_msg_id:
        ok = await notify.edit(bot, operator, deal.operator_card_msg_id,
                               text, markup, deal.public_no)
        if ok:
            await _done()
            return
    msg_id = await notify.send(bot, operator, text, markup, deal.public_no)
    if msg_id:
        await deal_repo.set_card_ref(session, deal.id, msg_id, board="operator")

    await _sync_lists(bot, session, list_bump)


TRACK = "_board_msgs"


def track(deal: Deal, chat_id: int, msg_id: int | None) -> None:
    """Запам'ятати службове повідомлення бота по цій заявці.

    Коли картка оператора згортається, усе це прибирається: лишається
    одна згорнута картка з підсумком. Пінги, «отправлено клиенту»,
    реквізити моноширинним, файли — усе вже є в підсумку.
    """
    if not msg_id:
        return
    rows = list((deal.requisites or {}).get(TRACK) or [])
    rows.append([int(chat_id), int(msg_id)])
    deal.requisites = {**(deal.requisites or {}), TRACK: rows[-200:]}


async def purge(bot: Bot, deal: Deal) -> int:
    """Прибрати всі запам'ятовані службові повідомлення заявки."""
    rows = list((deal.requisites or {}).get(TRACK) or [])
    gone = 0
    for chat_id, msg_id in rows:
        if await notify.delete(bot, chat_id, msg_id):
            gone += 1
    req = {k: v for k, v in (deal.requisites or {}).items() if k != TRACK}
    # Пінг під карткою теж серед них — забуваємо й про нього.
    deal.requisites = {k: v for k, v in req.items() if not k.startswith("_ping_")}
    return gone


async def _summary(bot: Bot, session: AsyncSession, board: int, deal: Deal,
                   title: str, notes) -> None:
    """Підсумок задачі під згорнутою карткою — один раз."""
    if (deal.requisites or {}).get("_op_summary"):
        return
    try:
        msg = await bot.send_message(
            board, cards.operator_summary(deal, title, notes),
            reply_to_message_id=deal.operator_card_msg_id,
            disable_web_page_preview=True)
    except Exception as exc:  # noqa: BLE001
        log.error("boards.summary_failed", deal=deal.public_no, error=str(exc))
        return
    deal.requisites = {**(deal.requisites or {}), "_op_summary": msg.message_id}
    await session.commit()


async def _sync_lists(bot: Bot, session: AsyncSession, bump: bool) -> None:
    """Постійний список на дошках показує те саме, що й картки.

    Викликається з кожного виходу sync, а не з одного місця в кінці:
    у функції кілька ранніх return, і пропущений виклик означав би
    список, який мовчки розходиться з картками. Таку розбіжність ніхто
    не помітить одразу — і саме тому вона найдорожча.
    """
    from services.bot import board_list, desk

    await board_list.refresh_both(bot, session, bump=bump)
    # Особисті дошки в приваті — те саме, але на людину. Поки групові
    # дошки живі, оновлюємо обидва місця: інакше під час переходу одна
    # з них мовчки відставала б.
    await desk.refresh_all(bot, session, bump=bump)
