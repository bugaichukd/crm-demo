"""Нумерація інвойсів і журнал виставленого.

Номер видається один раз і назавжди: він іде контрагенту в призначенні
платежу, і повторно використати його не можна навіть тоді, коли рахунок
скасували. Тому лічильник тільки зростає, а дірки в нумерації — нормальна
річ, а не привід їх латати.
"""

from datetime import date, datetime, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from fxcore import clients
from fxcore.invoices.models import Preset
from fxcore.logging import get_logger
from fxcore.models.chat import TgChat
from fxcore.models.deal import Deal
from fxcore.models.invoice import Invoice, InvoicePreset

log = get_logger("repo.invoice")

KYIV = ZoneInfo("Europe/Kyiv")

# Скільки номерів поспіль пробуємо, доки не знайдеться вільний. Сотня —
# із запасом: стільки вписаних руками номерів поспіль не буває, а
# нескінченний цикл у видачі номера гірший за чесну відмову.
TRIES = 100


def today() -> date:
    """День за київським часом.

    Рахунок, виставлений о пів на першу ночі, має належати тому дню, коли
    його виставили, а не попередньому. У UTC це було б саме так.
    """
    return datetime.now(KYIV).date()


async def next_number(session: AsyncSession, company, day: date | None = None,
                      *, floor: int = 0) -> str:
    """Наступний номер для цієї компанії на вказаний день.

    День приходить ззовні, а не береться з годинника, бо рахунок не
    завжди виставляють сьогоднішнім числом: клієнт просить документ за
    минулий місяць, і номер має відповідати даті в самому рахунку, а не
    дню, коли його склали. Лічильник у такому разі йде по тому дню — у
    нього своя нумерація, і вона просто продовжиться.

    Вставка з `ON CONFLICT DO UPDATE` замість «порахувати й додати
    одиницю»: підрахунок дав би двом рахункам, створеним одночасно,
    однаковий номер саме в годину пік. Тут рядок дня блокується на час
    оновлення, і паралельні запити отримають 01 і 02.

    `floor` — найбільший номер цього дня, який бачили в таблиці
    замовника. Рахунки виставляють і руками, повз бота, і тоді наш
    лічильник про них не знає. GREATEST піднімає лічильник до баченого й
    веде далі від нього; назад він не опускається ніколи, тому недоступна
    чи порожня таблиця нічого не ламає — просто не піднімає.
    """
    day = day or today()
    for _ in range(TRIES):
        seq = (await session.execute(text("""
            INSERT INTO invoice_seq AS s (day, code, last_no)
                 VALUES (:d, :c, GREATEST(:floor, 0) + 1)
            ON CONFLICT (day, code)
              DO UPDATE SET last_no = GREATEST(s.last_no, :floor) + 1
              RETURNING s.last_no
        """), {"d": day, "c": company.code, "floor": floor})).scalar_one()

        number = company.number_format.format(date=day, seq=seq,
                                              code=company.code)
        if await by_number(session, number) is None:
            return number

        # Номер уже зайнятий — беремо наступний.
        #
        # Лічильник і таблиця рахунків розходяться законним шляхом: номер,
        # вписаний руками, лічильник не рухає (і правильно — разовий
        # номер не має палити порядковий). Але тоді він лишається в
        # таблиці, і автоматичний номер колись у нього впреться.
        #
        # Коштувало це дорого: номер видається ДО складання PDF, тож
        # зіткнення спливало вже на вставці — документ зібрано, номер
        # витрачено, рахунок утрачено. Зовні — «что-то сломалось».
        #
        # Тому перевіряємо тут, де це ще нічого не коштує. Лічильник на
        # кожному колі зростає, тож цикл сходиться.
        log.warning("invoice.number_taken", number=number, code=company.code)

    raise RuntimeError(
        f"Не удалось подобрать свободный номер для {company.code} на "
        f"{day:%d.%m.%Y}: {TRIES} подряд уже заняты. Похоже, счётчик сильно "
        f"отстал от таблицы — скажите администратору.")


