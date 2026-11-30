"""Доступ до угод. Уся робота з deals — тільки тут."""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from decimal import Decimal

from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from fxcore.enums import (
    EDITABLE_FIELDS,
    STATUS_SHORT,
    PRIORITY_CRITICAL,
    SILENT_HOURS,
    DealStatus,
    OperationType,
    next_stage,
)
from fxcore.models.deal import (
    Deal,
    DealComment,
    DealFieldSource,
    DealMessage,
    DealRevision,
)
from fxcore import clients
from fxcore.logging import get_logger
from fxcore.models.chat import TgChat
from fxcore.models.message import TgMessage

log = get_logger("repo.deal")

OPEN = tuple(s.value for s in DealStatus.open_statuses())


async def get_open(session: AsyncSession, chat_id: int, thread_key: str) -> Deal | None:
    """Відкрита угода по чату й гілці. Блокує рядок до кінця транзакції."""
    res = await session.execute(
        select(Deal)
        .where(
            Deal.chat_id == chat_id,
            Deal.thread_key == thread_key,
            Deal.status.in_(OPEN),
        )
        .with_for_update()
    )
    return res.scalar_one_or_none()


async def last_closed(session: AsyncSession, chat_id: int) -> Deal | None:
    """Остання завершена угода чату — зразок для «еще раз так же».

    Беремо саме DONE, а не будь-яку закриту: відхилена угода не була угодою,
    повторювати її параметри безглуздо.
    """
    res = await session.execute(
        select(Deal)
        .where(Deal.chat_id == chat_id, Deal.status == DealStatus.DONE)
        .order_by(Deal.closed_at.desc())
        .limit(1)
    )
    return res.scalar_one_or_none()


async def open_from_messages(session: AsyncSession, message_ids: list[int],
                             *, exclude: int | None = None) -> Deal | None:
    """Відкрита задача, зібрана з цих повідомлень. Найсвіжіша, якщо кілька.

    Потрібна там, де ключ гілки ненадійний. Гілка нової заявки будується
    з id повідомлення-приводу, а привід зсувається щоразу, коли клієнт
    дописує репліку, — і та сама заявка заводилася б знову й знову.
    Прив'язка повідомлень до задачі, навпаки, не зсувається: повідомлення
    належить одній задачі й лишається за нею.
    """
    if not message_ids:
        return None
    q = (select(Deal)
         .join(DealMessage, DealMessage.deal_id == Deal.id)
         .where(DealMessage.message_id.in_(message_ids),
                Deal.status.in_(OPEN))
         .order_by(Deal.id.desc())
         .limit(1))
    if exclude is not None:
        q = q.where(Deal.id != exclude)
    return (await session.execute(q)).scalars().first()


async def has_open_in_chat(session: AsyncSession, chat_id: int) -> bool:
    """Чи йде в цьому чаті розмова про незакриту угоду.

    Пачки PayPal не рахуються: вони живуть своїм ходом (paypal_live), і
    відкрита пачка не означає, що кожне «добрий день» — уточнення до
    заявки. Інакше весь день, поки пачка збирається, поріг розпізнавання
    в чаті стояв би м'який, і з балачки виростали б заявки.
    """
    res = await session.execute(
        select(Deal.id).where(Deal.chat_id == chat_id, Deal.status.in_(OPEN),
                              ~Deal.thread_key.startswith("paypal:")).limit(1)
    )
    return res.scalar_one_or_none() is not None


async def open_in_chat(session: AsyncSession, chat_id: int) -> list[Deal]:
    """Усі незакриті задачі чату — для діагностики через /fx_status."""
    res = await session.execute(
        select(Deal)
        .where(Deal.chat_id == chat_id, Deal.status.in_(OPEN))
        .order_by(Deal.id)
    )
    return list(res.scalars())


async def all_open(session: AsyncSession) -> list[Deal]:
    """Усі незакриті задачі системи. Потрібні при заміні бота: картки
    доведеться видати заново, і пропустити хоч одну не можна."""
    res = await session.execute(
        select(Deal).where(Deal.status.in_(OPEN)).order_by(Deal.id)
    )
    return list(res.scalars())


async def get_by_id(session: AsyncSession, deal_id: int) -> Deal | None:
    res = await session.execute(select(Deal).where(Deal.id == deal_id))
    return res.scalar_one_or_none()


async def by_ids(session: AsyncSession, ids) -> list[Deal]:
    """Пачка заявок одним запитом.

    Потрібно там, де на руках сотня рахунків і в кожного своя заявка:
    окремий запит на кожну перетворив би переливання журналу на хвилини
    очікування.
    """
    wanted = {i for i in ids if i}
    if not wanted:
        return []
    res = await session.execute(select(Deal).where(Deal.id.in_(wanted)))
    return list(res.scalars())


async def create(session: AsyncSession, **fields) -> Deal:
    deal = Deal(**fields)
    session.add(deal)
    await session.flush()      # щоб отримати id і public_no від тригера
    await session.refresh(deal)
    return deal


async def delete(session: AsyncSession, deal: Deal) -> str:
    """Видалити заявку. Повертає номер, який вона займала.

    Номер звільняється лише тоді, коли він останній за день. Заповнювати
    дірки в середині не можна: номер уже могли записати в 1С, назвати
    клієнту чи згадати в чаті, і тоді той самий рядок означав би дві
    різні справи. Останній же ще нікуди не пішов — його видаляють одразу
    після того, як бот завів зайве.

    Усе зв'язане (повідомлення, ревізії, коментарі) піде за нею через
    ON DELETE CASCADE; вкладення й відкриті картки лише відв'яжуться.
    """
    no = deal.public_no
    day, _, seq = (no or "").partition("-")

    await session.delete(deal)
    await session.flush()

    if day.isdigit() and seq.isdigit():
        res = await session.execute(text(
            "UPDATE deal_daily_seq SET last_no = last_no - 1 "
            "WHERE to_char(day, 'DDMMYY') = :d AND last_no = :n"
        ), {"d": day, "n": int(seq)})
        if res.rowcount:
            log.info("deal.number_freed", deal=no)

    log.warning("deal.deleted", deal=no)
    return no


