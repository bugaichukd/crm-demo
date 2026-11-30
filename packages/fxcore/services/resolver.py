"""Deal Resolver — вирішує, створити нову угоду чи доповнити відкриту.

Ключова гарантія забезпечується не тут, а в БД: партіальний унікальний індекс
uq_open_deal_per_thread не дасть існувати двом відкритим угодам на один
(чат, гілка). Код лише обирає правильний шлях і коректно обробляє гонку.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from fxcore.config import settings
from fxcore.enums import DealStatus, ReviewReason
from fxcore.extraction.rules import Extraction
from fxcore.logging import get_logger
from fxcore.models.deal import Deal
from fxcore.models.message import TgMessage
from fxcore.repositories import deal as deal_repo

log = get_logger("resolver")

# поля, які приходять з екстрактора й можуть оновлюватись
FIELDS = (
    "operation_type", "from_currency", "from_amount", "from_method", "from_bank_hint",
    "to_currency", "to_amount", "to_method", "to_bank_hint",
    "rate", "tariff", "city", "city_from", "city_to",
)

# Поля, зміна яких означає «дані розійшлись» — беремо нові, але кличемо
# людину. Решта полів лише доповнюється, коли була порожня.
CRITICAL = ("from_amount", "rate", "tariff", "from_currency", "to_currency")

# сума, вище якої угода завжди йде на ручну перевірку
HIGH_VALUE = {"USD": Decimal("10000"), "EUR": Decimal("10000"),
              "USDT": Decimal("10000"), "UAH": Decimal("400000")}

# для валют, яких немає в таблиці вище, поріг фактично не спрацьовує
NO_LIMIT = Decimal("1e18")

# Коли «куди наступний платіж» означає НОВУ задачу, а не уточнення.
#
# Раніше ознакою був етап ISSUED — «видача передана». Етапів більше немає,
# і брати замість нього IN_PROGRESS не можна: під ним тепер уся робота, і
# будь-яке питання клієнта посеред угоди плодило б дублі.
#
# Тому ознака точніша за старий етап: підтвердження вже пішло клієнту,
# отже попередній цикл дійшов до кінця.
def _cycle_finished(deal) -> bool:
    return deal.sent_to_client_at is not None


async def _new_ask(session: AsyncSession, e: Extraction, deal) -> bool:
    """Чи є серед НОВИХ повідомлень (ще не прив'язаних до задачі) запит
    своїми словами з сумою — «сможете принять 10000 долларов?».

    Лише нові: вікно аналізу щоразу містить і давніший запит, з якого
    відкрита задача вже зібрана, і без цього кожна репліка клієнта
    («ок, жду») заводила б її дубль.
    """
    from fxcore.extraction import rules
    from fxcore.models.deal import DealMessage
    from fxcore.repositories import staff as staff_repo

    ids = list(e.source_message_ids or [])
    if not ids:
        return False
    linked = set((await session.execute(
        select(DealMessage.message_id).where(DealMessage.deal_id == deal.id,
                                             DealMessage.message_id.in_(ids))
    )).scalars())
    fresh = [i for i in ids if i not in linked]
    if not fresh:
        return False
    staff = await staff_repo.ids(session)
    rows = (await session.execute(
        select(TgMessage).where(TgMessage.id.in_(fresh)).order_by(TgMessage.id)
    )).scalars().all()
    msgs = [rules.Msg(id=r.id, text=r.text, sender=r.sender_name)
            for r in rows if r.text and (r.tg_user_id not in staff
                                         or (r.raw or {}).get("as_client"))]
    if not msgs:
        return False
    again = rules.extract(msgs)
    return bool(again.intent) and (again.from_amount is not None
                                   or again.to_amount is not None)


async def _client_spoke(session: AsyncSession, e: Extraction,
                        *, asks: bool = False) -> bool:
    """Чи є серед повідомлень вікна хоч одне нове від КЛІЄНТА.

    Нова заявка народжується лише зі слів клієнта. 20.10 оператор написав
    у чаті розрахунок «10000-1% = 9900» до іншої заявки, вікно аналізу
    підхопило його разом зі старим блоком платника PayPal — і з'явилась
    заявка «Прием PayPal 10 000», якої клієнт не просив.
    """
    from fxcore.models.deal import DealMessage
    from fxcore.repositories import staff as staff_repo

    ids = list(e.source_message_ids or [])
    if not ids:
        return False
    linked = set((await session.execute(
        select(DealMessage.message_id).where(DealMessage.message_id.in_(ids))
    )).scalars())
    staff = await staff_repo.ids(session)
    rows = (await session.execute(
        select(TgMessage)
        .where(TgMessage.id.in_([i for i in ids if i not in linked]))
        .order_by(TgMessage.id)
    )).scalars().all()
    from fxcore.extraction import rules
    msgs = [rules.Msg(id=r.id, text=r.text, sender=r.sender_name)
            for r in rows
            if r.text and (r.tg_user_id not in staff
                           or (r.raw or {}).get("as_client")) and not r.is_noise
            and not (r.gate_reasons
                     and {"PAYPAL", "MEDIA", "PROOF"} & set(r.gate_reasons))]
    if not msgs:
        return False
    if not asks:
        return True
    # Для НОВОЇ заявки мало, щоб клієнт щось написав: гаманець, «ок», список інвойсів —
    # це дані до наявної заявки, а не нова. Новою її робить лише запит:
    # тип своїми словами, сума з валютою або «куди наступний платіж».
    again = rules.extract(msgs)
    has_sum = ((again.from_amount is not None and again.from_currency)
               or (again.to_amount is not None and again.to_currency))
    return bool(again.intent or again.new_request or has_sum)


def _fresh_request(e: Extraction, deal, *, new_ask: bool = False) -> bool:
    """Чи це нова заявка, а не продовження відкритої задачі.

    Правило замовника: нова заявка — нова картка. Раніше все, що
    приходило в чат при відкритій задачі, дописувалось у неї, і клієнт,
    який написав другу заявку через день, не отримував нічого — його
    сума мовчки заміняла суму в чужій картці.

    Три умови, і кожна відсікає свій спосіб помилитись:
    """
    # 1. Заявка описана сама по собі. Валюта чи сума, підставлені з
    #    історії чату, не рахуються: це наш здогад, а не слова клієнта.
    #
    #    Сума буває й на боці «отримує» («50к EUR найдется?»), тоді
    #    порівнюємо саме її.
    side = "from" if e.from_amount is not None else "to"
    amount, currency = getattr(e, f"{side}_amount"), getattr(e, f"{side}_currency")
    if amount is None or currency is None:
        return False
    if f"{side}_amount" in e.assumed or f"{side}_currency" in e.assumed:
        return False

    # 1а. Клієнт знову просить операцію своїми словами («сможете принять
    #    10000 долларов?», «есть 20к евро?»), а відкриту задачу вже взяли
    #    в роботу чи вона іншого типу — це нова заявка, навіть якщо сума
    #    та сама й минула хвилина. Доти, поки попередня не закрита, нові
    #    запити з тією ж сумою мовчки дописувались у неї (20.10).
    #    «Оплатил 3000» сюди не потрапляє: у ньому немає запиту (intent).
    if new_ask:
        worked = (deal.status is not DealStatus.NEW or deal.at_operator
                  or bool((deal.requisites or {}).get("_step")))
        other_type = (e.operation_type not in (None, "", "UNKNOWN")
                      and str(e.operation_type) != str(getattr(
                          deal.operation_type, "value", deal.operation_type)))
        if worked or other_type:
            return True

    # 2. Цифри інші. «Оплатил 3000 долларов» на угоду про ті самі 3000 —
    #    це підтвердження платежу, а не друга угода.
    if (amount == getattr(deal, f"{side}_amount")
            and currency == getattr(deal, f"{side}_currency")):
        return False

    # 3. Розмова вже охолола. Поки задача рухалась щойно, уточнення на
    #    кшталт «ой, краще 3500» приходять секундами пізніше — і вони в
    #    тому ж вікні аналізу. Тому беремо саме довжину вікна: усе, що
    #    старше за нього, — це вже інша розмова, а не правка цієї.
    last = deal.last_activity_at or deal.created_at
    if last is None:
        return False
    if datetime.now(timezone.utc) - last < timedelta(minutes=settings.window_minutes):
        return False

    return True


@dataclass
class Outcome:
    deal: Deal
    created: bool
    changed: dict


def _reasons(e: Extraction, deal_fields: dict) -> list[str]:
    out: list[str] = []
    if e.confidence < settings.min_confidence:
        out.append(ReviewReason.LOW_CONFIDENCE.value)
    # Сума з будь-якого боку: у «Продаже БН» клієнт називає, скільки хоче
    # отримати, а скільки платить — рахує тариф.
    if not ((e.from_amount is not None and e.from_currency)
            or (e.to_amount is not None and e.to_currency)):
        out.append(ReviewReason.INCOMPLETE.value)

    cur = deal_fields.get("from_currency")
    amt = deal_fields.get("from_amount")
    if cur and amt is not None and Decimal(amt) >= HIGH_VALUE.get(cur, NO_LIMIT):
        out.append(ReviewReason.HIGH_VALUE.value)

    # Напрямок вгаданий — краще спитати людину, ніж завести угоду навиворіт
    if not e.direction_certain:
        out.append(ReviewReason.AMBIGUOUS_DIRECTION.value)

    return sorted(set(out))


async def resolve(session: AsyncSession, *, chat_id: int, thread_key: str,
                  extraction: Extraction, trigger_msg_id: int | None = None) -> Outcome | None:
    """Створює або оновлює угоду. None — якщо даних замало навіть для чернетки."""

    # надто мало сигналів — не засмічуємо дошку.
    # Запит на реквізити — виняток: деталей у ньому немає за визначенням,
    # але це початок циклу, і пропустити його гірше, ніж завести зайву картку.
    if not extraction.new_request:
        if extraction.is_empty() or extraction.confidence < 0.25:
            return None

    incoming = {f: getattr(extraction, f) for f in FIELDS}
    incoming = {k: v for k, v in incoming.items()
                if v is not None and v not in ("UNKNOWN", "")}

    existing = await deal_repo.get_open(session, chat_id, thread_key)

    # ── Новий цикл при відкритій задачі ─────────────────────────────────────
    # Правило «одна відкрита задача на чат» захищає від дублів усередині
    # однієї розмови, але «куди наступний платіж» — це буквально запит на
    # НАСТУПНУ операцію. За переписки клієнт питає її одразу після видачі,
    # і якщо приліплювати запит до попередньої задачі, чат заблокується:
    # поки сапорт не натисне «Клиент забрал», нові заявки просто зникають.
    #
    # Тому на явний запит нового циклу заводимо окрему задачу з власною
    # гілкою — партіальний унікальний індекс тоді не заважає.
    if (existing is not None and extraction.new_request
            and _cycle_finished(existing)
            and await _client_spoke(session, extraction, asks=True)):
        fresh_thread = f"{thread_key}#{trigger_msg_id or existing.id}"
        log.info(
            "resolver.new_cycle",
            chat=chat_id,
            previous=existing.public_no,
            previous_status=existing.status.value,
            thread=fresh_thread,
        )
        return await _create(session, chat_id, fresh_thread, extraction,
                             incoming, trigger_msg_id)

    # ── Нова заявка при відкритій задачі ────────────────────────────────────
    new_ask = (existing is not None
               and await _new_ask(session, extraction, existing))
    # Без нових слів клієнта нічого не робимо: ні нової заявки, ні правки
    # відкритої. Розрахунок і тариф, які пишуть наші, потрапляють у
    # потрібну заявку прямо з чату (opflow.from_client_chat) — і саме в ту,
    # що чекає розрахунку, а не в ту, що випадково відкрита в цій гілці.
    spoke = await _client_spoke(session, extraction)
    if not spoke:
        log.info("resolver.skip_staff_only", chat=chat_id)
        return None
    if existing is not None and _fresh_request(extraction, existing,
                                               new_ask=new_ask) \
            and await _client_spoke(session, extraction, asks=True):
        # Ключ гілки тут ненадійний: він робиться з id повідомлення-приводу,
        # а привід зсувається щоразу, коли клієнт дописує репліку. Тому
        # спершу питаємо, чи не завели ми цю саму заявку хвилину тому —
        # повідомлення пам'ятають свою задачу, ключ гілки не пам'ятає.
        prior = await deal_repo.open_from_messages(
            session, extraction.source_message_ids, exclude=existing.id)
        if prior is not None:
            return await _update(session, prior, extraction, incoming, trigger_msg_id)

        log.info(
            "resolver.new_request",
            chat=chat_id,
            open_deal=existing.public_no,
            amount=str(extraction.from_amount),
            currency=extraction.from_currency,
        )
        return await _create(session, chat_id, f"{thread_key}#{trigger_msg_id}",
                             extraction, incoming, trigger_msg_id)

    if existing is None:
        if not await _client_spoke(session, extraction, asks=True):
            # Клієнт написав щось, але не запит (гаманець, «ок», інвойси) —
            # нової заявки з цього не буде.
            log.info("resolver.skip_no_request", chat=chat_id)
            return None
        return await _create(session, chat_id, thread_key, extraction,
                             incoming, trigger_msg_id)
    return await _update(session, existing, extraction, incoming, trigger_msg_id)


async def _create(session, chat_id, thread_key, extraction, incoming,
                  trigger_msg_id) -> Outcome | None:
    # Кожна нова задача приходить як «Новая» — і та, що розпізналась
    # чисто, і та, що з сумнівами.
    #
    # Окремий стан «Нужна проверка» був спробою відсортувати роботу за
    # нас: система вирішувала, що людині варто дивитись уважніше. На
    # практиці сапорт однаково відкриває кожну нову задачу й однаково
    # звіряє її з чатом, тому другий «новий» стан не економив нічого, а
    # ділив список надвоє й додавав кнопку до кожного фільтра.
    #
    # Самі сумніви нікуди не діваються: вони лишаються в review_reasons і
    # видно їх на картці рядком-підказкою. Це правильне місце — підказка
    # там, де людина працює, а не окрема поличка, куди треба зайти.
    status = DealStatus.NEW
    reasons = _reasons(extraction, incoming)
    if extraction.new_request and extraction.is_empty_amounts():
        # «Куди наступний платіж?» — сумніватись нема в чому за
        # визначенням: деталей у такому запиті просто ще немає.
        reasons = []

    try:
        deal = await deal_repo.create(
            session,
            chat_id=chat_id,
            thread_key=thread_key,
            status=status,
            review_reasons=reasons,
            confidence_score=Decimal(str(extraction.confidence)),
            requisites=extraction.requisites,
            raw_extraction={"signals": extraction.signals,
                            "unknown_terms": extraction.unknown_terms[:20],
                            "assumed": extraction.assumed,
                            # Заявка без цифр буває законною: «куди
                            # наступний платіж» це початок циклу. Картка
                            # інакше не відрізнить її від випадкової
                            # репліки, яку прийняли за задачу.
                            "new_request": extraction.new_request,
                            "direction_certain": extraction.direction_certain,
                            # Розрахунок із чату як його написали. На картці
                            # він стоїть рядком, щоб людина звірила наші
                            # числа з переписки, не шукаючи те повідомлення.
                            "calc": extraction.raw_calc,
                            # Перелік виплат, коли їх кілька. Живе тут, а
                            # не окремою таблицею: це не стан задачі, а те,
                            # як її прочитали з тексту, і правиться воно
                            # разом із рештою розбору.
                            "payouts": extraction.payouts},
            created_by_ai=True,
            ai_summary=extraction.trigger_text,
            first_message_id=trigger_msg_id,
            **incoming,
        )
    except IntegrityError:
        # гонка: паралельний воркер щойно створив угоду — йдемо шляхом оновлення
        await session.rollback()
        existing = await deal_repo.get_open(session, chat_id, thread_key)
        if existing is None:
            raise
        log.info("resolver.race_resolved", chat=chat_id, deal=existing.public_no)
        return await _update(session, existing, extraction, incoming, trigger_msg_id)

    # tg_message_id вихідного повідомлення — під нього робиться посилання
    # t.me/c/<chat>/<msg> на кнопці «В чат». Внутрішній id для цього не годиться.
    #
    # Беремо НАЙРАНІШЕ з повідомлень, з яких зібралась заявка, а не те, на
    # якому бот її нарешті розпізнав. Клієнт пише суть окремо, а суму
    # наступним рядком; розпізнається заявка на другому, і посилання вело
    # на «10000 usd» без жодного контексту. Сапорт переходив у чат і мусив
    # гортати вгору, щоб зрозуміти, про що взагалі мова.
    #
    # Розпізнане лишається запасним: буває, що зв'язок повідомлень ще не
    # записаний, і тоді краще старе посилання, ніж жодного.
    deal.source_msg_tg_id = await _first_message(
        session, extraction.source_message_ids, trigger_msg_id)

    await deal_repo.link_messages(session, deal.id, extraction.source_message_ids, "CREATED")
    await deal_repo.add_revision(session, deal, {"created": incoming}, "RULE",
                                 trigger_msg_id=trigger_msg_id)
    log.info("resolver.created", deal=deal.public_no, status=status.value,
             confidence=extraction.confidence)
    return Outcome(deal=deal, created=True, changed=incoming)



async def _first_message(session: AsyncSession, ids: list[int] | None,
                         trigger_msg_id: int | None) -> int | None:
    """Найраніше повідомлення заявки — те, з якого видно суть.

    «Найраніше» рахуємо за номером повідомлення в Telegram, а не за нашим
    внутрішнім id: порядок доставки й порядок збереження збігаються не
    завжди, а в чаті людина бачить саме телеграмний.
    """
    pool = list(ids or [])
    if trigger_msg_id is not None:
        pool.append(trigger_msg_id)
    if not pool:
        return None

    found = await session.execute(
        select(TgMessage.tg_message_id)
        .where(TgMessage.id.in_(set(pool)))
        .order_by(TgMessage.tg_message_id)
        .limit(1))
    return found.scalar_one_or_none()


async def _update(session, deal: Deal, extraction, incoming, trigger_msg_id) -> Outcome | None:
    """Доповнює відкриту угоду. Правки людини не чіпає."""
    locked = await _locked_fields(session, deal.id)
    changed: dict = {}

    for field, value in incoming.items():
        if field in locked:
            continue                       # поле підтверджене людиною — AI мовчить
        current = getattr(deal, field, None)
        if current in (None, "UNKNOWN", "") and value is not None:
            setattr(deal, field, value)
            changed[field] = _plain(value)
        elif current is not None and value != current and field in CRITICAL:
            # Критичне поле змінилось — беремо НОВЕ й просимо перевірити.
            #
            # Валюти тут разом із сумою навмисно. Раніше вони не оновлювались,
            # і на «ще треба 50000 гривень» картка старої угоди лишалась із
            # доларами: сума мінялась, валюта — ні. Виходила химера з двох
            # різних угод, причому мовчки.
            #
            # Це не заміна розділенню на дві задачі (див. беклог, «дві угоди
            # підряд») — це лише про те, щоб картка не показувала неправду,
            # поки розділення не зроблено.
            setattr(deal, field, value)
            changed[field] = {"old": _plain(current), "new": _plain(value)}
            # Етап при цьому не чіпаємо: задача, яку сапорт уже взяв у
            # роботу, не має відкочуватись назад через те, що клієнт
            # уточнив суму. Сумнів лишається підказкою на картці.
            if ReviewReason.CONFLICTING_UPDATE.value not in deal.review_reasons:
                deal.review_reasons = [*deal.review_reasons,
                                       ReviewReason.CONFLICTING_UPDATE.value]

    # Сума чи курс приїхали з чату — друга сума має піти за ними.
    #
    # Крім випадку, коли клієнт сам назвав обидві: те, що він сказав
    # уголос, важливіше за наш добуток. Тоді розбіжність між сумами й
    # курсом побачить сапорт — вона вже позначена як CONFLICTING_UPDATE.
    if ({"from_amount", "rate"} & set(changed)) and "to_amount" not in changed:
        if deal_repo.recalc_to_amount(deal, locked):
            changed["to_amount"] = _plain(deal.to_amount)

    if extraction.requisites:
        merged = {**(deal.requisites or {}), **extraction.requisites}
        if merged != deal.requisites:
            deal.requisites = merged
            changed["requisites"] = extraction.requisites

    # Виплати, дописані наступними репліками. Складаємо, а не замінюємо:
    # клієнт часто дає третій рахунок окремим повідомленням, і заміна
    # стерла б два попередні. Повтори прибираємо по масці номера — той
    # самий рахунок у вікні трапляється двічі, коли репліку переслали.
    if extraction.payouts:
        known = (deal.raw_extraction or {}).get("payouts") or []
        seen = {(r.get("kind"), r.get("mask")) for r in known}
        added = [r for r in extraction.payouts
                 if (r.get("kind"), r.get("mask")) not in seen]
        if added:
            deal.raw_extraction = {**(deal.raw_extraction or {}),
                                   "payouts": [*known, *added]}
            changed["payouts"] = len(added)

    if not changed:
        # Мовчазне «нічого не змінилось» виглядає точнісінько як поломка:
        # повідомлення прийшло, аналіз пройшов, картки немає. Пояснюємо явно.
        log.info(
            "resolver.no_changes",
            deal=deal.public_no,
            status=deal.status.value,
            hint="повідомлення влилось у відкриту задачу, нових даних немає",
        )
        return None

    # впевненість перераховуємо як максимум — угода не «глупішає» від нових реплік
    new_conf = max(Decimal(str(extraction.confidence)), deal.confidence_score)
    if new_conf != deal.confidence_score:
        deal.confidence_score = new_conf

    # Набралось достатньо — знімаємо позначку неповноти. Дані дійшли самі
    # з наступних повідомлень, і підказка «перевір» на картці більше не
    # має підстав.
    if new_conf >= Decimal(str(settings.min_confidence)):
        deal.review_reasons = [
            r for r in deal.review_reasons
            if r not in (ReviewReason.LOW_CONFIDENCE.value,
                         ReviewReason.INCOMPLETE.value)]

    deal.revision += 1
    await deal_repo.link_messages(session, deal.id, extraction.source_message_ids, "UPDATED")
    await deal_repo.add_revision(session, deal, changed, "RULE", trigger_msg_id=trigger_msg_id)
    log.info("resolver.updated", deal=deal.public_no, fields=list(changed))
    return Outcome(deal=deal, created=False, changed=changed)


async def _locked_fields(session: AsyncSession, deal_id: int) -> set[str]:

    from fxcore.models.deal import DealFieldSource

    res = await session.execute(
        select(DealFieldSource.field_name).where(
            DealFieldSource.deal_id == deal_id, DealFieldSource.locked.is_(True)
        )
    )
    return set(res.scalars())


def _plain(v):
    return str(v) if isinstance(v, Decimal) else (v.value if hasattr(v, "value") else v)
