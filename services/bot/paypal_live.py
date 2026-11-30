"""Прием PayPal наживо: повідомлення чату клієнта → позначки в пачці.

Розбір тексту — у fxcore/paypal.py, тут лише те, що торкається бази й
Telegram: знайти чи завести пачку дня, поставити позначку, оновити
картку й покликати оператора.

Викликається на КОЖНЕ повідомлення чату клієнта одразу при збереженні, а
не з вікна аналізу. Вікно бачить лише останні хвилини й обмежену кількість
реплік, а за день у PayPal-чаті набирається сотня: блоки платників,
посилання, підтвердження, суми. Пропущене посилання — це платник, що
навіки висить «ждём ссылку».

Повідомлення, яке стало частиною пачки, позначається PAYPAL і в звичайне
розпізнавання не йде: інакше з кожного блоку платника виростала б ще й
окрема заявка «Прием PayPal» на одну людину.
"""

from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from aiogram import Bot
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from fxcore import flow, oprecord, paypal
from fxcore.enums import DealStatus, OperationType, PaymentMethod, StaffRole
from fxcore.logging import get_logger
from fxcore.models.chat import TgChat
from fxcore.models.deal import Deal
from fxcore.repositories import deal as deal_repo

log = get_logger("bot.paypal")

KYIV = ZoneInfo("Europe/Kyiv")
GATE = "PAYPAL"

# Скільки днів назад шукати платника. «На рассмотрении» буває й тиждень,
# із запасом — три.
LOOKBACK_DAYS = 21

TASK_TEXT = "PayPal: сделайте ссылку Payoneer для каждого плательщика."


def _today() -> str:
    return datetime.now(KYIV).strftime("%Y-%m-%d")


async def _recent(session: AsyncSession, chat_id: int) -> list[Deal]:
    edge = datetime.now(timezone.utc) - timedelta(days=LOOKBACK_DAYS)
    rows = (await session.execute(
        select(Deal).where(
            Deal.chat_id == chat_id,
            Deal.operation_type == OperationType.IN_PAYPAL,
            Deal.created_at >= edge,
            Deal.requisites.has_key("_payers"),
        ).order_by(Deal.id)
    )).scalars()
    return list(rows)


def _collecting(deal: Deal) -> bool:
    """Пачка ще збирається: не закрита й до виплати не дійшла."""
    if deal.status in DealStatus.terminal():
        return False
    step = (deal.requisites or {}).get("_step") or "links"
    return step in paypal.BEFORE_PAYOUT


class _Work:
    """Пачки чату з копіями платників. Пишемо назад лише змінені."""

    def __init__(self, deals: list[Deal]):
        self.deals = deals
        self.payers = {d.id: copy.deepcopy((d.requisites or {}).get("_payers") or [])
                       for d in deals}
        self.changed: set[int] = set()
        self.new_payers: dict[int, int] = {}
        self.created: set[int] = set()

    def all(self) -> list[tuple[Deal, dict]]:
        return [(d, p) for d in self.deals for p in self.payers[d.id]]

    def flat(self) -> list[dict]:
        return [p for _, p in self.all()]

    def owner(self, payer: dict) -> Deal:
        return next(d for d, p in self.all() if p is payer)

    def keys(self) -> set[str]:
        return {p.get("key") for p in self.flat()}


async def _last_tariff(session: AsyncSession, chat_id: int
                       ) -> tuple[Decimal, bool]:
    """Тариф останньої пачки PayPal цього чату, який поставила людина."""
    if session is None:          # перевірка без бази (check_paypal)
        return paypal.DEFAULT_TARIFF, False
    row = (await session.execute(
        select(Deal.tariff).where(
            Deal.chat_id == chat_id,
            Deal.operation_type == OperationType.IN_PAYPAL,
            Deal.tariff.is_not(None),
            Deal.requisites[paypal.TARIFF_SET].astext == "true",
        ).order_by(Deal.id.desc()).limit(1))).scalar_one_or_none()
    if row is None:
        return paypal.DEFAULT_TARIFF, False
    return Decimal(row), True