async def hand_back(session: AsyncSession, deal: Deal, *,
                    actor_name: str) -> None:
    """Оператор віддає заявку сапорту.

    Доручення не стираємо — воно лишається на картці, за ним звіряють,
    чи зробили саме те, що просили. Ставимо лише час повернення.
    """
    deal.back_to_support_at = datetime.now(timezone.utc)
    deal.last_activity_at = deal.back_to_support_at
    deal.revision += 1
    await add_revision(session, deal, {"вернул саппорту": actor_name}, "HUMAN")
    log.info("deal.back_to_support", deal=deal.public_no, by=actor_name)


async def hand_to_operator(session: AsyncSession, deal: Deal, text: str,
                           *, actor_name: str,
                           actor_nick: str | None = None,
                           actor_uid: int | None = None) -> None:
    """Сапорт передає заявку оператору — уперше або знову.

    Скидання позначки повернення тут обов'язкове: без нього заявка,
    яку оператор колись віддав, лишалась би «в сапорта» назавжди, і
    друга передача нічого б не змінила.
    """
    deal.operator_task_text = text[:2000]
    deal.back_to_support_at = None
    # Новий захід до оператора — попередній його результат («выполнил»,
    # «не смог») більше не актуальний.
    deal.requisites = {k: v for k, v in (deal.requisites or {}).items()
                       if k != "_op_result"}
    mark = {}
    if actor_nick:
        mark["_support_nick"] = actor_nick
    if actor_uid:
        mark["_support_uid"] = actor_uid
    if mark:
        deal.requisites = {**(deal.requisites or {}), **mark}
    deal.revision += 1
    await add_revision(session, deal, {"задача оператору": text[:200],
                                       "by": actor_name}, "HUMAN")


async def create_manual(session: AsyncSession, *, chat_id: int,
                        actor_name: str, tg_user_id: int | None) -> Deal:
    """Завести заявку руками.

    Гілка з часом створення, а не «main»: у чаті вже може висіти відкрита
    задача, а партіальний унікальний індекс дозволяє одну на гілку. Час
    тут не для читання — лише щоб ключ не збігся з наявним.
    """
    stamp = datetime.now(timezone.utc).strftime("%H%M%S")
    deal = await create(
        session,
        chat_id=chat_id,
        thread_key=f"manual:{tg_user_id or 0}:{stamp}",
        status=DealStatus.NEW,
        created_by_ai=False,
        review_reasons=[],
        confidence_score=Decimal("1"),
        requisites={"_support_name": actor_name},
    )
    await add_revision(session, deal, {"created": "вручную", "by": actor_name},
                       "HUMAN")
    log.info("deal.created_manual", deal=deal.public_no, chat=chat_id,
             by=actor_name)
    return deal


def fresh_ids(message_ids: list[int], already: set[int]) -> list[int]:
    """Що справді треба вставити: без повторів і без уже привʼязаних.

    Винесено окремо навмисно — це єдина частина привʼязки, яку можна
    перевірити без бази, і саме в ній була помилка.
    """
    seen: set[int] = set()
    out: list[int] = []
    for mid in message_ids:
        if mid in already or mid in seen:
            continue
        seen.add(mid)
        out.append(mid)
    return out


async def link_messages(session: AsyncSession, deal_id: int,
                        message_ids: list[int],
                        contribution: str = "CONTEXT") -> None:
    """Прив'язати повідомлення до заявки. Повтори не ламають нічого.

    Два захисти, і обидва потрібні.

    Перший — прибрати повтори в самому списку. Розпізнавач збирає
    повідомлення з вікна, і те саме може потрапити туди двічі: воно й
    підказало суму, і стало приводом для аналізу. Два однакові рядки в
    одній вставці — це порушення первинного ключа, і падає не рядок, а
    вся обробка вікна. Саме так зникла картка: заявка не оновилась, а в
    лог пішов трейс замість картки.

    Другий — ON CONFLICT DO NOTHING. Перевірка «що вже є» і сама вставка
    розділені в часі, і між ними може встигнути паралельний розбір того
    самого чату. Перевірка тут корисна, але гарантії не дає; гарантію
    дає база.
    """
    if not message_ids:
        return

    existing = await session.execute(
        select(DealMessage.message_id).where(DealMessage.deal_id == deal_id)
    )
    already = set(existing.scalars())

    fresh = fresh_ids(message_ids, already)
    rows = [{"deal_id": deal_id, "message_id": mid,
             "contribution": contribution} for mid in fresh]

    if rows:
        await session.execute(
            pg_insert(DealMessage).values(rows).on_conflict_do_nothing())


async def add_revision(session: AsyncSession, deal: Deal, diff: dict, source: str,
                       actor_user_id: int | None = None,
                       trigger_msg_id: int | None = None) -> None:
    """Пише ревізію. Дані приводяться до JSON-сумісних тут, а не в викликачах —
    інакше кожен новий виклик ризикує впасти на Decimal чи enum."""
    snapshot = {c.name: _jsonable(getattr(deal, c.name)) for c in deal.__table__.columns}
    session.add(DealRevision(
        deal_id=deal.id,
        revision_no=deal.revision,
        snapshot=snapshot,
        diff=_jsonable(diff),
        source=source,
        actor_user_id=actor_user_id,
        trigger_msg_id=trigger_msg_id,
    ))


async def set_card_ref(session: AsyncSession, deal_id: int,
                       message_id: int, *, board: str = "support") -> None:
    """Запам'ятовує, якою карткою і ЯКОЇ ВЕРСІЇ задача показана на дошці.

    Версія ключова: якщо deal.revision пішов уперед, а card_rev лишився
    старим — доставка колись не вдалася, і картку треба оновити. Прапорці
    для цього не потрібні, розбіжність видно сама собою.

    Раніше це жило в requisites._notify і дало три помилки поспіль: JSONB
    перезаписувався цілком, і сусідні ключі губились. Тепер це колонки.
    """
    deal = await get_by_id(session, deal_id)
    if deal is None:
        return
    if board == "operator":
        deal.operator_card_msg_id = message_id
    else:
        deal.support_card_msg_id = message_id
        deal.card_rev = deal.revision