async def remember(session: AsyncSession, *, number: str, company,
                   issued_on: date, client_name: str, client_address: str,
                   total: Decimal, currency: str, deal_id: int | None,
                   by: str, file_path: str, lines=()) -> Invoice:
    """Записати виставлений рахунок у власний журнал.

    Валюта приходить окремим параметром, а не з компанії: тепер вона
    належить набору реквізитів, і в тієї самої компанії бувають рахунки
    і в доларах, і в євро.
    """
    row = Invoice(
        number=number,
        company_code=company.code,
        issued_on=issued_on,
        client_name=client_name[:255],
        client_address=client_address,
        total=total,
        currency=currency,
        deal_id=deal_id,
        lines=_lines(lines),
        created_by=by[:255],
        file_path=file_path,
        created_at=datetime.now(timezone.utc),
    )
    session.add(row)
    await session.flush()
    log.warning("invoice.issued", number=number, company=company.code,
                total=str(total), deal=deal_id, by=by)
    return row


async def get(session: AsyncSession, invoice_id: int) -> Invoice | None:
    return await session.get(Invoice, invoice_id)


async def by_number(session: AsyncSession, number: str) -> Invoice | None:
    """Рахунок за номером.

    Потрібен і щоб знайти щойно створений, і щоб перевірити вписаний
    руками номер до складання PDF. Саме до: номер видається раніше за
    документ, і падіння на вставці лишило б по собі зайнятий номер і
    жодного файла.
    """
    found = await session.execute(
        select(Invoice).where(Invoice.number == number.strip()).limit(1))
    return found.scalar_one_or_none()


def _lines(lines) -> list | None:
    """Позиції у вигляді, придатному для зберігання. Порожньо — це None.

    Числа йдуть рядками, а не числами JSON: у JSON немає Decimal, і
    0.1 + 0.2 там уже не 0.3. Для сум, які звіряє бухгалтерія, цього
    досить, щоб одного разу рахунок не зійшовся сам із собою.
    """
    if not lines:
        return None
    return [{"name": ln.name, "cost": str(ln.cost),
             "quantity": str(ln.quantity), "total": str(ln.total)}
            for ln in lines]


async def redo(session: AsyncSession, row: Invoice, *, client_name: str,
               client_address: str, total: Decimal, currency: str,
               issued_on: date, by: str, file_path: str, lines=()) -> Invoice:
    """Перескласти рахунок під тим самим номером.

    Оновлюємо наявний рядок, а не додаємо новий. Номер у рахунка один, і
    два записи з однаковим номером у журналі означали б рівно те, чого ми
    уникаємо: питання «а який із них справжній».

    Лічильник номерів не чіпаємо — номер уже виданий цьому рахунку, і
    переробка його не витрачає.
    """
    row.client_name = client_name[:255]
    row.client_address = client_address
    row.total = total
    row.currency = currency
    row.lines = _lines(lines)
    row.issued_on = issued_on
    row.file_path = file_path
    row.redone_at = datetime.now(timezone.utc)
    row.redone_by = by[:255]
    row.redone_count = (row.redone_count or 0) + 1
    await session.flush()

    log.warning("invoice.redone", number=row.number, by=by,
                total=str(total), times=row.redone_count)
    return row


async def by_client(session: AsyncSession, client_name: str,
                    limit: int = 20) -> list[Invoice]:
    """Що вже виставляли цьому контрагенту. Найсвіжіші перші."""
    rows = await session.execute(
        select(Invoice)
        .where(Invoice.client_name.ilike(f"%{client_name.strip()}%"))
        .order_by(Invoice.id.desc())
        .limit(limit))
    return list(rows.scalars())


async def companies_for_chat(session: AsyncSession, chat_id: int,
                             limit: int = 6) -> list[str]:
    """Коди компаній, від імені яких уже виставляли з цього чату.

    Порядок за частотою: у клієнта зазвичай одна-дві «свої» компанії, і
    саме їх треба показати першими. Решта нікуди не дінеться — вона
    нижче, під рискою.
    """
    rows = await session.execute(text("""
        SELECT i.company_code, COUNT(*) AS uses, MAX(i.id) AS last_id
          FROM invoices i
          JOIN deals d ON d.id = i.deal_id
         WHERE d.chat_id = :chat
      GROUP BY i.company_code
      ORDER BY uses DESC, last_id DESC
         LIMIT :limit
    """), {"chat": chat_id, "limit": limit})
    return [r.company_code for r in rows]