async def set_tariff(session: AsyncSession, deal, pct: Decimal) -> None:
    """Людина поставила тариф пачці: запамʼятати й перерахувати виплату."""
    deal.tariff = abs(Decimal(pct))
    deal.requisites = {**(deal.requisites or {}), paypal.TARIFF_SET: True}
    payers = (deal.requisites or {}).get("_payers") or []
    deal.to_amount = _positive(paypal.payout(payers, deal.tariff))
    await deal_repo._lock(session, deal.id, "tariff", None)


async def _batch_for_today(session: AsyncSession, chat: TgChat, work: _Work,
                           row) -> Deal:
    """Пачка сьогоднішнього дня, яка ще збирається, або нова."""
    today = _today()
    for d in reversed(work.deals):
        if (d.requisites or {}).get("_pp_day") == today and _collecting(d):
            return d

    stamp = datetime.now(timezone.utc).strftime("%H%M%S")
    # Тариф — як у попередній пачці цього клієнта, якщо там його хтось
    # поставив. Доти кожна пачка починалась із 2%, хоч у клієнта 1,5%.
    tariff, known = await _last_tariff(session, chat.id)
    deal = await deal_repo.create(
        session,
        chat_id=chat.id,
        thread_key=f"paypal:{today}:{stamp}",
        status=DealStatus.NEW,
        operation_type=OperationType.IN_PAYPAL,
        review_reasons=[],
        confidence_score=Decimal("1"),
        created_by_ai=True,
        tariff=tariff,
        from_currency="USD",
        from_method=PaymentMethod.PAYPAL,
        to_currency="USDT",
        requisites={"_payers": [], "_pp_day": today, "_step": "check",
                    **({paypal.TARIFF_SET: True} if known else {})},
        ai_summary="Прием PayPal — пачка плательщиков за день",
        first_message_id=row.id,
        source_msg_tg_id=row.tg_message_id,
    )
    await deal_repo.add_revision(session, deal, {"created": "PayPal, пачка дня"},
                                 "RULE")
    work.deals.append(deal)
    work.payers[deal.id] = []
    work.created.add(deal.id)
    log.info("paypal.batch_created", deal=deal.public_no, chat=chat.tg_chat_id)
    return deal


async def _replied_text(session: AsyncSession, chat_id: int,
                        tg_id: int | None) -> str:
    if tg_id is None:
        return ""
    from fxcore.models.message import TgMessage
    return (await session.execute(
        select(TgMessage.text).where(TgMessage.chat_id == chat_id,
                                     TgMessage.tg_message_id == tg_id)
    )).scalar_one_or_none() or ""


async def on_message(bot: Bot, session: AsyncSession, chat: TgChat, row, *,
                     staff: bool) -> bool:
    """Застосувати повідомлення до пачок. True — воно належить PayPal.

    chat і row — прості значення (id, tg_chat_id, title / id,
    tg_message_id, reply_to_tg_id, text), а не ORM-об'єкти: пачка працює у
    власній сесії, і об'єкти з чужої сесії тут читати не можна.
    """
    text = row.text or ""
    if not text.strip():
        return False


    work = _Work(await _recent(session, chat.id))
    mine = False

    if not staff:
        mine |= await _client(session, chat, work, row, text)
    else:
        mine |= await _ours(session, chat, work, row, text)

    if work.changed:
        await _save(bot, session, chat, work)
    return mine


async def _client(session, chat, work: _Work, row, text: str) -> bool:
    """Повідомлення клієнта: нові платники, підтвердження, «отменился»."""
    found = paypal.parse_payers(text)
    if found:
        batch = await _batch_for_today(session, chat, work, row)
        have = work.keys()
        for i, (name, amount) in enumerate(found):
            key = f"{row.tg_message_id}:{i}"
            if key in have:
                continue
            work.payers[batch.id].append({
                "key": key, "name": name, "amount": str(amount),
                "msg": row.tg_message_id, "state": ""})
            work.changed.add(batch.id)
            work.new_payers[batch.id] = work.new_payers.get(batch.id, 0) + 1
        return True

    token = paypal.parse_confirmation(text)
    if token:
        payer = paypal.by_link(work.flat(), token)
        if payer is None:
            return False
        if payer.get("paid_msg") != row.tg_message_id:
            payer["paid_msg"] = row.tg_message_id
            work.changed.add(work.owner(payer).id)
        return True

    state = paypal.parse_state(text)
    if state and row.reply_to_tg_id:
        payer = paypal.by_message(work.flat(), row.reply_to_tg_id)
        if payer is not None and not payer.get("got"):
            if payer.get("state") != state:
                payer["state"] = state
                work.changed.add(work.owner(payer).id)
            return True
    return False