def _who_when(deal: Deal) -> str:
    """« — Иван, 02.09 в 14:32» — хвіст для зрозумілих відмов.

    Ім'я і час перетворюють відмову з «не можна» на «ось що вже сталось».
    Людина після цього йде не тиснути кнопку вдруге, а до того, хто це
    зробив, — або натискає «Вернуть в работу».
    """
    who = (deal.requisites or {}).get("_support_name") \
        or (deal.requisites or {}).get("_operator_name")
    when = deal.closed_at or deal.stage_since
    parts = []
    if who:
        parts.append(who)
    if when:
        local = when.astimezone(ZoneInfo("Europe/Kyiv"))
        parts.append(f"{local:%d.%m в %H:%M}")
    return (", это сделал " + ", ".join(parts)) if parts else ""


async def reopen(session: AsyncSession, deal_id: int, *, actor_name: str
                 ) -> tuple[Deal | None, str | None]:
    """Повернути закриту заявку в роботу.

    Потрібно рівно тому, що закривають помилково: не тією кнопкою, не ту
    заявку, або клієнт повернувся через годину. Досі єдиним виходом було
    завести нову заявку з новим номером — і історія розривалась навпіл.

    Стан повертаємо в «В работе», а не в той, що був до закриття: до
    закриття міг бути «Ждём зачисление», а гроші за цей час уже могли
    прийти. «В работе» ні про що не бреше.
    """
    deal = await get_by_id(session, deal_id)
    if deal is None:
        return None, ("Заявка не найдена, возможно её удалили.")
    if deal.status not in DealStatus.terminal():
        return None, (f"Заявка {deal.public_no} и так активна, у неё "
                      f"состояние «{STATUS_SHORT[deal.status]}». "
                      f"Открывать заново нечего.")

    was = deal.status
    deal.status = DealStatus.IN_PROGRESS
    deal.closed_at = None
    deal.close_note = None
    deal.stage_since = deal.last_activity_at = datetime.now(timezone.utc)
    deal.revision += 1
    await add_revision(session, deal,
                       {"reopened": {"old": was.value, "new": "IN_PROGRESS"},
                        "by": actor_name}, "HUMAN")
    log.warning("deal.reopened", deal=deal.public_no, was=was.value,
                by=actor_name)
    return deal, None