async def by_chat(session: AsyncSession, query: str,
                  limit: int = 12) -> list[Invoice]:
    """Рахунки клієнта за кодом його чату. Найсвіжіші перші.

    Шукаємо через заявку: код чату лежить у назві чату, а рахунок
    привʼязаний до заявки, з якої його виставили. Тому рахунок, у якого
    заявку видалили, сюди не потрапить — звʼязку з клієнтом у нього вже
    немає. Він лишається в журналі й знаходиться за номером.

    Назва контрагента тут не підходить: у документі стоїть юридична
    назва компанії, а шукають за кодом чату, і між ними немає нічого
    спільного.
    """
    term = query.strip()
    q = (select(Invoice)
         .join(Deal, Deal.id == Invoice.deal_id)
         .join(TgChat, TgChat.id == Deal.chat_id))

    # «CL35» і «35» — це код, і порівнювати його треба з кодом. Пошук по
    # назві знаходив би сюди й CL235, і CL313: дві цифри трапляються в
    # назві чату де завгодно.
    if (code := clients.as_code(term)) is not None:
        found = [cid for cid, title in (await session.execute(
            select(TgChat.id, TgChat.title))).all()
            if clients.matches(title or "", *code)]
        if not found:
            return []
        q = q.where(Deal.chat_id.in_(found))
    else:
        q = q.where(TgChat.title.ilike(f"%{term}%"))

    rows = await session.execute(
        q.order_by(Invoice.id.desc()).limit(limit))
    return list(rows.scalars())


async def for_deal(session: AsyncSession, deal_id: int) -> list[Invoice]:
    rows = await session.execute(
        select(Invoice).where(Invoice.deal_id == deal_id)
        .order_by(Invoice.id.desc()))
    return list(rows.scalars())


async def recent_clients(session: AsyncSession, limit: int = 12,
                         like: str = "",
                         chat_id: int | None = None) -> list[tuple[str, str]]:
    """Платники, яким уже виставляли рахунки: (назва, рядки під нею).

    Окремої таблиці під них немає навмисно. Журнал виставленого і є
    списком платників: кожен рахунок уже зберігає і назву, і блок рядків
    під нею, і робить це рівно тоді, коли дані підтвердились — у момент
    створення документа. Окрема таблиця повторювала б це саме, тільки з
    власним життям і власними розбіжностями.

    Порядок за частотою, а не за датою. У компанії з десятком контрагентів
    двоє-троє повторюються щотижня, а решта раз на квартал; якби меню
    шикувалось за часом, щоденний платник щоразу опинявся б у новому
    місці, і рука перестала б його знаходити. Те саме правило, що й у
    наборів реквізитів.

    Без прив'язки до компанії: контрагент належить нам, а не тій із наших
    компаній, від імені якої виставили минулого разу.

    `chat_id` звужує список до платників саме цього клієнтського чату.
    Спільний список на всіх швидко перестає допомагати: контрагентів
    десятки, дванадцять кнопок на екрані, і потрібний у них не
    потрапляє — хоча цьому клієнту його виставляли тричі. Зв'язок є й
    так: рахунок знає заявку, заявка знає чат.
    """
    # Умову по чату додаємо рядком, а не параметром з приведенням типу:
    # «:chat::bigint IS NULL» довелось би перевіряти на живому драйвері,
    # а тут значення або є, або його немає — і другий запит просто не
    # згадує про чат узагалі.
    args: dict = {"limit": limit, "like": like.strip()}
    by_chat = ""
    if chat_id is not None:
        by_chat = "AND d.chat_id = :chat"
        args["chat"] = chat_id

    rows = await session.execute(text(f"""
        SELECT i.client_name,
               (ARRAY_AGG(i.client_address ORDER BY i.id DESC))[1] AS details,
               COUNT(*) AS uses,
               MAX(i.id)  AS last_id
          FROM invoices i
          LEFT JOIN deals d ON d.id = i.deal_id
          -- «Забутий» платник: рахунки до моменту, коли його прибрали,
          -- у підказки не йдуть (scripts/forget_payer.py). Нові — йдуть.
          LEFT JOIN saved_texts f ON f.kind = 'payer_forget'
                                 AND lower(f.label) = lower(i.client_name)
         WHERE i.client_name <> ''
           AND (f.id IS NULL OR i.id > CAST(f.body AS BIGINT))
           AND (:like = '' OR i.client_name ILIKE '%' || :like || '%')
           {by_chat}
      GROUP BY i.client_name
      ORDER BY uses DESC, last_id DESC
         LIMIT :limit
    """), args)
    return [(r.client_name, r.details or "") for r in rows]