async def _ours(session, chat, work: _Work, row, text: str) -> bool:
    """Повідомлення наших: посилання, «2217,2 John Smith», «отбило»."""
    mine = False
    payers = work.flat()

    # ── посилання ──
    given = {p.get("link") for p in payers}
    for token in paypal.link_tokens(text):
        target = None
        if row.reply_to_tg_id:
            p = paypal.by_message(payers, row.reply_to_tg_id)
            if p is not None and not p.get("link"):
                target = p
        # Посилання вже в когось є. Без відповіді — це повтор, не чіпаємо.
        # Але відповідь на конкретного платника без посилання — пряма
        # вказівка: досі вона губилась, якщо те саме посилання (скажімо,
        # тестове TEST1) колись уже дали іншому платнику.
        if token in given and target is None:
            mine = True
            continue
        if target is None:
            # Без відповіді — першому в черзі, хто ще без посилання. Так
            # оператори й видають: зверху вниз.
            target = next((p for d, p in work.all() if _collecting(d)
                           and not p.get("link")
                           and p.get("state") != "failed"), None)
        if target is None:
            continue
        target["link"] = token
        target["link_msg"] = row.tg_message_id
        given.add(token)
        work.changed.add(work.owner(target).id)
        mine = True

    # ── зайшло ──
    lines = paypal.parse_arrived(text)
    if not lines and oprecord.is_plus(text) and row.reply_to_tg_id:
        # «+» відповіддю на платника (дані, посилання чи «оплатил») —
        # зайшла вся заявлена ним сума.
        p = paypal.by_message(payers, row.reply_to_tg_id)
        if p is None:
            replied = await _replied_text(session, chat.id, row.reply_to_tg_id)
            p = paypal.by_link(payers, paypal.parse_confirmation(replied))
        if p is not None and not p.get("got"):
            lines = [(paypal.money(p["amount"]), "")]
    for value, name in lines:
        payer = None
        if row.reply_to_tg_id and len(lines) == 1:
            payer = paypal.by_message(payers, row.reply_to_tg_id)
            if payer is None:
                # Відповідь на підтвердження клієнта, якого бот не
                # прив'язав (скажімо, без посилання), — тоді за ім'ям у
                # ньому.
                replied = await _replied_text(session, chat.id, row.reply_to_tg_id)
                token = paypal.parse_confirmation(replied)
                payer = paypal.by_link(payers, token)
            if payer is not None and name and \
                    paypal.same_person(payer["name"], name) < paypal.NAME_MATCH:
                payer = None
        if payer is None and name:
            payer = paypal.by_name(payers, name)
        if payer is None:
            log.info("paypal.arrived_unmatched", chat=chat.tg_chat_id,
                     name=name, value=str(value))
            continue
        mine = True
        if payer.get("got_msg") == row.tg_message_id and \
                paypal.money(payer.get("got")) == value:
            continue
        payer["got"] = str(value)
        payer["got_msg"] = row.tg_message_id
        payer["state"] = ""
        await _maybe_move(session, chat, work, payer, row)

    # ── «на рассмотрении», «отбило» ──
    state = paypal.parse_state(text)
    if state and not lines and row.reply_to_tg_id:
        payer = paypal.by_message(payers, row.reply_to_tg_id)
        if payer is None:
            replied = await _replied_text(session, chat.id, row.reply_to_tg_id)
            payer = paypal.by_link(payers, paypal.parse_confirmation(replied))
        if payer is not None and not payer.get("got"):
            mine = True
            if payer.get("state") != state:
                payer["state"] = state
                work.changed.add(work.owner(payer).id)
    return mine