async def set_stage(session: AsyncSession, deal_id: int, target: DealStatus,
                    *, actor_name: str, board: str,
                    user_id: int | None = None,
                    actor_nick: str | None = None,
                    actor_uid: int | None = None,
                    reason: str | None = None,
                    force: bool = False) -> tuple[Deal | None, str | None]:
    """Перевести задачу на наступний етап.

    Повертає (задача, причина відмови). Відмова — це не помилка, а
    нормальний результат: двоє могли натиснути кнопку одночасно.

    `board` — з якої дошки прийшла дія, SUPPORT або OPERATOR. Перевіряємо
    її, бо кнопки на дошках різні, а callback_data підробити тривіально:
    достатньо переслати повідомлення з кнопкою кудись іще.

    `force` пропускає перевірку дозволених переходів. Потрібен там, де
    дія вже відбулась у реальному світі й етап лише фіксує факт: оператор
    надіслав клієнту код видачі, не натискаючи спершу «Зашли». Забороняти
    тут перехід означало б лишити задачу на етапі, який суперечить тому,
    що вже сталось, — і розбіжність нічим не виправити.
    """
    deal = await get_by_id(session, deal_id)
    if deal is None:
        return None, ("Заявка не найдена, скорее всего её удалили. "
                      "Откройте список заявок заново.")

    # Відмови пояснюють, що сталось і що робити далі, а не просто кажуть
    # «нельзя». Короткі технічні відповіді на кшталт «Этап уже такой»
    # людина читає як помилку бота: вона натиснула кнопку, кнопка є, а
    # відповідь незрозуміла — і другий дотик дає те саме.
    if deal.status is target:
        return None, (f"Заявка {deal.public_no} уже в состоянии "
                      f"«{STATUS_SHORT[target]}»{_who_when(deal)}. "
                      f"Менять нечего, выберите другое состояние.")

    if deal.status in DealStatus.terminal():
        return None, (f"Заявка {deal.public_no} уже закрыта как "
                      f"«{STATUS_SHORT[deal.status]}»{_who_when(deal)}. "
                      f"Чтобы продолжить по ней работу, нажмите на карточке "
                      f"«Вернуть в работу ↩️», и заявка снова станет "
                      f"активной и попадёт в список.")

    # Пауза і всі способи закриття доступні з будь-якого етапу: проблема
    # може виявитись коли завгодно, і змушувати людину спершу «дійти» до
    # потрібного стану означало б, що вона просто не закриє задачу взагалі.
    ANYTIME = (DealStatus.ON_HOLD, DealStatus.CANCELLED,
               DealStatus.CLIENT_REFUSED, DealStatus.EMERGENCY,
               DealStatus.PROBLEM, DealStatus.CONSULTATION,
               DealStatus.DONE)

    allowed = next_stage(board, deal.status)
    if not force and target not in ANYTIME:
        if allowed is None or allowed[1] is not target:
            step = f" Следующий шаг: «{allowed[0]}»." if allowed else ""
            return None, (f"Из состояния «{STATUS_SHORT[deal.status]}» нельзя "
                          f"перейти сразу в «{STATUS_SHORT[target]}».{step} "
                          f"Пауза, проблема, консультация и закрытие доступны "
                          f"всегда, они в меню «Статус заявки».")

    now = datetime.now(timezone.utc)
    prev = deal.status

    # ── Закриття ────────────────────────────────────────────────────────────
    # Закрити може будь-хто з двох — так вирішив замовник. Раніше тут була
    # відмова «оператор ще не передав видачу», і констрейнт у базі стежив
    # за тим самим. Половину угод оператор веде сам від початку до кінця,
    # і другий ключ означав би задачу, яка висить закритою наполовину,
    # поки хтось згадає натиснути кнопку.
    #
    # Обидва підписи все одно проставляємо: по них видно, хто закрив і чи
    # був другий. Захисту вони більше не дають, зате дають відповідь на
    # питання «хто це зробив» через місяць.
    # Оператор, який щось робить із задачею, тим самим стає її оператором.
    # Раніше це фіксував перехід на ISSUED; етапу немає, тому дивимось на
    # те, з якої дошки прийшла дія.
    if board == "OPERATOR":
        deal.operator_user_id = user_id or deal.operator_user_id
    if target is DealStatus.DONE:
        if board == "OPERATOR":
            deal.operator_confirmed_at = deal.operator_confirmed_at or now
        else:
            deal.support_confirmed_at = now
        deal.closed_at = now

    # Констрейнт ck_closed_consistency вимагає closed_at для всіх
    # термінальних етапів, тому ставимо його одним місцем на всі.
    if target in (DealStatus.CANCELLED, DealStatus.CLIENT_REFUSED,
                  DealStatus.EMERGENCY, DealStatus.SPAM):
        deal.closed_at = now
        if reason:
            deal.close_note = reason

    # Проблема й консультація пояснюються тим самим полем, що й пауза:
    # усі три відповідають на одне питання — «чому задача стоїть».
    # Заводити під кожну окреме поле означало б три місця, куди дивитись.
    if target in (DealStatus.ON_HOLD, DealStatus.PROBLEM, DealStatus.CONSULTATION):
        deal.hold_reason = reason
    elif prev in (DealStatus.ON_HOLD, DealStatus.PROBLEM, DealStatus.CONSULTATION):
        deal.hold_reason = None

    deal.status = target
    deal.stage_since = now
    deal.last_activity_at = now
    deal.revision += 1
    # Стан змінився — попередній виклик старших більше не діє. Якщо новий
    # стан теж кличе, виклик піде заново; якщо ні, він просто не піде.
    deal.escalated_at = None

    key = "_operator_name" if board == "OPERATOR" else "_support_name"
    fresh = {key: actor_name}
    # Нік і telegram-id поруч з іменем — щоб із картки можна було одразу
    # написати відповідальному. Кладемо в JSON, бо колонки заради двох
    # необовʼязкових значень не варті міграції.
    #
    # Id важливіший за нік: нік є не в кожного й міняється, а id вічний,
    # і посилання tg://user?id= працює навіть без імені користувача.
    side = "_operator" if board == "OPERATOR" else "_support"
    if actor_nick:
        fresh[f"{side}_nick"] = actor_nick
    if actor_uid:
        fresh[f"{side}_uid"] = actor_uid

    # Хто поставив паузу, проблему чи консультацію. Окремо від
    # відповідального: питання казначею міг задати один сапорт, а вести
    # заявку далі буде інший, і тоді ім'я під питанням було б чужим.
    if reason:
        fresh["_hold_by"] = actor_name
        if actor_nick:
            fresh["_hold_nick"] = actor_nick
    deal.requisites = {**(deal.requisites or {}), **fresh}
    if board == "OPERATOR":
        deal.operator_user_id = deal.operator_user_id or user_id
    else:
        deal.support_user_id = deal.support_user_id or user_id
        deal.assignee_id = deal.assignee_id or user_id

    await add_revision(
        session, deal,
        {"stage": {"old": prev.value, "new": target.value}, "by": actor_name},
        "HUMAN",
    )
    return deal, None


async def ensure_source_msg(session: AsyncSession, deal) -> None:
    """Дозаповнити посилання на вихідне повідомлення, якщо його немає.

    Ставиться при створенні задачі, але шляхів, якими задача потрапляє на
    дошку, більше одного: оновлення наявної, відновлення після збою доставки,
    ручне створення. Замість того щоб пам'ятати про поле в кожному з них,
    перевіряємо його перед показом картки.

    Без цього кнопка «В чат» мовчки не з'являється — саме так і сталося
    з задачами, створеними до появи колонки.
    """
    if deal.source_msg_tg_id is not None:
        return

    src_id = deal.first_message_id
    if src_id is None:
        res = await session.execute(
            select(DealMessage.message_id)
            .where(DealMessage.deal_id == deal.id)
            .order_by(DealMessage.message_id)
            .limit(1)
        )
        src_id = res.scalar_one_or_none()

    if src_id is None:
        return

    msg = await session.get(TgMessage, src_id)
    if msg is not None:
        deal.source_msg_tg_id = msg.tg_message_id


def card_is_stale(deal) -> bool:
    """Чи розходиться те, що бачать на дошці, з тим, що в базі.

    Два випадки, і обидва вимагають дії:
      • картки взагалі немає — доставка не відбулась;
      • card_rev відстав — задача змінилась після показу.
    """
    if deal.support_card_msg_id is None:
        return True
    return (deal.card_rev or -1) != deal.revision


