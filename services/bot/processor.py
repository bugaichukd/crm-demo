"""Обробка вікна чату: коли настала тиша — витягнути угоду й показати оператору."""

from aiogram import Bot
from sqlalchemy import select

from fxcore.config import settings
from fxcore.db import SessionFactory
from fxcore.extraction.rules import (
    THRESHOLD_COLD,
    THRESHOLD_WARM,
    Msg,
    extract,
    score_message,
    split_windows,
)
from fxcore.logging import get_logger
from fxcore.models.chat import TgChat
from fxcore.repositories import deal as deal_repo
from fxcore.repositories import lexicon as lex_repo
from fxcore.repositories import message as msg_repo
from fxcore.repositories import staff as staff_repo
from fxcore.services import chat_context, resolver
from services.bot import boards
from services.bot.window import Debouncer

log = get_logger("bot.processor")

# Повідомлення, які бот відклав сам: пачка PayPal, підпис до медіа,
# підтвердження виплати. Їх не переоцінюють і не дають у розбір заявки.
SET_ASIDE = {"PAYPAL", "MEDIA", "PROOF"}


async def extract_from_window(bot: Bot, chat_id: int) -> None:
    """chat_id — внутрішній id таблиці tg_chats, не telegram."""
    async with SessionFactory() as session:
        chat = (await session.execute(
            select(TgChat).where(TgChat.id == chat_id)
        )).scalar_one_or_none()
        if chat is None or not chat.is_enabled:
            return

        rows = await msg_repo.recent(session, chat_id, limit=chat.window_size,
                                     max_age_minutes=settings.window_minutes)
        if not rows:
            return

        lex = await lex_repo.load(session)

        # Якщо в чаті вже є відкрита угода — розмова триває, і короткі
        # уточнення («в братиславе», «курс 43.12», «лучше 10000») треба
        # враховувати. Поза розмовою поріг лишається суворим.
        has_open = await deal_repo.has_open_in_chat(session, chat.id)
        threshold = THRESHOLD_WARM if has_open else THRESHOLD_COLD

        # Переоцінюємо ЗАВЖДИ, а не тільки коли is_noise порожній.
        # Правила фільтра й словник змінюються, і кешований вердикт «шум»
        # інакше лишався б назавжди: повідомлення, відкинуте старою версією,
        # ніколи б не потрапило в угоду. Оцінка дешева — регулярки й словник.
        # У клієнтському чаті пишуть не лише клієнти: сапорт надсилає туди
        # інвойс, оператор — шаблон видачі й «12651 зайшли». Розпізнавач
        # оцінює їх як заявку, причому шаблон видачі на максимальний бал —
        # і сума ПІСЛЯ комісії перезаписала б суму клієнта. Тому все, що
        # написали свої, у сигнал не йде.
        our_people = await staff_repo.ids(session)

        for r in rows:
            # Частина пачки PayPal (блок платника, підтвердження) або
            # підпис до медіа — у розпізнавання не йде. Див. paypal_live.
            if r.gate_reasons and set(r.gate_reasons) & SET_ASIDE:
                r.is_noise = True
                continue
            if (r.tg_user_id and r.tg_user_id in our_people
                    and not (r.raw or {}).get("as_client")):
                r.is_noise = True
                r.signal_score = 0
                r.gate_reasons = ["STAFF"]
                continue
            score, reasons = score_message(r.text, lex)
            r.is_noise = score < threshold
            r.signal_score = round(score, 3)
            r.gate_reasons = reasons or None

        # угоди ведемо окремо по кожній reply-гілці
        by_thread: dict[str, list] = {}
        for r in rows:
            by_thread.setdefault(r.thread_key, []).append(r)

        for thread_key, msgs in by_thread.items():
            # Клієнт може назвати дві заявки поспіль: «250к грн на карту,
            # и еще 5000 долларов наличными в Одессе». Раніше вікно
            # різалось по ОСТАННІЙ межі й розбиралась лише друга заявка —
            # перша зникала мовчки, без картки й без рядка в лозі.
            #
            # Тепер розбираємо кожен відрізок окремо, від старішого до
            # новішого. Кожен живе у власній гілці, тому правило «одна
            # відкрита задача на гілку» більше їх не склеює.
            parts = split_windows(msgs, lex)
            if len(parts) > 1:
                log.info(
                    "window.parallel",
                    chat=chat.tg_chat_id,
                    thread=thread_key,
                    parts=len(parts),
                    sizes=[len(p) for _, p in parts],
                )

            for boundary, part in parts:
                await _one_deal(bot, session, chat, lex, threshold,
                                thread_key, boundary, part)

        await session.commit()