async def _maybe_move(session, chat, work: _Work, payer: dict, row) -> None:
    """Зайшло в платника, чия пачка вже виплачена, — у пачку сьогодні.

    «На рассмотрении» буває кілька днів. Пачку того дня тим часом
    виплатили й закрили, а гроші прийшли сьогодні — і платити їх треба
    сьогоднішньою виплатою. Так звіряє й бухгалтер у своєму #calc.
    """
    owner = work.owner(payer)
    work.changed.add(owner.id)
    if _collecting(owner):
        return
    today = await _batch_for_today(session, chat, work, row)
    work.payers[owner.id].remove(payer)
    payer["moved_from"] = owner.public_no
    work.payers[today.id].append(payer)
    work.changed.add(today.id)
    log.info("paypal.moved", payer=payer["name"], src=owner.public_no,
             dst=today.public_no)


def _positive(v: Decimal) -> Decimal | None:
    """Сума для колонки заявки: нуль у базі заборонено (ck_*_amount > 0).

    Поки нічого не зайшло, «до виплати» дорівнює нулю — і саме на цьому
    впав перший запуск: база відкинула to_amount = 0.00. Порожньо тут
    чесніше за нуль: суми ще немає, а не «нуль доларів».
    """
    return v if v and v > 0 else None


def apply(deal, payers: list[dict]) -> tuple[str, str]:
    """Перенести стан платників на заявку. Повертає крок до й після.

    Без бази й без Telegram — щоб саме це, а не підставну копію, можна
    було прогнати в перевірці проти обмежень таблиці deals.
    """
    deal.requisites = {**(deal.requisites or {}), "_payers": payers}
    deal.from_amount = _positive(paypal.claimed(payers))
    deal.from_currency = "USD"
    deal.to_currency = "USDT"
    deal.to_amount = _positive(paypal.payout(payers, deal.tariff))

    before = (deal.requisites or {}).get("_step") or "check"
    after = before
    # На кроці перевірки бот нічого не рухає: його рухає сапорт кнопкою.
    # Крім випадку, коли сапорт віддав пачку звичайною «Задача оператору»
    # замість кнопки кроку: задача вже в оператора, і стояти на перевірці
    # далі означало б, що посилання ніколи не зрушать пачку.
    movable = before in paypal.MOVABLE or (
        before == "check" and bool(getattr(deal, "operator_task_text", None)))
    if movable:
        after = paypal.target_step(payers)
        if after != before:
            flow.jump(deal, after)
    return before, after


async def _save(bot: Bot, session: AsyncSession, chat: TgChat,
                work: _Work) -> None:
    from services.bot import boards
    from services.bot.handlers import opflow

    for deal in work.deals:
        if deal.id not in work.changed:
            continue
        payers = work.payers[deal.id]
        before, after = apply(deal, payers)

        deal.revision += 1
        deal.last_activity_at = datetime.now(timezone.utc)
        await session.commit()
        await session.refresh(deal)
        await boards.sync(bot, session, deal, list_bump=deal.id in work.created)
        await session.commit()

        if deal.id in work.created:
            # Нова пачка — спершу сапорту: перевірити, що бот прочитав.
            await opflow._call(
                bot, session, StaffRole.SUPPORT,
                f"🆕 <b>{deal.public_no}</b> · {chat.title or '—'} · PayPal\n"
                f"<i>Проверьте тариф и плательщиков и нажмите «✅ Всё "
                f"верно, передать оператору».</i>\n"
                f"Открыть: /fx_find {deal.public_no}")
        elif work.new_payers.get(deal.id) and after != "check":
            await opflow._ping(bot, session, deal, StaffRole.OPERATOR,
                               f"новые плательщики: {work.new_payers[deal.id]}, "
                               f"нужны ссылки")
        if after == "payout" and before != "payout":
            await opflow._call(
                bot, session, StaffRole.OPERATOR,
                f"💸 <b>{deal.public_no}</b> · PayPal: можно выплачивать "
                f"{paypal.fmt(deal.to_amount)} USDT\n"
                f"Открыть: /fx_find {deal.public_no}")
        log.info("paypal.updated", deal=deal.public_no, step=after,
                 payers=len(payers), arrived=str(paypal.arrived(payers)))