async def flip_direction(session: AsyncSession, deal_id: int,
                         actor_name: str) -> Deal | None:
    """Міняє сторони місцями. Після цього напрямок вважається підтвердженим."""
    deal = await get_by_id(session, deal_id)
    if deal is None:
        return None

    (deal.from_currency, deal.to_currency) = (deal.to_currency, deal.from_currency)
    (deal.from_amount, deal.to_amount) = (deal.to_amount, deal.from_amount)
    (deal.from_method, deal.to_method) = (deal.to_method, deal.from_method)
    (deal.from_bank_hint, deal.to_bank_hint) = (deal.to_bank_hint, deal.from_bank_hint)
    (deal.city_from, deal.city_to) = (deal.city_to, deal.city_from)

    # людина підтвердила напрямок — прибираємо позначку неоднозначності
    deal.raw_extraction = {**(deal.raw_extraction or {}), "direction_certain": True}
    deal.review_reasons = [r for r in deal.review_reasons if r != "AMBIGUOUS_DIRECTION"]

    # І ставимо замки на все, що щойно переставили.
    #
    # Без них обмін був напівсправою: значення мінялись, але лишались
    # «розпізнаними», і наступне повідомлення в чаті могло переписати їх
    # назад. Найпомітніше це на сумі отримання — її резолвер рахує з
    # курсу, щойно вона не замкнена, тобто обмін скасовувався сам собою
    # через хвилину після того, як людина його зробила.
    #
    # Правило просте й уже діє в усіх інших правках: те, що виправила
    # людина, AI більше не чіпає.
    for field in ("from_currency", "to_currency", "from_amount", "to_amount",
                  "from_method", "to_method", "city_from", "city_to"):
        # actor_id тут навмисно порожній.
        #
        # У deal_field_sources це зовнішній ключ на внутрішню таблицю
        # users, а не Telegram-id. Я спершу передав сюди саме
        # телеграмний — рядка з таким id у users немає, вставка падала, і
        # разом із нею вся кнопка. Хто саме переставив сторони, видно в
        # ревізії поруч: там імʼя.
        await _lock(session, deal_id, field, None)

    deal.revision += 1
    await add_revision(session, deal, {"flipped": True, "by": actor_name}, "HUMAN")
    return deal



# ── Правки людини ────────────────────────────────────────────────────────
#
# Спільний принцип для всього нижче: те, що виправила людина, AI більше
# не чіпає. Механізм для цього вже є — deal_field_sources із прапорцем
# locked, який резолвер перевіряє перед кожним оновленням. Тому ручна
# правка не просто пише значення, а й ставить замок; без замка наступне
# повідомлення в чаті мовчки повернуло б розпізнане.

# Назви полів живуть у fxcore.enums — див. EDITABLE_FIELDS.
EDITABLE = EDITABLE_FIELDS


def recalc_to_amount(deal, locked: frozenset[str] | set[str] = frozenset()) -> bool:
    """Перерахувати суму до видачі за курсом. True — якщо змінилась.

    Друга сума рахувалась один раз, під час розпізнавання, і більше
    ніколи. Тому виправлена руками сума чи курс лишали в картці стару
    гривню: «2 080 USD → 10 968 453 UAH, курс 40,5» — три числа, з яких
    двоє між собою не б'ються, і незрозуміло, якому вірити.

    Рахуємо тільки коли є з чого — сума й курс. Немає курсу — не чіпаємо:
    друга сума могла прийти прямо з чату («віддам 2080, отримаю 84000»),
    і затирати сказане клієнтом нема підстав.
    """
    # Суму отримання можна поставити руками — відколи вона стала полем
    # у «Суммах». Тоді курс її більше не чіпає: правка людини головніша
    # за наш добуток, інакше набране руками мовчки зникало б.
    if "to_amount" in locked:
        return False
    if deal.from_amount is None or deal.rate is None:
        return False
    fresh = (deal.from_amount * deal.rate).quantize(Decimal("0.01"))
    if deal.to_amount == fresh:
        return False
    deal.to_amount = fresh
    return True


async def locked_fields(session: AsyncSession, deal_id: int) -> set[str]:
    """Поля, які людина підтвердила руками. Розпізнавання їх не чіпає."""
    res = await session.execute(
        select(DealFieldSource.field_name).where(
            DealFieldSource.deal_id == deal_id,
            DealFieldSource.locked.is_(True)))
    return set(res.scalars())


async def _lock(session: AsyncSession, deal_id: int, field: str,
                user_id: int | None) -> None:
    """Замикає поле від перезапису розпізнаванням."""
    existing = await session.get(DealFieldSource, (deal_id, field))
    if existing is None:
        session.add(DealFieldSource(deal_id=deal_id, field_name=field,
                                    source="HUMAN", locked=True, actor_id=user_id))
    else:
        existing.source = "HUMAN"
        existing.locked = True
        existing.actor_id = user_id
        existing.set_at = datetime.now(timezone.utc)


async def set_field(session: AsyncSession, deal_id: int, field: str, value,
                    *, actor_name: str, user_id: int | None = None
                    ) -> tuple[Deal | None, str | None]:
    """Ручна правка одного поля картки."""
    if field not in EDITABLE:
        return None, "Это поле не редактируется"

    deal = await get_by_id(session, deal_id)
    if deal is None:
        return None, None
    if deal.status in DealStatus.terminal():
        return None, "Заявка уже закрыта"

    old = getattr(deal, field)
    setattr(deal, field, value)
    await _lock(session, deal_id, field, user_id)

    # Сума й курс тягнуть за собою другу суму. Інакше правка однієї цифри
    # лишає картку з трьома числами, які між собою не сходяться.
    recalculated = field in ("from_amount", "rate") and recalc_to_amount(
        deal, await locked_fields(session, deal_id))

    # Правка людини знімає підозри, які стосувались саме цього поля:
    # якщо суму підтвердили руками, підказка «дані неповні» на картці
    # більше не має підстав.
    deal.review_reasons = [r for r in deal.review_reasons
                           if r not in ("INCOMPLETE", "LOW_CONFIDENCE",
                                        "CONFLICTING_UPDATE")]

    deal.revision += 1

    # Похідна зміна йде в ту саму ревізію, а не в окрему: номер ревізії
    # унікальний на задачу, і другий запис із тим самим номером просто
    # не пройшов би в базу.
    diff = {field: {"old": _jsonable(old), "new": _jsonable(value)},
            "by": actor_name}
    if recalculated:
        diff["to_amount"] = _jsonable(deal.to_amount)
    await add_revision(session, deal, diff, "HUMAN")
    return deal, None