# ─────────────────────── збережені реквізити ───────────────────────


def _as_preset(row: InvoicePreset) -> Preset:
    return Preset(label=row.label, currency=row.currency, notes=row.notes,
                  saved_id=row.id)


async def presets(session: AsyncSession, code: str) -> list[Preset]:
    """Збережені набори цієї компанії, найуживаніші першими.

    Порядок саме такий, а не за часом: у компанії з чотирма наборами один
    використовують щодня, а решту раз на місяць. Якби меню вишиковувалось
    за датою, щоденний набір щоразу опинявся б у різному місці, і рука
    перестала б його знаходити.
    """
    rows = await session.execute(
        select(InvoicePreset)
        .where(InvoicePreset.company_code == code)
        .order_by(InvoicePreset.uses.desc(), InvoicePreset.used_at.desc()))
    return [_as_preset(row) for row in rows.scalars()]


async def save_preset(session: AsyncSession, code: str, preset: Preset,
                      by: str) -> int:
    """Запам'ятати набір. Повертає ключ рядка.

    Повторне збереження під тією ж назвою не плодить дублікат, а оновлює
    вміст. Так виправляється описка в номері рахунка: людина вписує блок
    ще раз, правильно, під тією ж назвою, і зайвої кнопки не з'являється.
    """
    now = datetime.now(timezone.utc)
    row_id = (await session.execute(text("""
        INSERT INTO invoice_presets AS p
               (company_code, label, currency, notes,
                created_by, created_at, used_at, uses)
        VALUES (:code, :label, :cur, :notes, :by, :now, :now, 0)
        ON CONFLICT (company_code, label) DO UPDATE
           SET currency = EXCLUDED.currency,
               notes    = EXCLUDED.notes
        RETURNING p.id
    """), {"code": code, "label": preset.label[:64],
           "cur": preset.currency[:8], "notes": preset.notes,
           "by": by[:255], "now": now})).scalar_one()

    log.info("invoice.preset_saved", company=code, label=preset.label, by=by)
    return int(row_id)


async def touch_preset(session: AsyncSession, saved_id: int) -> None:
    """Відзначити, що набором скористались.

    Потрібне лише для порядку в меню, тому помилка тут нічого не варта:
    рахунок уже складено, і падати через лічильник немає сенсу.
    """
    if not saved_id:
        return
    await session.execute(text("""
        UPDATE invoice_presets SET uses = uses + 1, used_at = :now
         WHERE id = :id
    """), {"id": saved_id, "now": datetime.now(timezone.utc)})


async def forget_preset(session: AsyncSession, saved_id: int) -> Preset | None:
    """Прибрати набір із меню. Повертає те, що прибрали.

    Повертаємо саме реквізити, а не «вийшло чи ні»: людина має побачити в
    підтвердженні, що зникло, і помітити, якщо натиснула не туди. Уже
    виставлені рахунки це не зачіпає — там реквізити надруковані в
    документі.
    """
    row = await session.get(InvoicePreset, saved_id)
    if row is None:
        return None
    gone = _as_preset(row)
    await session.execute(
        delete(InvoicePreset).where(InvoicePreset.id == saved_id))
    log.warning("invoice.preset_forgotten", company=row.company_code,
                label=row.label)
    return gone