def _piece_key(m) -> str:
    """Адреса повідомлення або його шматка — те саме, що дає split_windows."""
    return getattr(m, "key", None) or str(m.id)


async def _one_deal(bot, session, chat: TgChat, lex, threshold: float,
                    thread_key: str, boundary: str | None, msgs: list) -> None:
    """Розібрати один відрізок вікна — рівно одну заявку.

    boundary — id повідомлення, яким клієнт оголосив цю заявку («есть еще
    одна задача»). None означає, що відрізок перший у вікні.
    """
    meaningful = [m for m in msgs if not m.is_noise]

    if not meaningful:
        # усе відфільтровано як шум — логуємо явно, інакше не зрозуміти,
        # чи фільтр спрацював правильно, чи щось зламалось
        log.info(
            "window.all_noise",
            chat=chat.tg_chat_id,
            thread=thread_key,
            total=len(msgs),
            scores=[
                (f"{(m.text or '')[:25]}", float(m.signal_score or 0),
                 ",".join(m.gate_reasons or []) or "-")
                for m in msgs[-5:]
            ],
        )
        return

    # Блок платника PayPal, підпис до медіа й підтвердження з хешем — не
    # частина розмови про нову заявку. Доти вони йшли в розбір як контекст,
    # і блок платника, що лишився у вікні, робив «можете принять 5000
    # payoneer?» заявкою «Прием PayPal».
    extraction = extract(
        [Msg(id=m.id, text=m.text, sender=m.sender_name, has_media=m.has_media,
             staff="STAFF" in (m.gate_reasons or []))
         for m in msgs
         if not (m.gate_reasons and set(m.gate_reasons) & SET_ASIDE)],
        lex,
        threshold=threshold,
    )

    # Межу знає викликач: він і різав вікно. Усередині відрізка її вже не
    # видно — слабка межа («и еще 5000 наличными») розпізнається лише за
    # сумою, яка стояла ДО неї, а вона лишилась у попередньому відрізку.
    # Без цього рядка ключ гілки в другої заявки щоразу виходив би інший.
    extraction.split_key = boundary

    # «еще раз так же» — беремо зразком останню завершену угоду
    if extraction.repeat_previous:
        sample = await deal_repo.last_closed(session, chat.id)
        repeated = chat_context.apply_previous_deal(extraction, sample)
        if repeated:
            log.info(
                "context.repeated",
                chat=chat.tg_chat_id,
                sample=sample.public_no,
                fields=repeated,
            )
        elif sample is None:
            log.info("context.repeat_no_sample", chat=chat.tg_chat_id)

    # доповнюємо типовим для цього чату — тільки порожні поля
    defaults = await chat_context.learn(session, chat.id)
    assumed = chat_context.apply(extraction, defaults)
    if assumed:
        log.info(
            "context.assumed",
            chat=chat.tg_chat_id,
            fields=assumed,
            based_on=defaults.based_on,
        )

    # невідомі слова зі значущих повідомлень — у чергу на поповнення словника
    if extraction.unknown_terms:
        await lex_repo.record_candidates(
            session,
            extraction.unknown_terms,
            sample=next((m.text for m in reversed(meaningful) if m.text), None),
        )

    log.info(
        "window.analyzed",
        chat=chat.tg_chat_id,
        thread=thread_key,
        total=len(msgs),
        meaningful=len(meaningful),
        confidence=extraction.confidence,
    )

    # Клієнт сказав «есть еще одна задача» — це окрема угода, і жити вона
    # має у власній гілці. Інакше правило «одна відкрита задача на гілку»
    # приліпило б її до першої, і на дошці була б одна картка з
    # переплутаними даними обох.
    #
    # Ключ будуємо з id самого повідомлення-межі, а не з лічильника: вікно
    # аналізується наново після кожної репліки, і будь-що змінне
    # породжувало б нову задачу щоразу.
    effective_thread = thread_key
    if boundary is not None:
        effective_thread = f"{thread_key}#s{boundary}"
        log.info("window.split", chat=chat.tg_chat_id,
                 thread=effective_thread, after_msg=boundary)
    else:
        # Межа могла випасти з вікна.
        #
        # Слабка межа («а еще 3000 евро на карту») розпізнається лише
        # тоді, коли сума першої заявки ще видно перед нею. Мине година —
        # перші репліки з вікна підуть, межа опиниться першою, і той
        # самий відрізок раптом виглядатиме як звичайний початок розмови.
        # Тоді друга заявка пішла б у гілку першої: спершу дописала б
        # чужу картку, а після її закриття завела б собі дубль.
        #
        # Тому питаємо базу: якщо задача з таким ключем уже заведена —
        # вона й далі та сама, незалежно від того, що видно у вікні.
        candidate = f"{thread_key}#s{_piece_key(msgs[0])}"
        if await deal_repo.get_open(session, chat.id, candidate) is not None:
            effective_thread = candidate
            log.info("window.split_recovered", chat=chat.tg_chat_id,
                     thread=candidate)

    outcome = await resolver.resolve(
        session,
        chat_id=chat.id,
        thread_key=effective_thread,
        extraction=extraction,
        trigger_msg_id=meaningful[-1].id,
    )

    last_text = next((m.text for m in reversed(meaningful) if m.text), None)

    if outcome is not None:
        await session.flush()
        await _publish(bot, session, outcome, chat, last_text)
    else:
        # Змін немає, але картка могла лишитись застарілою після збою
        # доставки. Без цієї перевірки розбіжність жила б вічно.
        await _refresh_stale(bot, session, chat, effective_thread, last_text)

        await session.commit()