async def set_priority(session: AsyncSession, deal_id: int, value: int,
                       *, actor_name: str) -> Deal | None:
    deal = await get_by_id(session, deal_id)
    if deal is None:
        return None
    deal.priority = value
    deal.revision += 1
    await add_revision(session, deal, {"priority": value, "by": actor_name}, "HUMAN")
    return deal




async def set_operation(session: AsyncSession, deal_id: int, value: OperationType,
                        *, actor_name: str, user_id: int | None = None) -> Deal | None:
    """Тип операції зі списку 1С. Вибір людини замикає поле."""
    deal = await get_by_id(session, deal_id)
    if deal is None:
        return None
    deal.operation_type = value
    await _lock(session, deal_id, "operation_type", user_id)
    deal.revision += 1
    await add_revision(session, deal,
                       {"operation_type": value.value, "by": actor_name}, "HUMAN")
    return deal


# ── Список активних задач ────────────────────────────────────────────────

# Скільки рядків показуємо. Більше в одне повідомлення Telegram не влізе
# без обрізання, та й список, який не поміщається на екран, перестає бути
# списком і стає стрічкою.
LIST_LIMIT = 25


async def list_active(session: AsyncSession, *, board: str,
                      status: DealStatus | None = None,
                      chat_id: int | None = None,
                      actor_name: str | None = None,
                      attention: bool = False,
                      paused: bool = False,
                      at_operator: bool | None = None,
                      query: str | None = None,
                      limit: int = LIST_LIMIT) -> list[Deal]:
    """Відкриті задачі за фільтром.

    Порядок один для всіх зрізів: спершу термінові, далі за номером
    заявки. Опис нижче, біля самого order_by, пояснює чому.
    """
    q = select(Deal).where(Deal.closed_at.is_(None),
                           Deal.status.in_(OPEN))

    # Оператор бачить увесь список, а не лише свої етапи. Спершу було
    # навпаки — щоб не засмічувати йому дошку. Але замовник попросив, щоб
    # оператор міг забрати задачу напряму, не чекаючи сапорта, а забрати
    # можна тільки те, що бачиш. Фокус натомість дають фільтри «Мои» й
    # «По этапу».

    if status is not None:
        q = q.where(Deal.status == status)
    if paused:
        q = q.where(Deal.status == DealStatus.ON_HOLD)
    if at_operator is not None:
        # Deal.at_operator — обчислювана властивість, у SQL її немає.
        # Тому повторюємо її умову запитом; якщо вона колись зміниться,
        # ці два місця треба міняти разом.
        #
        # None — не фільтруємо взагалі; True — тільки в операторів;
        # False — тільки решта. Три стани, бо «не в оператора» це
        # половина роботи сапорта, а не відсутність фільтра.
        handed = and_(Deal.back_to_support_at.is_(None),
                      or_(Deal.operator_user_id.isnot(None),
                          Deal.operator_task_text.isnot(None),
                          Deal.operator_confirmed_at.isnot(None)))
        q = q.where(handed if at_operator else ~handed)
    if chat_id is not None:
        q = q.where(Deal.chat_id == chat_id)

    if actor_name:
        # Ім'я, а не id користувача: запис у users з'являється не завжди,
        # а ім'я в requisites ставиться при кожному натисканні кнопки.
        q = q.where(or_(
            Deal.requisites["_support_name"].astext == actor_name,
            Deal.requisites["_operator_name"].astext == actor_name,
        ))

    if attention:
        # «Потребує уваги» — три різні приводи, і всі однаково означають
        # «сюди подивись сьогодні»: сумнівні дані, критичний пріоритет
        # і задача, що стоїть на етапі довше за норму.
        # Замість таблиці порогів на кожен етап — одне правило: задача
        # відкрита, а руху в ній не було довше за норму.
        now = datetime.now(timezone.utc)
        overdue = [Deal.stage_since < now - timedelta(hours=SILENT_HOURS)]
        q = q.where(or_(
            # Сумніви розпізнавання. Раніше тут стояв окремий статус
            # «Нужна проверка»; статусу більше немає, а сумніви лишились —
            # тепер питаємо саме про них, а не про стан задачі.
            func.cardinality(Deal.review_reasons) > 0,
            # Проблема й консультація — це вже прямий виклик по допомогу.
            # Чекати, поки вони прострочать норму, означало б показати їх
            # тоді, коли на них уже поскаржились уголос.
            Deal.status == DealStatus.PROBLEM,
            Deal.status == DealStatus.CONSULTATION,
            Deal.priority >= PRIORITY_CRITICAL,
            *overdue,
        ))

    if query:
        # Дві речі, за якими справу шукають насправді: номер заявки й
        # клієнт. Клієнта називають кодом із назви чату — «CL236».
        #
        # Пошук за сумою й містом тут був і пішов: сума збігається в
        # десятків заявок, а місто в сотень, тому обидва відповідали не
        # на питання «яка саме», а «покажи багато схожого».
        # Те саме правило, що й у search(): код клієнта порівнюємо з
        # кодом, номер заявки — тільки цілком, решту — по назві.
        term = query.strip()
        like = f"%{term}%"
        where = []
        if (code := clients.as_code(term)) is not None:
            where.append(Deal.chat_id.in_(
                await _chats_by_code(session, *code) or [0]))
        else:
            where.append(TgChat.title.ilike(like))
            if "-" in term:
                where.append(Deal.public_no.ilike(like))
        q = q.join(TgChat, TgChat.id == Deal.chat_id).where(or_(*where))

    # Спершу термінові, далі найсвіжіші.
    #
    # Було навпаки — найстаріші першими, як у звичайній черзі. Для черги
    # це правильно, але список має стелю, а відкритих заявок у замовника
    # чотири сотні: вересневі заповнювали його цілком, і все, що
    # з'являлось після, не було видно взагалі. Збоку це виглядало так,
    # ніби бот перестав помічати нові заявки — хоча він їх створював.
    #
    # Свіжі зверху гірші для дисципліни й кращі для роботи: заявку, яку
    # не видно, не зробить ніхто. Старі лишаються доступні фільтрами й
    # пошуком, і про те, скільки їх сховано, список каже прямо.
    #
    # Сортуємо по id, а не по самому public_no: номер має вигляд
    # «270826-03», і як рядок він упорядковується неправильно —
    # «010926» стало б раніше за «260826», хоча це вересень проти серпня.
    # id зростає рівно в тому ж порядку, в якому видаються номери.
    q = q.order_by(Deal.priority.desc(), Deal.id.desc()).limit(limit)
    return list((await session.execute(q)).scalars())