# ── дії людей над пачкою ──────────────────────────────────────────────

async def hand_over(bot: Bot, session: AsyncSession, deal, *, who: str,
                    nick: str | None = None, uid: int | None = None) -> None:
    """Сапорт перевірив платників — пачка йде оператору.

    Та сама передача, що й кнопкою «Задача оператору»: задача з текстом,
    повідомлення операторам, картка на їхній дошці. Крок після цього
    ставить сам стан платників — зазвичай «потрібні посилання», але якщо
    оператор встиг їх дати ще під час перевірки, пачка піде далі.
    """
    from services.bot import boards, escalate

    await deal_repo.hand_to_operator(session, deal, TASK_TEXT, actor_name=who,
                                     actor_nick=nick, actor_uid=uid)
    payers = (deal.requisites or {}).get("_payers") or []
    flow.jump(deal, "links")
    apply(deal, payers)
    deal.revision += 1
    await session.commit()
    await session.refresh(deal)
    await boards.sync(bot, session, deal)
    await session.commit()

    chat = await boards._client_chat(session, deal)
    await escalate.to_operator(bot, session, deal,
                               chat.title if chat else "—", who)
    log.info("paypal.handed_over", deal=deal.public_no, by=who,
             payers=len(payers))


def fix_prompt(deal) -> str:
    """Питання для правки списку: поточні рядки, які можна скопіювати."""
    payers = (deal.requisites or {}).get("_payers") or []
    rows = "\n".join(f"{p['name']} — {paypal.fmt(paypal.money(p['amount']))}"
                     for p in payers) or "—"
    return (f"✏️ <b>{deal.public_no}</b> · плательщики\n"
            f"<i>Пришлите список целиком, по строке на плательщика: имя и "
            f"сумма. Удобно скопировать текущий, исправить и отправить:</i>\n"
            f"<code>{rows}</code>\n"
            f"<i>Тех, кого нет в новом списке, бот уберёт. Ссылки и отметки у "
            f"тех, кто остался, сохранятся.</i>")


def fix(deal, text: str) -> str | None:
    """Применить список сапорта. Порожньо — получилось, иначе текст ошибки."""
    rows, bad = paypal.parse_fix(text)
    if bad:
        return ("Не разобрал строки: " + "; ".join(f"«{b}»" for b in bad[:3])
                + ". Нужно: имя латиницей и сумма, например «John Smith 1500».")
    if not rows:
        return "Список пустой. Чтобы убрать заявку целиком, нажмите «Удалить заявку»."
    stamp = datetime.now(timezone.utc).strftime("%H%M%S")
    payers = paypal.apply_fix((deal.requisites or {}).get("_payers") or [], rows,
                              stamp)
    apply(deal, payers)
    deal.revision += 1
    return None


def links_from_card(deal, text: str, tg_id: int | None) -> int:
    """Посилання, які оператор написав прямо в картку, а не в чат клієнта.

    Обидва шляхи природні: оператор може відповісти платнику в чаті, а
    може відповісти на картку. Другий раніше лягав звичайним коментарем,
    і в таблиці платників посилання так і не з'являлось.
    Роздаємо по черзі тим, у кого посилання ще немає. Повертає, скільки.
    """
    payers = [dict(p) for p in (deal.requisites or {}).get("_payers") or []]
    given = {p.get("link") for p in payers}
    n = 0
    for token in paypal.link_tokens(text):
        if token in given:
            continue
        target = next((p for p in payers if not p.get("link")
                       and p.get("state") != "failed"), None)
        if target is None:
            break
        target["link"] = token
        target["link_msg"] = tg_id
        given.add(token)
        n += 1
    if n:
        apply(deal, payers)
    return n