async def _publish(bot, session, outcome, chat: TgChat, last_text: str | None) -> None:
    """Показати задачу на дошках.

    Уся логіка «куди й що» живе в boards.sync: одна дія має оновлювати
    обидві дошки, і дублювати це знання тут означало б рано чи пізно
    розійтись із ним.
    """
    # Нова заявка перевидає список унизу чату: саме заради неї туди й
    # дивляться. Оновлення наявної задачі лишає список на місці.
    await boards.sync(bot, session, outcome.deal, list_bump=outcome.created)


async def _refresh_stale(bot, session, chat: TgChat, thread_key: str,
                         last_text: str | None) -> None:
    """Догнати картку, яка відстала від бази.

    Спрацьовує, коли доставка колись не вдалася: у базі є зміни, а на дошці
    старі цифри. Визначаємо це порівнянням card_rev із revision, а не
    прапорцем — так механізм працює і для збоїв, що сталися до його появи.
    """
    deal = await deal_repo.get_open(session, chat.id, thread_key)
    if deal is None or not deal_repo.card_is_stale(deal):
        return

    log.info("publish.stale_detected", deal=deal.public_no, revision=deal.revision)
    await boards.sync(bot, session, deal)


def build_debouncer(bot: Bot) -> Debouncer:
    async def callback(chat_id: int) -> None:
        await extract_from_window(bot, chat_id)

    return Debouncer(callback)


async def recover_pending(bot: Bot, debouncer: Debouncer) -> int:
    """Догнати те, що лишилось необробленим після перезапуску.

    Таймери тиші живуть у пам'яті процесу й гинуть разом із ним. Без цього
    повідомлення з is_noise IS NULL чекали б наступної репліки в чаті —
    а якщо розмова вже закінчилась, задача просто загубилась би.
    """
    from sqlalchemy import distinct

    from fxcore.models.message import TgMessage

    async with SessionFactory() as session:
        res = await session.execute(
            select(distinct(TgMessage.chat_id))
            .join(TgChat, TgChat.id == TgMessage.chat_id)
            .where(TgMessage.is_noise.is_(None), TgChat.is_enabled.is_(True))
        )
        chat_ids = list(res.scalars())

    for cid in chat_ids:
        debouncer.bump(cid, delay=3)

    if chat_ids:
        log.info("startup.recovered", chats=len(chat_ids))
    return len(chat_ids)