async def collapsed_before(session: AsyncSession, edge: datetime,
                          limit: int = 100) -> list[Deal]:
    """Закриті задачі, чиї згорнуті рядки вже час прибрати з дошки."""
    q = (select(Deal)
         .where(Deal.collapsed_at.isnot(None), Deal.collapsed_at < edge)
         .where(or_(Deal.support_card_msg_id.isnot(None),
                    Deal.operator_card_msg_id.isnot(None)))
         .order_by(Deal.collapsed_at)
         .limit(limit))
    return list((await session.execute(q)).scalars())


async def closed_before(session: AsyncSession, edge: datetime,
                        limit: int = 200) -> list[Deal]:
    """Закриті раніше за вказаний час — ті, у яких лежить копія квитанції.

    Окремо від collapsed_before: там ідеться про повідомлення на дошці,
    а тут про файл на диску, і строки в них різні за змістом, навіть
    якщо зараз однакові.
    """
    q = (select(Deal)
         .where(Deal.closed_at.isnot(None), Deal.closed_at < edge)
         .where(Deal.requisites.isnot(None))
         .order_by(Deal.closed_at)
         .limit(limit))
    return [d for d in (await session.execute(q)).scalars()
            if (d.requisites or {}).get("_proof_path")]


async def _chats_by_code(session: AsyncSession, letters: str,
                         digits: str) -> list[int]:
    """Чати, код клієнта яких дорівнює запиту.

    Відбір у Python, а не в SQL, і це свідомо. Код лежить усередині
    назви («Demo Exchange | CL313 🟢 Антон»), і жоден LIKE не відрізнить
    код CL35 від цифр 35, що трапились в імені. Чатів сотні, не мільйони,
    тому один додатковий запит дешевший за неправильну відповідь.
    """
    rows = (await session.execute(select(TgChat.id, TgChat.title))).all()
    return [cid for cid, title in rows if clients.matches(title or "",
                                                          letters, digits)]


async def search(session: AsyncSession, query: str, *,
                 limit: int = LIST_LIMIT) -> list[Deal]:
    """Пошук за кодом клієнта або повним номером заявки — і серед закритих теж.

    Окремо від `list_active`, бо там пошук був обмежений відкритими
    заявками. А шукають найчастіше саме те, чого вже немає на дошці:
    «що ми робили цьому клієнту минулого тижня». Обмеження перетворювало
    пошук на «нічого не знайшлось» рівно в тому випадку, заради якого
    його й відкривали.

    Регістр не має значення: `ilike` порівнює без урахування регістру,
    тому `sc236` знаходить чат `CL236`.

    Порядок — свіжі першими: серед знайденого майже завжди потрібне
    останнє, а не найперше за всю історію клієнта.
    """
    term = query.strip()
    like = f"%{term}%"

    # Три різні запити, а не один на всі випадки.
    #
    # «CL35» чи просто «35» — це код клієнта, і порівнювати його треба
    # з кодом, а не з назвою чату. Поки порівнювали з назвою, запит «35»
    # знаходив сорок сім заявок із чатів, де ці цифри трапились у імені
    # або в номері, тобто не знаходив нічого.
    #
    # «250926-37» — це номер заявки. Перші шість цифр у ньому дата, тому
    # уривок цифр номером не вважаємо: під «09» підпадав би весь вересень.
    #
    # Усе інше — ім'я або шматок назви, тут звичайний пошук по назві.
    where = []
    if (code := clients.as_code(term)) is not None:
        found = await _chats_by_code(session, *code)
        if not found:
            return []
        where.append(Deal.chat_id.in_(found))
    else:
        where.append(TgChat.title.ilike(like))
        if "-" in term:
            where.append(Deal.public_no.ilike(like))

    q = (select(Deal)
         .join(TgChat, TgChat.id == Deal.chat_id)
         .where(or_(*where))
         .order_by(Deal.priority.desc(), Deal.id.desc())
         .limit(limit))
    return list((await session.execute(q)).scalars())


async def closed_recent(session: AsyncSession, *, days: int = 7,
                        limit: int = 50) -> list[Deal]:
    """Закриті за останні дні, найсвіжіші перші.

    Тиждень — щоб понеділковий розбір п'ятничних угод ще щось знаходив.
    Глибше вже не «нещодавно», а архів; для нього є пошук за номером.
    """
    edge = datetime.now(timezone.utc) - timedelta(days=days)
    q = (select(Deal)
         .where(Deal.closed_at.isnot(None), Deal.closed_at >= edge)
         .order_by(Deal.closed_at.desc())
         .limit(limit))
    return list((await session.execute(q)).scalars())


async def open_by_chat(session: AsyncSession) -> dict[int, int]:
    """Скільки відкритих задач у кожному чаті. Для огляду чатів."""
    rows = (await session.execute(
        select(Deal.chat_id, func.count())
        .where(Deal.closed_at.is_(None), Deal.status.in_(OPEN))
        .group_by(Deal.chat_id)
    )).all()
    return dict(rows)


async def closed_today(session: AsyncSession, *, board: str,
                       limit: int = 20) -> list[Deal]:
    """Задачі, закриті сьогодні. Для викресленого блоку в кінці списку.

    День рахуємо за київським часом — тим самим, за яким нумеруються
    задачі. Інакше о першій ночі список дня виглядав би порожнім при
    десятку закритих кілька годин тому.
    """
    edge = (datetime.now(ZoneInfo("Europe/Kyiv"))
            .replace(hour=0, minute=0, second=0, microsecond=0))
    q = (select(Deal)
         .where(Deal.closed_at.isnot(None), Deal.closed_at >= edge)
         .order_by(Deal.closed_at.desc())
         .limit(limit))
    return list((await session.execute(q)).scalars())


async def count_active(session: AsyncSession, *, board: str) -> int:
    q = select(func.count()).select_from(Deal).where(
        Deal.closed_at.is_(None), Deal.status.in_(OPEN))
    return int((await session.execute(q)).scalar() or 0)


# ── Коментарі ────────────────────────────────────────────────────────────

# Позначка «коментар написала людина кнопкою «Комментарий»» — у полі
# board, щоб не робити міграцію: «SUPPORT:H», «OPERATOR:H». Усе інше —
# службові записи бота (кроки, гроші, результати).
HUMAN = ":H"


async def add_comment(session: AsyncSession, deal_id: int, body: str,
                      *, author_name: str, board: str = "SUPPORT",
                      user_id: int | None = None,
                      human: bool = False) -> DealComment:
    if human and not board.endswith(HUMAN):
        board = f"{board}{HUMAN}"
    c = DealComment(deal_id=deal_id, body=body[:2000], author_name=author_name,
                    board=board, author_user_id=user_id)
    session.add(c)
    return c


async def comments(session: AsyncSession, deal_id: int,
                   limit: int | None = None) -> list[DealComment]:
    """Коментарі від найновішого. limit=None — усі."""
    q = (select(DealComment)
         .where(DealComment.deal_id == deal_id)
         .order_by(DealComment.created_at.desc()))
    if limit:
        q = q.limit(limit)
    return list((await session.execute(q)).scalars())


def _jsonable(v):
    """Рекурсивно приводить значення до типів, які розуміє JSONB.

    Decimal → рядок (не float: втрата точності на грошах неприпустима).
    """
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, datetime):
        return v.isoformat()
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [_jsonable(x) for x in v]
    if hasattr(v, "value"):          # StrEnum та інші enum
        return v.value
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    return str(v)                     # усе інше — краще рядок, ніж падіння


# ── Клієнт: підсумок по чату ─────────────────────────────────────────────

def usd_value(deal: Deal) -> Decimal | None:
    """Скільки ця заявка коштує в доларах. None — якщо порахувати нічим.

    Обсяг за місяць треба одним числом, а заявки бувають у гривні,
    доларі й USDT. Правило просте й у такому порядку:

    1. Якщо одна зі сторін уже в доларах (USD або USDT) — беремо її.
    2. Інакше ділимо гривню на курс заявки.
    3. Якщо ні того, ні того — заявка в обсяг не входить. Це чесніше за
       підстановку якогось «середнього курсу»: у звіті клієнта краще
       менше число з поясненням, ніж більше з вигадкою.
    """
    dollars = {"USD", "USDT"}
    if deal.from_currency in dollars and deal.from_amount is not None:
        return deal.from_amount
    if deal.to_currency in dollars and deal.to_amount is not None:
        return deal.to_amount
    if deal.rate and deal.rate > 1:
        if deal.from_currency == "UAH" and deal.from_amount is not None:
            return deal.from_amount / deal.rate
        if deal.to_currency == "UAH" and deal.to_amount is not None:
            return deal.to_amount / deal.rate
    return None


async def client_stats(session: AsyncSession, chat_id: int) -> dict:
    """Усе, що ми знаємо про клієнта, одним запитом.

    Рахуємо в Python, а не в SQL, і навмисно: перерахунок у долари
    залежить від курсу самої заявки, а не від курсу на дату, і виразити
    це в GROUP BY означало б переписати те саме правило вдруге —
    мовою, де його ніхто не перечитає.

    Заявок на клієнта — сотні, не мільйони, тому ціна тут нульова.
    """
    rows = list((await session.execute(
        select(Deal).where(Deal.chat_id == chat_id).order_by(Deal.id.desc())
    )).scalars())
    if not rows:
        return {}

    now = datetime.now(timezone.utc)
    this_month = (now.year, now.month)
    prev = now.replace(day=1) - timedelta(days=1)
    prev_month = (prev.year, prev.month)

    def month_of(deal: Deal):
        when = deal.closed_at or deal.created_at
        return (when.year, when.month) if when else None

    volume: dict[tuple, Decimal] = {}
    tariffs: dict[tuple, list[Decimal]] = {}
    for deal in rows:
        m = month_of(deal)
        if m is None:
            continue
        if (v := usd_value(deal)) is not None:
            volume[m] = volume.get(m, Decimal(0)) + v
        if deal.tariff is not None:
            tariffs.setdefault(m, []).append(deal.tariff)

    def avg(values):
        return sum(values) / len(values) if values else None

    kinds: dict[OperationType, int] = {}
    for deal in rows:
        if deal.operation_type is not None:
            kinds[deal.operation_type] = kinds.get(deal.operation_type, 0) + 1

    done = tuple(s for s in DealStatus.terminal() if s is DealStatus.DONE)
    return {
        "total": len(rows),
        "open": sum(1 for d in rows if d.status.value in OPEN),
        "done": sum(1 for d in rows if d.status in done),
        "failed": sum(1 for d in rows
                      if d.status in DealStatus.terminal() and d.status not in done),
        "by_status": {s: sum(1 for d in rows if d.status is s)
                      for s in {d.status for d in rows}},
        "last_at": max((d.closed_at or d.created_at for d in rows
                        if (d.closed_at or d.created_at)), default=None),
        "top_kind": max(kinds, key=kinds.get) if kinds else None,
        "tariff_avg": avg([d.tariff for d in rows if d.tariff is not None]),
        "volume_now": volume.get(this_month),
        "volume_prev": volume.get(prev_month),
        "tariff_now": avg(tariffs.get(this_month, [])),
        "tariff_prev": avg(tariffs.get(prev_month, [])),
    }
