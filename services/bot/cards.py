"""Картки задач.

Карток буде багато — десятки на день в одному чаті. Тому головний критерій
тут не повнота, а те, скільки місця картка займає на екрані: сапорт має
бачити список задач, а не гортати одну.

Усе рідше потрібне сховано під «⋯». Усе, що взагалі не потрібне на дошці,
не показується: хто захоче подробиць — натисне «В чат» і прочитає розмову.

Мова російська — картки бачать співробітники замовника.
"""

import html as _html
from decimal import Decimal

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from fxcore import flow, oprecord
from fxcore.enums import (
    EDITABLE_FIELDS,
    OPERATION_CHOICES,
    OPERATION_LABEL,
    PRIORITY_CRITICAL,
    PRIORITY_ICON,
    PRIORITY_LABEL,
    PRIORITY_NORMAL,
    STATUS_ICON,
    status_line,
    DealStatus,
    ReviewReason,
    next_stage,
)

# Назв способів оплати біля сум більше немає.
#
# Раніше картка писала «5 000 USD нал» або «… Payoneer», і виходило два
# класифікатори однієї операції: тип угоди зі списку 1С і спосіб оплати
# збоку від суми. Вони розходились — тип каже «Прием Payoneer», а сума
# підписана «нал», — і кожен читав той, що ближче до ока.
#
# Класифікує операцію рівно одне: тип, і тільки той, який дав замовник.
# Сам спосіб оплати нікуди не подівся: він лишається в базі й бере
# участь у виведенні типу — просто більше не сперечається з ним на очах.

# Статуси, за яких задача стоїть і має пояснення. Причина показується
# завжди: затримка без причини — марна інформація.
STOPPED = (DealStatus.ON_HOLD, DealStatus.PROBLEM, DealStatus.CONSULTATION)



def _esc(text) -> str:
    """Людський текст у картку. «<» у коментарі чи назві чату інакше
    ламав розмітку, і Telegram відкидав картку цілком."""
    return _html.escape(str(text or ""), quote=False)

def money(v: Decimal | None) -> str:
    """12000 → «12 000», 496200.00 → «496 200»"""
    if v is None:
        return "?"
    # До копійок: у базі суми з чотирма знаками, і «50 352,4700» читалось
    # як технічний вивід, а не сума.
    q = (v.quantize(Decimal("1")) if v == v.to_integral_value()
         else v.quantize(Decimal("0.01")))
    whole, _, frac = str(q).partition(".")
    grouped = f"{int(whole):,}".replace(",", " ")
    return f"{grouped},{frac}" if frac and frac != "00" else grouped


def short_amount(deal) -> str:
    """Сума одним словом для списків: що платить клієнт, а якщо це
    невідомо — що він отримує, зі стрілкою.

    У «Продаже БН» клієнт називає, скільки хоче отримати, і бік «платить»
    порожній, доки не порахують тариф. Без цього список показував би
    «? USDT» — ніби суму загубили.
    """
    if deal.from_amount is None and deal.to_amount is not None:
        return f"→ {money(deal.to_amount)} {deal.to_currency or ''}".strip()
    return f"{money(deal.from_amount)} {deal.from_currency or ''}".strip()


def supports_links(tg_chat_id: int) -> bool:
    """Чи можна взагалі послатись на повідомлення цього чату.

    Тільки супергрупи мають адресовані повідомлення. У звичайної групи
    посилання t.me/c/… не існує як явища — це обмеження Telegram, а не
    наше. Ознака супергрупи — префікс -100 в ідентифікаторі.
    """
    return str(tg_chat_id).startswith("-100")


def chat_link(tg_chat_id: int, msg_id: int | None) -> str | None:
    """Посилання на повідомлення в чаті.

    Працює лише для супергруп: у звичайної групи повідомлення не має адреси,
    а в приватному чаті посилання й не потрібне. Повертаємо None, а не
    зіпсоване посилання — краще без кнопки, ніж кнопка в нікуди.
    """
    if msg_id is None or not supports_links(tg_chat_id):
        return None
    return f"https://t.me/c/{str(tg_chat_id)[4:]}/{msg_id}"


def _side(amount, currency, method=None) -> str:
    """«5 000 USD» — сума й валюта, більше нічого.

    `method` лишився в підписі, бо викликів кілька й усі передають його
    позиційно; сам він більше не друкується — див. коментар угорі файлу.

    Порожній бік раніше друкувався як «? ?» — два знаки питання підряд
    виглядають як помилка розбору, хоча означають звичайне «клієнт про
    це ще не сказав». Один знак питання каже те саме й не лякає.
    """
    parts = []
    if amount is not None:
        parts.append(money(amount))
    if currency:
        parts.append(currency)
    return " ".join(parts) if parts else "?"


def _who(deal) -> str:
    """Хто зараз веде задачу. Ім'я важливіше за статус: воно відповідає
    на питання «до кого йти», а статус лише пояснює, чому досі не готово.

    Ім'я — посилання на акаунт, а не просто текст. Адреса `tg://user?id=`
    відкриває профіль по числовому id, тому працює навіть у того, хто не
    завів собі імені користувача, — а таких у робочих чатах чимало.

    Нік показуємо додатково й лише коли він є: за ним людину шукають
    очима й називають уголос, а натискають однаково по імені.
    """
    req = deal.requisites or {}
    side = "_operator" if deal.at_operator else "_support"
    name = req.get(f"{side}_name")
    if not name:
        return ""

    nick, uid = req.get(f"{side}_nick"), req.get(f"{side}_uid")
    shown = f"{name} @{nick}" if nick else name
    if uid:
        return f' · <a href="tg://user?id={uid}">{shown}</a>'
    return f" · {shown}"


def money_sides(deal) -> str | None:
    """«Получаем 10 075,57 USDT · Отдаём 10 000 EUR» — словами, без стрілки.

    Стрілку в шапці команда читала по-різному (хто кому платить), і в
    Продажі БН виходило, що шапка й кнопки суперечать одна одній. Цей
    рядок прямо каже, що отримуємо ми й що віддаємо ми.
    """
    if deal.from_amount is None and deal.to_amount is None:
        return None
    return (f"📥 Получаем: <b>{_side(deal.from_amount, deal.from_currency)}</b>"
            f" · 📤 Отдаём: <b>{_side(deal.to_amount, deal.to_currency)}</b>")


def deal_body(deal) -> str:
    """Сам обмін одним рядком: що віддають → що отримують, і де.

    Окремо від картки, бо той самий рядок потрібен і в підтвердженнях,
    і в переліках. Порожня заявка сюди теж заходить — вона нормальна.
    """
    certain = (deal.raw_extraction or {}).get("direction_certain", True)
    arrow = " → " if certain else " ↔ "

    if deal.from_amount is None and deal.to_amount is None:
        # Ні суми, ні курсу — і це не запит реквізитів. Тобто розпізнавач
        # узяв за заявку щось інше. Раніше тут стояв прочерк, і картка
        # виглядала так, ніби бот загубив цифри; насправді їх не було з
        # самого початку, і сказати про це прямо чесніше.
        asked = (deal.raw_extraction or {}).get("new_request")
        if deal.rate is None and not asked:
            return "❓ <b>Бот не разобрал эту заявку</b>"
        return f"<i>«{(deal.ai_summary or 'без деталей')[:90]}»</i>"

    body = (_side(deal.from_amount, deal.from_currency, deal.from_method)
            + arrow
            + _side(deal.to_amount, deal.to_currency, deal.to_method))

    # Місто розпізнається давно, але на картці його не було — а це перше,
    # що питає оператор перед видачею.
    if deal.city_from and deal.city_to and deal.city_from != deal.city_to:
        body += f"  ·  {deal.city_from} → {deal.city_to}"
    elif deal.city:
        body += f"  ·  {deal.city}"
    return body


# Чого може бракувати в заявці й як про це спитати людською мовою.
#
# Порядок — від найпотрібнішого: без суми заявки немає взагалі, без
# валюти сума нічого не означає, тип операції потрібен для обліку.
# Назви полів тут навмисно не збігаються з назвами кнопок один в один:
# кнопка називає, що редагуємо, а цей список — чого бракує.
MISSING_ASK: tuple[tuple[str, str], ...] = (
    ("from_amount", "сколько платит клиент"),
    ("from_currency", "в какой валюте он платит"),
    ("to_currency", "какую валюту он получает"),
    ("operation_type", "тип операции"),
)


def missing_fields(deal) -> list[str]:
    """Чого бракує, щоб заявка була заявкою.

    Повертаємо список, а не «повна чи ні»: людина має одразу побачити,
    що саме дописати, а не з'ясовувати це по одному полю за спробу. Це
    те саме правило, за яким зроблена перевірка банківських реквізитів в
    інвойсах, і з тієї ж причини.
    """
    out = []
    for field, ask in MISSING_ASK:
        value = getattr(deal, field, None)
        if field == "from_amount" and value is None \
                and getattr(deal, "to_amount", None) is not None:
            # Клієнт назвав, скільки хоче отримати. Скільки він заплатить,
            # порахує тариф — це не прогалина в заявці.
            continue
        if field == "operation_type":
            if value not in OPERATION_CHOICES:
                out.append(ask)
        elif value is None or value == "":
            out.append(ask)
    return out


def unclear_lines(deal) -> list[str]:
    """Пояснення для заявки, яку бот не розібрав.

    Раніше тут стояв один рядок: «бот принял обычное сообщение за
    заявку». Він чесний, але нічого не вимагає — людина читала його й
    ішла далі, а заявка висіла в списку зі знаком питання.

    Замовник попросив інше: бот має сказати, що саме прочитав, чого йому
    бракує, і що зараз натиснути. Тоді це не скарга, а робота на один
    дотик.
    """
    gaps = missing_fields(deal)
    if not gaps:
        return []

    # Порожня заявка й неповна — різні випадки, і пояснення в них різне.
    #
    # Неповній бракує одного-двох полів, решта на місці, і людині досить
    # знати, чого саме. Порожня це зовсім інше: бот зробив заявку зі
    # звичайної репліки, і тут треба сказати все — що прочитав, чого
    # бракує й що натиснути, — інакше картка висить зі знаком питання, а
    # чекає вона насправді однієї дії.
    blank = (deal.from_amount is None and deal.to_amount is None
             and deal.rate is None
             and not (deal.raw_extraction or {}).get("new_request"))
    if not blank:
        return ["<b>Не хватает:</b> " + ", ".join(gaps) + "."]

    out = []
    if deal.ai_summary:
        out.append(f"🔎 <i>Бот прочитал: «{deal.ai_summary[:120]}»</i>")
    out.append("<b>Нужно указать:</b> " + ", ".join(gaps) + ".")
    out.append("<i>Нажмите «Дописать, что бот не разобрал ✏️» под этой "
               "карточкой и впишите недостающее. Если это вообще не "
               "заявка, а обычное сообщение из чата, нажмите «Удалить "
               "заявку 🗑» там же.</i>")
    return out


def payout_lines(deal) -> list[str]:
    """Перелік виплат: скільки, куди й кому.

    З'являється тільки тоді, коли адрес більше однієї. Одна виплата вже
    описана сумами вгорі картки, і повторювати її списком означало б
    написати те саме двічі.

    Номери маскуються скрізь у системі, тому й тут вони неповні: оператор
    бачить, скільки й кому, а повний номер бере в чаті клієнта кнопкою
    переходу. Написати про це прямо доводиться — інакше маска читається
    як загублені цифри.
    """
    rows = (deal.raw_extraction or {}).get("payouts") or []
    if len(rows) < 2:
        return []

    out = ["💸 <b>Выплатить по этой заявке:</b>"]
    for i, r in enumerate(rows, 1):
        amount = money(Decimal(r["amount"])) if r.get("amount") else "?"
        where = " ".join(p for p in (r.get("bank"), r.get("mask")) if p)
        parts = [f"{amount} {r.get('currency') or ''}".strip(), where]
        if r.get("name"):
            parts.append(r["name"])
        out.append(f"{i}. " + " · ".join(p for p in parts if p))

    total = {}
    for r in rows:
        if r.get("amount") and r.get("currency"):
            total[r["currency"]] = total.get(r["currency"], Decimal(0)) \
                + Decimal(r["amount"])
    if len(rows) > 1 and total:
        out.append("<b>Итого: </b>"
                   + " + ".join(f"{money(v)} {c}" for c, v in total.items()))

    out.append("<i>Номера показаны частично, полные есть в чате клиента.</i>")
    return out


def _sections(deal, chat_title: str, comments=()) -> dict[str, list[str]]:
    """Дані заявки, розкладені по секціях. Однакові для всіх, хто її бачить.

    Раніше в оператора була своя, коротша картка: текст задачі, курс,
    етап — і все. Задумка була та, що параметри угоди його не стосуються,
    бо він робить те, що написав сапорт. На практиці вийшло навпаки:
    оператор бачив менше, ніж сапорт, про ту саму заявку, і на питання
    «а скільки там гривень» обидва дивились у різні екрани й називали
    різні числа. Замовник попросив звести до одного, і це правильно:
    різні картки однієї задачі — це два джерела правди.

    Порядок рядків — від замовника, і він відповідає порядку читання:
    з ким працюємо, про що домовились, де це зараз, чим оформлюється,
    почім, і куди йти далі.

    Значки стоять праворуч від слова, а не ліворуч. Ліворуч вони
    вишиковувались у стовпчик і читались як список іконок, у якому
    доводиться шукати потрібний рядок; праворуч кожен належить своєму
    слову й не змагається з сусіднім.

    Секції, а не суцільний список. Картка росла рядок за рядком, і
    врешті все — сума, етап, реквізити, тривоги, коментарі — стояло одним
    стовпчиком тим самим шрифтом. Замовник сказав прямо: «дуже
    зливається». Тому кожна група тепер окремо, а збирає їх `_compose`
    через порожній рядок.
    """
    # Сам обмін — жирним: це рядок, який читають першим і звіряють із
    # чатом. Пояснення «бот не разобрал» уже має власну розмітку.
    # Шапка — один рядок: номер, чат, тип і сума. Замовник читає картку
    # саме в такому порядку, і чотири короткі відповіді в одному рядку
    # знаходяться оком швидше, ніж три окремі рядки під ними.
    body = deal_body(deal)
    unclear = body.startswith(("❓", "<i>"))
    head = [header_line(deal, chat_title, None if unclear else body)]
    if unclear:
        head.append(body)
    elif (sides := money_sides(deal)):
        head.append(sides)
    head += unclear_lines(deal)
    alerts: list[str] = []
    lines = [f"Этап сделки: {status_line(deal.status)}"]
    money_part: list[str] = []

    # Хто веде заявку — окремим рядком, а не хвостом до етапу. Це різні
    # питання («де заявка» і «до кого йти»), і склеєні в один рядок вони
    # читались як одне ціле, у якому ім'я губилось.
    #
    # Тепер рядок називає ще й бік. Слово «Ответственный» не відрізняло
    # сапорта від оператора, і в заявки, переданої оператору, вигляд був
    # такий самий, як у тієї, що лежить у сапорта: ім'я є, а чиє воно —
    # здогадуйся. Замовник попросив писати прямо.
    side = "оператора" if deal.at_operator else "саппорта"
    who = _who(deal)
    if who:
        lines.append(f"В работе у {side}: {who.lstrip(' ·')}")
    elif deal.at_operator:
        lines.append("В работе у оператора, имя пока не известно")

    # Тільки типи зі списку замовника. У базі лишились успадковані
    # узагальнення — «Обмен», «Перевод», — і показувати їх не можна:
    # операцію класифікує тип, і тип має бути той, який дав замовник.
    # Стара заявка з чужим типом виглядає як незаповнена, і це чесно —
    # заповненою вона ніколи й не була.
    # Тип і в шапці, і окремим рядком — так попросив замовник.
    if deal.operation_type in OPERATION_CHOICES:
        lines.append(f"Тип сделки: {OPERATION_LABEL[deal.operation_type]} 🏷")

    # Термінова — окремим рядком, а не значком біля номера. Значок біля
    # номера ділив увагу з етапом, а це різні питання: «наскільки
    # горить» і «де воно зараз».
    if deal.priority >= PRIORITY_CRITICAL:
        alerts.append(f"{PRIORITY_LABEL[PRIORITY_CRITICAL]} "
                     f"{PRIORITY_ICON[PRIORITY_CRITICAL]}")

    # Курс і тариф — свій рядок і тільки коли є. Порожній рядок «Курс: —»
    # питає більше, ніж відповідає.
    money_terms = []
    if deal.rate is not None:
        money_terms.append(f"Курс {_pct(deal.rate)}")
    if deal.tariff is not None:
        money_terms.append(f"Тариф {_pct(deal.tariff)}%")
    if money_terms:
        lines.append(" · ".join(money_terms) + " 💱")

    # Розрахунок, узятий із чату. Стоїть під сумами й курсом, бо саме
    # звідти вони взялись: людина має бачити, з чого вийшло число на
    # картці, не шукаючи те повідомлення в переписці.
    if (raw := (deal.raw_extraction or {}).get("calc")):
        lines.append(f"🧮 <code>{raw[:80]}</code>")

    money_part.extend(payout_lines(deal))

    # Привід звірити картку з чатом.
    #
    # Раніше на це вказував окремий статус «Нужна проверка» — тобто
    # сумнів розпізнавання підмінював собою стан задачі. Статусу більше
    # немає, а сумнів лишився й стоїть тепер там, де від нього є користь:
    # поруч із даними, яких він стосується.
    #
    # Рядок один, навіть коли приводів кілька: два попередження підряд
    # читаються як поломка, а дія від них однакова — відкрити чат.
    doubts = set(deal.review_reasons or ())
    if ReviewReason.CONFLICTING_UPDATE.value in doubts:
        # Клієнт назвав іншу суму або валюту, ніж була в картці. Раніше
        # картка мовчки показувала нові дані — і виглядало це так, ніби
        # бот переплутав.
        alerts.append("⚠️ <i>Клиент назвал другую сумму или валюту, чем "
                     "стояла в карточке. Бот подставил новые числа, "
                     "поэтому откройте чат и проверьте, какие из них "
                     "верные.</i>")
    elif doubts & {ReviewReason.INCOMPLETE.value,
                   ReviewReason.LOW_CONFIDENCE.value}:
        alerts.append("⚠️ <i>Бот разобрал переписку не полностью, потому "
                     "что часть данных он не нашёл или не уверен в них. "
                     "Сверьте с чатом и допишите недостающее.</i>")

    # Затримка без причини — марна інформація, тому причину показуємо завжди
    if deal.hold_reason and deal.status in STOPPED:
        alerts.append(_reason_line(deal))

    # Реквізити операції — обом сторонам і на обох картках.
    #
    # Саппорт відправляє клієнту те, що вписав оператор; оператор платить
    # за тим, що вписав саппорт. Якби кожен бачив лише своє, вони б і далі
    # пересилали це одне одному в чаті.
    if (rows := oprecord.rows(deal, oprecord.PAYIN)):
        # Бот відправив їх клієнту сам — так і пишемо: сапорту не треба
        # нічого пересилати.
        told = any(not r.get("deleted")
                   for r in (deal.requisites or {}).get("_to_client") or [])
        # НЕ «head»: так у _sections зветься шапка картки, і перезаписаний
        # рядком список склеювався по літері — Telegram відкидав картку.
        payin_title = ("📨 <b>Отправлено клиенту:</b>\n" if told
                       else "📨 <b>Реквизиты для зачисления:</b>\n")
        money_part.append(payin_title + oprecord.short(rows))
    if (rows := oprecord.rows(deal, oprecord.CLIENT_REQ)):
        money_part.append("💳 <b>Реквизиты клиента:</b>\n" + oprecord.short(rows))

    # Скільки грошей уже підтверджено. Рядок потрібен саме тоді, коли
    # зайшло не все: інакше оператор тримає цю арифметику в голові.
    got = oprecord.credited(deal)
    want = oprecord.expected(deal)
    if (owed := oprecord.debt(deal)) is not None:
        cur = f" {deal.from_currency}" if deal.from_currency else ""
        money_part.append(
            f"🔴 <b>Долг клиента: {money(owed)}{cur}</b>\n"
            f"<i>Если от клиента пришла только часть долга, ответьте на "
            f"эту карточку суммой, которая пришла, например 3000. В личке "
            f"с ботом просто напишите эту сумму. Если пришёл весь остаток, "
            f"ответьте на карточку плюсом или нажмите «➕ Пришёл "
            f"остаток».</i>")
    if got:
        line = f"💰 <b>Зашло:</b> {money(got)}"
        if want is not None and got < want:
            line += f" из {money(want)} · <i>не хватает {money(want - got)}</i>"
        money_part.append(line)

    # Усі файли заявки — рядком, щоб було видно, що вони є.
    from services.bot import files as _files
    if (rows := _files.all_of(deal)):
        money_part.append(f"📎 <b>Файлов в заявке:</b> {len(rows)}")

    # Пополнение Payoneer: куди платимо — інвойси клієнта, з позначкою,
    # які вже оплачено (оплати ставляться по черзі, як їх пишуть).
    if (invs := (deal.requisites or {}).get("_invoices")):
        paid_list = list((deal.requisites or {}).get("_payments") or [])
        rows_ = []
        for i, inv in enumerate(invs, start=1):
            line = f"{i}. <code>{_esc(inv.get('email'))}</code>"
            if inv.get("purpose"):
                line += f" · {_esc(inv['purpose'])}"
            if inv.get("number"):
                line += f" · <code>{_esc(inv['number'])}</code>"
            if i <= len(paid_list):
                line += f" · ✅ {money(Decimal(str(paid_list[i - 1])))}"
            rows_.append(line)
        money_part.append("💳 <b>Оплатить по инвойсам клиента:</b>\n"
                          + "\n".join(rows_))

    # Оплатили інвойси раніше, ніж зайшли USDT, — клієнт нам винен.
    if (deal.operation_type is not None
            and getattr(deal.operation_type, "value", "") == "OUT_PAYONEER"
            and (deal.requisites or {}).get("_payments")
            and (st := flow.current(deal)) is not None and st.code in ("wallet", "await_usdt")
            and deal.from_amount):
        cur = deal.from_currency or "USDT"
        money_part.append(f"🔴 <b>Оплачено до поступления USDT</b> · ждём от "
                          f"клиента {money(deal.from_amount)} {cur}")

    # Пополнение Payoneer: скільки інвойсів уже оплачено й скільки лишилось.
    # Той самий рядок, який оператор досі рахував калькулятором у чаті:
    # «10000-814-636-1341 = 7209».
    req = deal.requisites or {}
    if (pays := req.get("_payments")):
        from fxcore import opmath
        paid = opmath.total(pays)
        line = (f"💸 <b>Оплачено инвойсов:</b> {len(pays)} на {money(paid)}")
        if deal.to_amount:
            left = deal.to_amount - paid
            line += (f" из {money(deal.to_amount)} · "
                     + (f"<i>осталось {money(left)}</i>" if left > 0
                        else "<b>всё оплачено</b>"))
        money_part.append(line)

    # Оплата UAH: гривні по картках і USDT до розрахунку за курсом.
    if (uah := req.get("_uah")):
        from fxcore import opmath
        total = opmath.total(uah)
        line = f"🧾 <b>Карт к оплате:</b> {len(uah)} на {money(total)} ₴"
        if deal.rate:
            line += (f" · <b>к расчёту</b> {money(opmath.by_rate(total, deal.rate))}"
                     f" USDT (курс {_pct(deal.rate)})")
        money_part.append(line)

    # Пачка PayPal — таблиця платників замість одного рядка суми.
    if (payers := (deal.requisites or {}).get("_payers")):
        from fxcore import paypal
        money_part[:0] = paypal.card_lines(
            payers, deal.tariff,
            known=bool((deal.requisites or {}).get(paypal.TARIFF_SET)))

    return {"head": head, "alerts": alerts, "info": lines,
            "money": money_part, "comments": _comment_lines(comments)}


def _compose(*sections: list[str]) -> str:
    """Секції картки через порожній рядок; порожні секції пропускаються.

    Порожній рядок — найпростіший роздільник, який Telegram показує
    однаково на телефоні й на комп'ютері. Риски й рамки з символів на
    вузькому екрані переносяться і самі стають шумом.
    """
    return "\n\n".join("\n".join(s) for s in sections if s)


def _quote(lines: list[str]) -> list[str]:
    """Секція в цитаті: смуга зліва й інший фон відділяють її від решти.

    Нею виділено головне — що зараз робити й що доручено. Решта картки —
    довідка, а ці два блоки — дія, і око має знаходити їх одразу.
    """
    return [f"<blockquote>{chr(10).join(lines)}</blockquote>"] if lines else []


def step_line(step) -> str:
    """Рядок кроку на картці.

    Крок-запис не має кнопки, тому мусить сказати словами, що зробити:
    інакше картка пише «ждём оператора» тому самому оператору, який на
    неї дивиться, і він чекає кнопки, якої не буде.
    """
    if step.auto or (step.hint and step.button):
        # Кнопки немає, запису в картку теж: крок рушить від того, що
        # люди пишуть у чаті клієнта. Підказка каже, що саме.
        return f"🔸 <b>{step.title}</b>\n<i>{step.hint}</i>"
    if step.writes and step.code in flow.TERMS_STEPS:
        return (f"🔸 <b>{step.title}</b>\n"
                f"<i>✍️ Напишите {step.writes} ответом на эту карточку или "
                f"прямо клиенту в чат: бот прочитает оттуда сам. В личке с "
                f"ботом просто отправьте сообщение, пока карточка открыта. "
                f"Если расчёт не нужен, нажмите «⏭ Следующий шаг».</i>")
    if step.writes:
        return (f"🔸 <b>{step.title}</b>\n"
                f"<i>✍️ Напишите сюда {step.writes} ответом на эту карточку. "
                f"В личке с ботом просто отправьте сообщение, пока карточка "
                f"открыта. Отдельной кнопки нет: как только вы напишете, "
                f"шаг закроется.</i>")
    return f"🔸 <b>{step.title}</b> · <i>ждём {step.waiting}</i>"


# Результат оператора в простому режимі: {"kind": "done"|"fail", "by", "reason"}.
OP_RESULT = "_op_result"


def op_result_line(deal) -> str | None:
    """«✅ Оператор Иван выполнил…» — для картки й підсумку."""
    r = (deal.requisites or {}).get(OP_RESULT)
    if not r:
        return None
    who = _esc(r.get("by") or "оператор")
    if r.get("kind") == "done":
        return (f"✅ <b>Оператор {who} выполнил.</b> "
                f"<i>Проверьте и закройте заявку.</i>")
    if r.get("kind") == "back":
        return (f"↩️ <b>Оператор {who} вернул задачу саппорту.</b> "
                f"<i>Решите, что дальше: передать снова или закрыть.</i>")
    why = f": {_esc(r['reason'])}" if r.get("reason") else ""
    return (f"❌ <b>Оператор {who} не выполнил задачу{why}.</b> "
            f"<i>Решите, что дальше: закрыть или передать снова.</i>")


def simple() -> bool:
    """Простий режим інтерфейсу (BOT_MODE=simple у .env)."""
    import os
    from fxcore.config import settings
    mode = getattr(settings, "bot_mode", None) or os.environ.get("BOT_MODE", "")
    return mode.strip().lower() == "simple"


def _render_simple(deal, chat_title: str, comments=(), *,
                   operator: bool) -> str:
    """Картка простого режиму: хто, що, скільки, задача, коментарі.

    Без кроків операції, гаманців, реквізитів і грошових блоків.
    """
    sec = _sections(deal, chat_title or "—", comments)
    task: list[str] = []
    if deal.operator_task_text:
        title = "Задача от саппорта" if operator else "Задача оператору"
        task.append(f"📝 <b>{title}:</b>\n"
                    f"<i>{_esc(deal.operator_task_text[:900])}</i>")
    result = [line] if (line := op_result_line(deal)) else []
    if (deal.requisites or {}).get("_wait_in") and \
            deal.status not in DealStatus.terminal():
        result.append("💰 <b>Ждём заход денег от клиента</b>")
    return _compose(sec["head"], result, _quote(task), sec["alerts"],
                    sec["info"], sec["comments"])


def simple_buttons(deal, *, group: bool,
                   operator: bool = False) -> list[list[InlineKeyboardButton]]:
    """Кнопки простого режиму. group — картка в групі операторів,
    operator — особистий чат оператора (замість «Передать оператору» —
    «Вернуть саппорту»)."""
    d = deal.id
    if operator and not group:
        # Оператору — лише три дії (28.10): зробив, не зміг, написати.
        return [
            [InlineKeyboardButton(text="✅ Выполнена", callback_data=f"d:a:done:{d}"),
             InlineKeyboardButton(text="❌ Провалена", callback_data=f"d:a:fail:{d}")],
            [InlineKeyboardButton(text="💬 Комментарий",
                                  callback_data=f"d:a:comment:{d}"),
             InlineKeyboardButton(text="↩️ Вернуть саппорту",
                                  callback_data=f"d:a:tosup:{d}")],
        ]
    if group:
        done = InlineKeyboardButton(
            text="✅ Выполнена", callback_data=f"st:{d}:{DealStatus.DONE.value}")
        fail = InlineKeyboardButton(
            text="❌ Провалена",
            callback_data=f"ask:{d}:{DealStatus.CLIENT_REFUSED.value}")
        comment = InlineKeyboardButton(text="💬 Комментарий",
                                       callback_data=f"cmt:{d}")
        # Група операторів — три дії й повернення сапорту (28.10).
        return [[done, fail],
                [comment, InlineKeyboardButton(text="↩️ Вернуть саппорту",
                                               callback_data=f"opb:{d}")]]
    return [
        [InlineKeyboardButton(text="✅ Выполнена", callback_data=f"d:a:done:{d}"),
         InlineKeyboardButton(text="❌ Провалена", callback_data=f"d:a:fail:{d}")],
        [(InlineKeyboardButton(text="↩️ Вернуть саппорту",
                               callback_data=f"d:a:tosup:{d}") if operator
          else InlineKeyboardButton(text="📝 Передать оператору",
                                    callback_data=f"d:a:task:{d}")),
         InlineKeyboardButton(text="🏷 Тип заявки",
                              callback_data=f"m:{d}:optype")],
        [InlineKeyboardButton(text="✏️ Редактировать",
                              callback_data=f"d:a:data:{d}"),
         InlineKeyboardButton(text="💬 Комментарий",
                              callback_data=f"d:a:comment:{d}")],
        # Статус — прямо з картки, а не з нижньої панелі: вона ховається,
        # коли відкрита картка (28.10, просила команда).
        [InlineKeyboardButton(text="⏹ Статус заявки",
                              callback_data=f"d:a:status:{d}"),
         # «Ждём заход» — позначка в списку, що чекаємо гроші (03.11).
         (InlineKeyboardButton(text="✅ Деньги зашли",
                               callback_data=f"d:a:waitoff:{d}")
          if (deal.requisites or {}).get("_wait_in") else
          InlineKeyboardButton(text="💰 Ждём заход",
                               callback_data=f"d:a:waiton:{d}"))],
    ]


def render_support(deal, chat_title: str, comments=()) -> str:
    """Картка сапорта: дані плюс те, що він сам написав оператору.

    Порядок секцій: про що заявка → що зараз → що доручено оператору →
    тривоги → параметри → гроші й реквізити → коментарі.
    """
    if simple():
        return _render_simple(deal, chat_title, comments, operator=False)
    sec = _sections(deal, chat_title, comments)

    # Крок операції — і на картці сапорта теж.
    #
    # Доти його бачив лише оператор, а сапорт мав кнопку свого кроку й
    # жодного рядка про те, чого взагалі чекають. У «Продажу БН» сапорт
    # чекає на двох кроках із семи, а решту часу дивиться, як стоїть
    # операція, — без цього рядка він має питати оператора словами.
    now: list[str] = []
    if (step := flow.current(deal)) is not None:
        now.append(step_line(step))
    elif flow.done(deal):
        now.append("🔸 <i>Все шаги операции пройдены</i>")

    # Що сапорт написав оператору. Показуємо тут теж, щоб не ходити на
    # чужу дошку заради перевірки власного тексту — і щоб оновлена картка
    # сама була підтвердженням, що завдання дійшло.
    task: list[str] = []
    if deal.operator_task_text:
        from services.bot import files
        clip = " 📎" if files.all_of(deal, files.TASK) else ""
        task.append(f"📝 <b>Задача оператору{clip}:</b>\n"
                    f"<i>{_esc(deal.operator_task_text[:200])}</i>")

    return _compose(sec["head"], _quote(now), _quote(task), sec["alerts"],
                    sec["info"], sec["money"], sec["comments"])


# Значок стану обрамляє причину з обох боків. Причина зупинки виглядала
# як звичайний коментар — той самий курсив, той самий відступ, — і
# «проблема» губилась серед обговорення саме тоді, коли її треба бачити
# першою. Рамка з двох значків відрізняє її, не додаючи жодного рядка.
REASON_FRAME = {
    DealStatus.PROBLEM: "‼️",
    DealStatus.CONSULTATION: "🗣",
    DealStatus.ON_HOLD: "⏸",
}

# Кому адресовано питання. Без цього рядка причина читалась як підпис до
# заявки, а не як звернення: керівник відкривав картку й не розумів, що
# питання чекає саме на нього.
REASON_TITLE = {
    DealStatus.PROBLEM: "Вопрос казначею",
    DealStatus.CONSULTATION: "Консультация с клиентом",
    DealStatus.ON_HOLD: "Заявка на паузе",
}


def _reason_line(deal) -> str:
    text = deal.hold_reason[:200]
    mark = REASON_FRAME.get(deal.status)
    if not mark:
        return f"<i>{text}</i>"

    req = deal.requisites or {}
    who = req.get("_hold_by") or req.get("_support_name")
    nick = req.get("_hold_nick")
    head = REASON_TITLE.get(deal.status, "Вопрос")
    if who:
        # «Пауза» это не вопрос, поэтому и связка другая: «от кого»
        # у паузы читалось так, будто её кто-то прислал.
        link = "поставил" if deal.status is DealStatus.ON_HOLD else "от"
        head += f", {link} {who}" if link == "поставил" else f" от {who}"
        if nick:
            head += f" @{nick}"

    # Питання в два рядки: перший каже, що це питання й від кого, другий
    # містить сам текст. В один рядок ім'я зливалось із питанням, і
    # прочитати, де кінчається підпис, було неможливо.
    return f"{mark} <b>{head}:</b>\n{mark} <i>{text}</i>"


def _pct(v: Decimal) -> str:
    """1.500 → «1,5»; 2.000 → «2». Зайві нулі в відсотку тільки заважають.

    Те саме потрібне курсу: у базі він NUMERIC із вісьмома знаками, і як є
    показувався б «0.70000000» — вісім символів шуму на рівному місці.
    """
    q = v.normalize()
    # format(…, "f") — щоб великі значення не пішли в експоненту:
    # Decimal("41.00").normalize() це 4.1E+1, а курс так не пишуть.
    return format(q, "f").replace(".", ",")


# Скільки коментарів піднімати з бази. Верстка ріже за місцем, а не за
# кількістю, тож тут просто стеля, за якою читати вже нема сенсу.
# Ім'я бота — щоб зібрати посилання t.me/<бот>?start=…
#
# Кнопка з callback_data нікуди не переносить: Telegram виконує дію й
# лишає людину там, де вона стоїть. Перейти в інший чат уміє тільки
# кнопка-посилання, а посилання на бота без його імені не побудувати.
# Ім'я питаємо в Telegram один раз на старті й кладемо сюди.
BOT_USERNAME = ""


def invoice_bot_link(deal_id: int) -> str:
    """Посилання в бот рахунків, або порожньо, якщо його немає.

    Порожнє — нормальний стан, а не помилка: поки другий бот не
    запущений, рахунки живуть усередині CRM, і кнопка працює як раніше.
    Поділ вмикається настройкою, а не правкою коду.
    """
    from fxcore.config import settings
    name = (settings.invoice_bot_username or "").lstrip("@")
    if not settings.invoice_bot_token or not name:
        return ""
    return f"https://t.me/{name}?start=d{deal_id}"


def remember_username(name: str) -> None:
    global BOT_USERNAME
    BOT_USERNAME = (name or "").lstrip("@")


COMMENTS_SHOWN = 30

# Скільки місця під коментарі. Картка — це одне повідомлення Telegram, а
# в ньому 4096 символів разом із розміткою; решта картки з'їдає близько
# тисячі. Півтори тисячі лишають запас і вміщають десяток звичайних
# реплік.
COMMENTS_BUDGET = 1500
COMMENT_CUT = 200


def _comment_lines(comments) -> list[str]:
    """Усі коментарі задачі, найсвіжіші зверху.

    Раніше показувались два, а замість решти стояло «…есть ещё». Це і є
    найгірший з можливих станів: людина бачить, що щось приховано, і
    мусить кудись іти, щоб дізнатись що саме — а йти нікуди, бо кнопки
    під цим написом немає. Дошка має відповідати на питання «що тут
    відбувалось» цілком, інакше поруч із нею доведеться тримати чат.

    Межа лишається, але вона технічна: повідомлення Telegram скінченне.
    Ріжемо найстаріші, бо саме вони найменш потрібні, і тільки коли
    місце справді закінчилось.
    """
    if not comments:
        return []

    out: list[str] = []
    spent = 0
    for c in list(comments):
        # Коментар людини — жирним ім'ям і звичайним текстом зі значком 💬;
        # службовий запис бота — сірим курсивом. Команда просила, щоб
        # написане людьми не губилось серед автоматичних рядків (28.10).
        if (getattr(c, "board", "") or "").endswith(":H"):
            line = (f"💬 <b>{_esc(c.author_name)}:</b> "
                    f"{_esc(c.body[:COMMENT_CUT])}")
        else:
            line = (f"▫️ <i>{_esc(c.author_name)}: "
                    f"{_esc(c.body[:COMMENT_CUT])}</i>")
        if spent + len(line) > COMMENTS_BUDGET and out:
            break
        out.append(line)
        spent += len(line)

    # Блок із заголовком і лічильником. Коментарі йшли відразу за даними
    # заявки тим самим шрифтом і зливались із карткою в суцільну стіну.
    # Тепер це окрема секція (порожній рядок ставить `_compose`), ім'я
    # жирним, текст із відступом.
    return [f"💬 <b>Комментарии ({len(out)})</b>", *out]


def render_operator(deal, chat_title: str | None, comments=()) -> str:
    """Картка на дошці операторів.

    Дані ті самі, що бачить сапорт: інакше на питання «скільки там
    гривень» двоє дивляться в різні екрани й називають різні числа.
    Відрізняється картка тільки тим, що стоїть угорі, і тим, що написано
    внизу: оператору головне не параметри угоди, а доручення сапорта й
    те, що з ним робити далі.
    """
    if simple():
        return _render_simple(deal, chat_title, comments, operator=True)
    sec = _sections(deal, chat_title or "—", comments)

    # Доручення сапорта — одразу під сумами. Це головне, заради чого
    # оператор відкриває картку, і шукати його під курсом, етапом і
    # коментарями означало б читати картку з кінця.
    if deal.operator_task_text:
        task = f"📝 <b>Задача от саппорта:</b>\n{_esc(deal.operator_task_text[:900])}"
        from services.bot import files
        if (n_files := len(files.all_of(deal, files.TASK))):
            task += (f"\n📎 <i>файлов к задаче: {n_files}, они ниже, "
                     f"ответом на эту карточку</i>")
    else:
        task = ("<i>Саппорт ещё не написал, что нужно сделать по "
                "этой заявке. Дождитесь задачу или спросите его.</i>")

    # Де саме стоїмо в операції — відповідь на «що робити зараз».
    now: list[str] = []
    if (step := flow.current(deal)) is not None:
        now.append(step_line(step))
    elif flow.done(deal):
        now.append("🔸 <i>Все шаги операции пройдены</i>")

    tail: list[str] = []
    if deal.sent_to_client_at:
        # Що саме пішло клієнту — на картці, а не тільки в стрічці.
        #
        # Саме повідомлення оператора лишається в групі назавжди: воно і
        # є доказом оплати. Але стрічка росте, а картка одна, і відповідь
        # на питання «чим ми закрили цю заявку» має бути в ній.
        sent = (deal.operator_proof or "").strip()
        what = _proof_kind_ru(deal)
        head = f"📨 <i>Оператор отправил клиенту {what}</i>" if what \
            else "📨 <i>Отправлено клиенту</i>"
        tail.append(f"{head}\n<code>{sent[:200]}</code>" if sent else head)
    elif deal.at_operator and not now:
        # Головна дія оператора на цьому етапі — і вона не кнопка, тому
        # без підказки її не видно взагалі.
        #
        # Крім операцій із кроками: там що робити зараз, уже сказав рядок
        # кроку вище, а «нажмите Оплачено» посеред кроку «нужен кошелёк»
        # тільки збивало.
        tail.append(
            "<i>Когда выдадите деньги, нажмите «💳 Оплачено» и просто "
            "напишите в этот чат код выдачи, хеш перевода или пришлите "
            "фото квитанции. Отвечать на конкретное сообщение не нужно. "
            "Бот сначала покажет, что именно уйдёт в чат клиента, и "
            "спросит подтверждение.</i>"
        )

    return _compose(sec["head"], _quote([task]), _quote(now), sec["alerts"],
                    sec["info"], sec["money"], tail, sec["comments"])


def _proof_kind_ru(deal) -> str:
    """Чим саме відзвітував оператор — словами, а не кодом.

    «Хеш» і «файл» відрізняються для бухгалтерії: за хешем переказ
    перевіряють у мережі, а квитанція це картинка, яку треба відкрити.
    Тому на картці пишемо, що саме шукати, а не просто «отправлено».
    """
    if deal.proof_file_id:
        return {"photo": "фото квитанции",
                "document": "файл"}.get(deal.proof_kind or "", "файл")
    text = (deal.operator_proof or "").strip()
    if not text:
        return ""
    # Хеш транзакції — довгий суцільний рядок без пробілів. Усе інше
    # оператор пише словами, і називати це хешем було б вигадкою.
    if len(text) >= 26 and " " not in text:
        return "хеш перевода"
    return "сообщение"


def type_label(deal) -> str:
    """Тип зі списку замовника, або порожньо."""
    return (OPERATION_LABEL[deal.operation_type]
            if deal.operation_type in OPERATION_CHOICES else "")


def header_line(deal, chat_title: str, amount: str | None) -> str:
    """«151026-69 · CL999 · Прием БН · 10 000 USD → 9 850 USDT»."""
    from fxcore import clients

    parts = [f"<b>{deal.public_no}</b>", _esc(clients.client_code(chat_title))]
    if (kind := type_label(deal)):
        parts.append(kind)
    if amount:
        parts.append(f"<b>{amount}</b>")
    return " · ".join(p for p in parts if p)


def operator_finished(deal) -> bool:
    """Оператор зробив усі свої кроки: попереду лише сапорт або нічого."""
    from fxcore.enums import StaffRole    # локально: інакше кільце імпортів

    # Не дивимось на at_operator: після підтвердження оплати заявка
    # повертається сапорту (hand_back), і саме тоді картку оператора й
    # треба згорнути. Чи була картка в операторів, перевіряє boards.
    # Простий режим: оператор натиснув «Выполнена» чи «Провалена» й віддав
    # заявку сапорту — його частина скінчилась.
    r = (deal.requisites or {}).get(OP_RESULT)
    if r and r.get("kind") in ("done", "fail") and deal.back_to_support_at:
        return True
    steps = flow.steps(deal)
    if not steps:
        return False
    if oprecord.debt(deal) is not None:
        # Борг висить — оператору ще записувати доплату, картку не згортаємо.
        return False
    if flow.done(deal):
        return True
    now = flow.current(deal)
    if now is None:
        return False
    rest = steps[steps.index(now):]
    return not any(s.actor is StaffRole.OPERATOR for s in rest)


def render_operator_collapsed(deal, chat_title: str) -> str:
    """Картка оператора, згорнута в рядок.

    «✅ 140926-05 · CL999 · Продажа БН · Выполнено». Коли заявку
    скасували, значок і слово — за станом, щоб не прочитати скид як
    виконану роботу.
    """
    from fxcore import clients
    from fxcore.enums import STATUS_SHORT

    r = (deal.requisites or {}).get(OP_RESULT)
    if deal.status in DealStatus.terminal() and deal.status is not DealStatus.DONE:
        icon, word = STATUS_ICON[deal.status], STATUS_SHORT[deal.status]
    elif r and deal.status not in DealStatus.terminal():
        # Простий режим: оператор своє зробив, але закриває сапорт —
        # «Выполнено» тут читалось би як закрита заявка.
        icon, word = (("✅", "у саппорта на проверке") if r.get("kind") == "done"
                      else ("❌", "оператор не выполнил задачу, у саппорта"))
    else:
        icon, word = "✅", "Выполнено"
    parts = [f"{icon} <b>{deal.public_no}</b>",
             _esc(clients.client_code(chat_title))]
    if (kind := type_label(deal)):
        parts.append(kind)
    parts.append(word)
    return " · ".join(p for p in parts if p)


def operator_summary(deal, chat_title: str, comments=()) -> str:
    """Усе про задачу одним повідомленням — під згорнутою карткою.

    Картка згортається в рядок, щоб дошка не росла, але те, що в ній
    було, лишається: доручення, реквізити, гроші, файли й коментарі.
    """
    sec = _sections(deal, chat_title, comments)
    # Доручення в підсумку не показуємо: задачу виконано, і рядок
    # «Задача: …» у згорнутій картці лише займав місце.
    task: list[str] = []
    from services.bot import files as _files
    names = [f.get("name") or ("фото" if f.get("kind") == "photo" else "файл")
             for f in _files.all_of(deal)]
    file_lines = ([f"📎 <b>Файлы:</b> " + _esc(", ".join(names))] if names else [])
    head = [render_operator_collapsed(deal, chat_title),
            f"<b>{deal_body(deal)}</b>" if not deal_body(deal).startswith(("❓", "<i>"))
            else deal_body(deal)]
    if (r := (deal.requisites or {}).get(OP_RESULT)):
        who = _esc(r.get("by") or "оператор")
        head.append(f"✅ Оператор {who} выполнил" if r.get("kind") == "done"
                    else f"❌ Оператор {who} не выполнил задачу"
                    + (f": {_esc(r['reason'])}" if r.get("reason") else ""))
    money_part = [m for m in sec["money"] if not m.startswith("📎")]
    return _compose(head, task, money_part, file_lines, sec["comments"])


def render_collapsed(deal, chat_title: str) -> str:
    """Закрита задача — один рядок.

    Видалити повідомлення бот може не завжди (Bot API обмежує це 48 годинами
    без прав адміністратора), а відредагувати — завжди. Тому згортання, а не
    видалення, є основним способом не засмічувати чат.
    """
    amount = short_amount(deal)
    who = (deal.requisites or {}).get("_operator_name") or ""
    tail = f" · {who}" if who else ""
    # Значок за статусом, а не завжди галочка: у згорнутому рядку це єдине,
    # що відрізняє виконану заявку від екстреного скиду.
    line = (f"{STATUS_ICON[deal.status]} <b>{deal.public_no}</b> · {chat_title} "
            f"· {amount}{tail}").rstrip()
    if deal.status is not DealStatus.DONE and deal.close_note:
        line += f"\n<i>{deal.close_note[:70]}</i>"
    if deal.status is DealStatus.DONE and deal.review_left is False:
        line += "\n🗣 <i>запросить отзыв</i>"
    return line


def review_keyboard(deal) -> InlineKeyboardMarkup | None:
    """Питання про відгук — на самій згорнутій картці, без окремого
    повідомлення.

    Замовник просив питати сапорта, чи клієнт лишив відгук. Найпростіше
    було б надіслати запит окремим повідомленням, але тоді кожне закриття
    додавало б у чат зайвий рядок — а закриттів за день десятки.
    Дві кнопки під тим самим згорнутим рядком коштують нуль повідомлень.

    Питаємо тільки про виконані заявки: просити відгук за угоду, яка
    провалилась, — найгірше, що можна зробити з клієнтом.
    """
    if deal.status is not DealStatus.DONE or deal.review_left is not None:
        return None
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="👍 Отзыв есть", callback_data=f"rev:{deal.id}:1"),
        InlineKeyboardButton(text="🗣 Нужно запросить", callback_data=f"rev:{deal.id}:0"),
    ]])


# ── Кнопки ───────────────────────────────────────────────────────────────────
#
# Одна дія на етап. Список складено за реальним циклом із переписки:
# запит → реквізити → платіж → зарахування → видача → забрали.
# Кожна кнопка відповідає на питання «що зараз має статись далі».
#
# callback_data всюди однакова: st:<id>:<новий етап>. Один обробник замість
# десятка — менше коду й менше шансів лишити кнопку без реакції, як уже
# траплялося з callback_query.

def _jump(deal, client_chat_tg_id: int | None) -> InlineKeyboardButton | None:
    if client_chat_tg_id is None:
        return None
    url = chat_link(client_chat_tg_id, deal.source_msg_tg_id)
    return InlineKeyboardButton(text="↗ В чат", url=url) if url else None


def _step_button(deal, role) -> list[InlineKeyboardButton]:
    """Кнопка поточного кроку для цієї ролі, або порожньо.

    Порожньо означає «зараз не твій хід» — і це видно з рядка кроку в
    самій картці, тому зайвої кнопки «чекаємо» тут не треба.
    """
    from fxcore.enums import StaffRole    # локально: інакше кільце імпортів

    step = flow.current(deal)
    if step is None or not step.button or step.actor is None:
        return []
    # Сапорт на кроці грошей не відмічає гроші (це робить оператор), а
    # може заздалегідь дати реквізити клієнта для виплати — якщо вони в
    # цій операції потрібні й ще не дані.
    if step.asks == "money" and role is StaffRole.SUPPORT:
        later = [s.code for s in flow.steps(deal)]
        if "client_req" in later and not oprecord.rows(deal, oprecord.CLIENT_REQ):
            return [InlineKeyboardButton(text="💳 Вписать реквизиты клиента",
                                         callback_data=f"ecreq:{deal.id}")]
        return []
    if not flow.may_press(step, role) and not _needs_wallet(deal, step):
        return []
    if _needs_wallet(deal, step) and role in (StaffRole.SUPPORT,
                                              StaffRole.OPERATOR,
                                              StaffRole.ADMIN):
        # PayPal: виплачувати нема куди, доки немає гаманця клієнта.
        return [InlineKeyboardButton(text="💳 Вписать кошелёк клиента",
                                     callback_data=f"ecreq:{deal.id}")]
    if not flow.may_press(step, role):
        return []
    if _in_debt(deal, step):
        return [InlineKeyboardButton(text="💸 Выплачено в долг",
                                     callback_data=f"debt:{deal.id}")]
    return [InlineKeyboardButton(text=step.button,
                                 callback_data=f"step:{deal.id}")]


def _needs_wallet(deal, step) -> bool:
    """PayPal на кроці виплати без гаманця клієнта: спершу гаманець.

    В інших операціях для цього є окремий крок «реквизиты клиента», а в
    PayPal його не було — і «💸 Отправлено» стояло, хоча куди
    відправляти, ніде не написано.
    """
    return (getattr(deal.operation_type, "value", deal.operation_type) == "IN_PAYPAL"
            and step.code == "payout"
            and not oprecord.rows(deal, oprecord.CLIENT_REQ))


def _in_debt(deal, step) -> bool:
    """Крок виплати, а гроші зайшли не всі: виплата буде в борг."""
    if step.code not in flow.PAYOUT_STEPS:
        return False
    if not any(s.asks == "money" for s in flow.steps(deal)):
        return False
    want = oprecord.expected(deal)
    return want is not None and oprecord.credited(deal) < want


def early_money_buttons(deal, role) -> list[list[InlineKeyboardButton]]:
    """«✅ USDT зашли» раніше черги: клієнт заплатив до інвойсу."""
    from fxcore.enums import StaffRole    # локально: інакше кільце імпортів

    step = flow.money_ahead(deal)
    if (step is None or role not in (StaffRole.OPERATOR, StaffRole.ADMIN)
            or deal.status in DealStatus.terminal()):
        return []
    want = oprecord.expected(deal)
    if want is not None and oprecord.credited(deal) >= want:
        return []
    return [[InlineKeyboardButton(text=step.button,
                                  callback_data=f"emoney:{deal.id}")]]


def skip_buttons(deal, role) -> list[list[InlineKeyboardButton]]:
    """«⏭ Следующий шаг» на кроках тарифу й розрахунку — вони необов'язкові."""
    step = flow.current(deal)
    if (step is None or step.code not in flow.TERMS_STEPS
            or deal.status in DealStatus.terminal()
            or not flow.may_press(step, role)):
        return []
    return [[InlineKeyboardButton(text="⏭ Следующий шаг",
                                  callback_data=f"skip:{deal.id}")]]


def debt_buttons(deal, role) -> list[list[InlineKeyboardButton]]:
    """Борг: «💸 Выплачено в долг» на кроці грошей (лише оператору),
    «➕ Пришёл остаток», коли борг висить.

    Одна кнопка на одну дію: оператор виплатив, не дочекавшись усієї
    суми, — тисне раз, і заявка йде одразу за виплату. Без реквізитів
    клієнта бот не пропустить і скаже, що їх бракує.
    """
    from fxcore.enums import StaffRole    # локально: інакше кільце імпортів

    if deal.status in DealStatus.terminal() or role not in (
            StaffRole.SUPPORT, StaffRole.OPERATOR, StaffRole.ADMIN):
        return []
    rows = []
    if oprecord.debt(deal) is not None:
        rows.append([InlineKeyboardButton(text="➕ Пришёл остаток",
                                          callback_data=f"rest:{deal.id}")])
    step = flow.current(deal)
    if (role in (StaffRole.OPERATOR, StaffRole.ADMIN) and step is not None
            and step.asks == "money"):
        codes = [s.code for s in flow.steps(deal)]
        want = oprecord.expected(deal)
        if (flow.PAYOUT_STEPS & set(codes[codes.index(step.code):])
                and want is not None and oprecord.credited(deal) < want):
            rows.append([InlineKeyboardButton(
                text="💸 Выплачено в долг", callback_data=f"debt:{deal.id}")])
    return rows


def paid_buttons(deal) -> list[list[InlineKeyboardButton]]:
    """PayPal: «✅ <ім'я> оплатил» — на кожного, хто має посилання й ще не платив.

    Бот ловить «оплатил» у чаті клієнта сам, але не завжди: клієнт
    пише «готово», шле скрін, відповідає не на те повідомлення. Тоді
    відмічає людина — сапорт чи оператор, хто перший побачив.
    """
    from fxcore import paypal    # локально: інакше кільце імпортів

    step = flow.current(deal)
    if step is None or step.code not in ("links", "await") \
            or deal.status in DealStatus.terminal():
        return []
    rows = []
    for i, p in enumerate((deal.requisites or {}).get("_payers") or []):
        if not p.get("link") or p.get("got") or p.get("state") == "failed":
            continue
        amount = paypal.fmt(paypal.money(p['amount']))
        if p.get("paid_msg"):
            # Клієнт оплатив — лишилось відмітити, що гроші зайшли. Доти
            # для цього треба було йти в чат клієнта й відповідати саме на
            # блок платника.
            rows.append([InlineKeyboardButton(
                text=f"💰 {p.get('name', '?')[:28]} · {amount} $ зашло",
                callback_data=f"ppg:{deal.id}:{i}")])
            continue
        rows.append([InlineKeyboardButton(
            text=f"✅ {p.get('name', '?')[:28]} · {amount} $ оплатил",
            callback_data=f"ppd:{deal.id}:{i}")])
    return rows


def support_keyboard(deal, client_chat_tg_id: int | None) -> InlineKeyboardMarkup | None:
    """Кнопки дошки сапортів.

    Одна кнопка на рядок. Telegram ділить ширину рядка між кнопками порівну
    й обрізає підписи, які не вміщаються, — «📄 Реквизиты отправлены» поруч
    із двома іншими перетворювалось на «📄 Реквизи…». Один рядок = повна
    ширина = підпис видно цілком.
    """
    from fxcore.enums import StaffRole    # локально: інакше кільце імпортів

    d = deal.id
    rows: list[list[InlineKeyboardButton]] = []

    # Крок операції першим: коли хід саппорта, це і є те, чого від нього
    # зараз чекають, і шукати цю кнопку серед інших він не має.
    if (button := _step_button(deal, StaffRole.SUPPORT)):
        rows.append(button)
    rows.extend(paid_buttons(deal))
    rows.extend(debt_buttons(deal, StaffRole.SUPPORT))
    rows.extend(skip_buttons(deal, StaffRole.SUPPORT))

    if deal.status not in DealStatus.terminal():
        nxt = next_stage("SUPPORT", deal.status)
        if nxt:
            label, target = nxt
            rows.append([InlineKeyboardButton(
                text=label, callback_data=f"st:{d}:{target.value}")])

    jump = _jump(deal, client_chat_tg_id)
    tail: list[InlineKeyboardButton] = []
    if jump:
        tail.append(jump)
    if deal.status not in DealStatus.terminal():
        tail.append(InlineKeyboardButton(text="⋯ Ещё", callback_data=f"menu:{d}"))
    if tail:
        rows.append(tail)

    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


# ── Меню: вкладені екрани по три-чотири кнопки ───────────────────────────
#
# Замовник попросив максимум дві-три кнопки скрізь. До цього меню «Ещё»
# мало десять штук в один стовпчик — це вже не меню, а перелік, у якому
# шукають очима замість того, щоб обирати.
#
# Тому дії згруповані за питанням, на яке відповідають:
#   що написати   → коментар, задача оператору
#   що виправити  → суми, місто, тип
#   що зі станом  → зупинити, завершити
#
# Ціна — зайвий дотик до рідкісних дій. Вона свідома: часте лишилось на
# картці одним натисканням, а рідкісне краще шукати повільніше, ніж
# промахуватись у стовпчику з десяти пунктів.

def _back(deal, to: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text="← Назад", callback_data=f"m:{deal.id}:{to}")


def support_menu(deal) -> InlineKeyboardMarkup:
    """Корінь меню: чотири напрямки замість десяти дій."""
    d = deal.id
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💬 Комментарий", callback_data=f"cmt:{d}"),
         InlineKeyboardButton(text="📝 Задача", callback_data=f"task:{d}")],
        [InlineKeyboardButton(text="✏️ Данные", callback_data=f"m:{d}:edit"),
         InlineKeyboardButton(text="⏹ Статус", callback_data=f"m:{d}:state")],
        [InlineKeyboardButton(text="← Назад", callback_data=f"back:{d}")],
    ])


def edit_menu(deal) -> InlineKeyboardMarkup:
    d = deal.id
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Суммы 💰", callback_data=f"m:{d}:sums")],
        [InlineKeyboardButton(text="Тарифы 💱", callback_data=f"m:{d}:place")],
        [InlineKeyboardButton(text="Тип операции и приоритет 🏷",
                              callback_data=f"m:{d}:kind")],
        # Видалення переїхало на саму картку: замовник сказав, що воно
        # потрібне з головного екрана. Тут його більше немає — двох
        # входів в одну незворотну дію бути не повинно.
        [_back(deal, "root")],
    ])


def sums_menu(deal) -> InlineKeyboardMarkup:
    """Поточне значення — на самій кнопці, щоб не звіряти з карткою.

    Одна кнопка на рядок, сума під сумою й валюта під валютою: так вони
    читаються парами — що віддаємо, що отримуємо, — а не як чотири різні
    поля, серед яких треба згадати, котре з них котре.
    """
    d = deal.id
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=_label(deal, "from_amount"),
                              callback_data=f"fld:{d}:from_amount")],
        [InlineKeyboardButton(text=_label(deal, "to_amount"),
                              callback_data=f"fld:{d}:to_amount")],
        [InlineKeyboardButton(text=_label(deal, "from_currency"),
                              callback_data=f"fld:{d}:from_currency")],
        [InlineKeyboardButton(text=_label(deal, "to_currency"),
                              callback_data=f"fld:{d}:to_currency")],
        [InlineKeyboardButton(text="🔄 Поменять местами", callback_data=f"flip:{d}")],
        [_back(deal, "edit")],
    ])


def place_menu(deal) -> InlineKeyboardMarkup:
    """Курс і тариф. Міста тут навмисно немає — воно розпізнається саме."""
    d = deal.id
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=_label(deal, "rate"), callback_data=f"fld:{d}:rate")],
        [InlineKeyboardButton(text=_label(deal, "tariff"), callback_data=f"fld:{d}:tariff")],
        [_back(deal, "edit")],
    ])


def kind_menu(deal) -> InlineKeyboardMarkup:
    """Тип операції та важливість — на одному екрані.

    Пріоритет був окремою кнопкою, яка вела в ще одне меню: три дотики
    заради вибору з двох варіантів. Тепер обидва варіанти стоять тут же,
    під типом, і поточний позначено крапкою.
    """
    d = deal.id

    def prio(value: int) -> InlineKeyboardButton:
        mark = "· " if deal.priority == value else ""
        icon = PRIORITY_ICON.get(value, "")
        return InlineKeyboardButton(
            text=f"{mark}{PRIORITY_LABEL[value]} {icon}".strip(),
            callback_data=f"prio:{d}:{value}")

    # Кнопка називає дію, а не поточне значення. Значення стоїть рядком
    # вище — на самій картці, яка нікуди не зникає, поки відкрите меню;
    # тому «не задан» на кнопці не пояснювало, що вона робить, а на місці
    # заповненого типу виглядало так, ніби натискання його підтвердить.
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Тип операции 🏷", callback_data=f"m:{d}:optype")],
        [prio(PRIORITY_CRITICAL)],
        [prio(PRIORITY_NORMAL)],
        [_back(deal, "edit")],
    ])


def optype_menu(deal) -> InlineKeyboardMarkup:
    """Тип операції — кнопками, а не числом.

    Раніше бот показував нумерований список і чекав, що людина набере
    цифру. Це працює, але вимагає читати, шукати рядок, тримати число в
    голові й переносити його в клавіатуру — чотири дії там, де достатньо
    однієї. Замовник попросив кнопки, і він має рацію.

    По дві в рядок: шістнадцять пунктів у стовпчик — це екран із гаком,
    а підписи тут короткі й у половину ширини вміщаються.
    """
    d = deal.id
    rows: list[list[InlineKeyboardButton]] = []
    pair: list[InlineKeyboardButton] = []
    for op in OPERATION_CHOICES:
        mark = "· " if deal.operation_type is op else ""
        pair.append(InlineKeyboardButton(text=f"{mark}{OPERATION_LABEL[op]}",
                                         callback_data=f"opt:{d}:{op.value}"))
        if len(pair) == 2:
            rows.append(pair)
            pair = []
    if pair:
        rows.append(pair)
    rows.append([_back(deal, "root" if simple() else "kind")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def state_menu(deal) -> InlineKeyboardMarkup:
    """Усі зміни стану на одному екрані.

    Спершу було два кроки: «Остановить» і «Завершить» окремо. Формально
    це трималось у межах трьох кнопок на екран, фактично закопало
    екстрений скид на третій рівень — а він потрібен швидко, бо його
    тиснуть тоді, коли щось пішло не так із грошима.
    #
    Шість кнопок тут — свідомий виняток із правила «дві-три». Це не меню,
    де обирають напрямок, а перелік станів: людина шукає очима потрібне
    слово, а не читає варіанти по черзі. Такий перелік краще бачити
    цілком, ніж клацати по гілках.
    """
    d = deal.id
    # Пауза, Проблема й Консультація ставляться одним дотиком, без
    # обов'язкового коментаря (прохання команди 15.11). Хто хоче пояснити,
    # пише кнопкою «Комментарий». Причину питаємо лише при закритті:
    # «Провалена» й «Срочно остановить».
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="В работе ⏳",
                              callback_data=f"st:{d}:{DealStatus.IN_PROGRESS.value}")],
        [InlineKeyboardButton(text="Пауза ⏸",
                              callback_data=f"st:{d}:{DealStatus.ON_HOLD.value}"),
         InlineKeyboardButton(text="Проблема ‼️",
                              callback_data=f"st:{d}:{DealStatus.PROBLEM.value}")],
        [InlineKeyboardButton(text="Консультация с клиентом 🗣",
                              callback_data=f"st:{d}:{DealStatus.CONSULTATION.value}"),
         InlineKeyboardButton(text="Выполнена ✅",
                              callback_data=f"st:{d}:{DealStatus.DONE.value}")],
        [InlineKeyboardButton(text="Провалена ❌",
                              callback_data=f"ask:{d}:{DealStatus.CLIENT_REFUSED.value}")],
        [InlineKeyboardButton(text="Срочно остановить заявку 🛑",
                              callback_data=f"ask:{d}:{DealStatus.EMERGENCY.value}")],
        [_back(deal, "root")],
    ])


def _client_row(deal_id: int) -> list[InlineKeyboardButton]:
    """Картка клієнта: тарифи, історія, заявки (handlers/client_card.py)."""
    return [InlineKeyboardButton(text="👤 Клиент: тарифы и история",
                                 callback_data=f"cl:d:{deal_id}")]


def card_actions(deal, role) -> InlineKeyboardMarkup:
    """Кнопки під карткою в приватному діалозі.

    Дії повернулись сюди з нижньої панелі. Панель зручна тим, що завжди
    під рукою, і незручна тим, що не знає, з якою заявкою працюють: вона
    статична, тому «Взять в работу» стояло там навіть на закритій задачі.
    Тут кнопки належать конкретній заявці й показуються лише ті, які на
    ній зараз можливі.
    """
    from fxcore.enums import StaffRole    # локально: інакше кільце імпортів

    d = deal.id
    rows: list[list[InlineKeyboardButton]] = []

    # Закрита заявка. Замість кроку етапу — повернення в роботу: закрити
    # помилково легко (не та кнопка, не та заявка, клієнт передумав через
    # годину), а досі єдиним виходом було завести нову заявку з новим
    # номером — тобто розірвати історію навпіл.
    drop = [InlineKeyboardButton(text="Удалить заявку 🗑",
                                 callback_data=f"del:{d}")]

    if deal.status in DealStatus.terminal():
        rows.append([InlineKeyboardButton(text="Вернуть в работу ↩️",
                                          callback_data=f"d:a:reopen:{d}")])
        rows.append([InlineKeyboardButton(text="Комментарий к сделке 💬",
                                          callback_data=f"d:a:comment:{d}")])
        if deal.chat_id:
            rows.append(_client_row(d))
        rows.append(drop)
        return InlineKeyboardMarkup(inline_keyboard=rows)

    # Простий режим: лише п'ять дій, решту бот робить сам (див. simple()).
    if simple() and role in (StaffRole.SUPPORT, StaffRole.OPERATOR,
                             StaffRole.ADMIN):
        # «Взять в работу» — першою, поки заявка не в роботі (нова, на
        # паузі, з проблемою чи питанням). Одним дотиком, без меню статусу.
        if (role is not StaffRole.OPERATOR
                and deal.status is not DealStatus.IN_PROGRESS):
            rows.append([InlineKeyboardButton(
                text="✋ Взять в работу",
                callback_data=f"st:{d}:{DealStatus.IN_PROGRESS.value}")])
        if role is StaffRole.OPERATOR:
            rows.extend(simple_buttons(deal, group=False, operator=True))
            return InlineKeyboardMarkup(inline_keyboard=rows)
        rows.extend(simple_buttons(deal, group=False))
        from fxcore import invoices
        if invoices.enabled():
            if (url := invoice_bot_link(d)):
                rows.append([InlineKeyboardButton(text="🧾 Выставить инвойс",
                                                  url=url)])
            else:
                rows.append([InlineKeyboardButton(
                    text="🧾 Выставить инвойс", callback_data=f"d:a:invoice:{d}")])
        rows.append(drop)
        return InlineKeyboardMarkup(inline_keyboard=rows)

    # Крок операції — перед кроком етапу: він конкретніший і стосується
    # саме цієї людини.
    if (button := _step_button(deal, role)):
        rows.append(button)
    if role in (StaffRole.SUPPORT, StaffRole.OPERATOR, StaffRole.ADMIN):
        rows.extend(paid_buttons(deal))
        rows.extend(debt_buttons(deal, role))
        rows.extend(skip_buttons(deal, role))
        rows.extend(early_money_buttons(deal, role))

    board = "OPERATOR" if role is StaffRole.OPERATOR else "SUPPORT"
    if (nxt := next_stage(board, deal.status)) is not None:
        rows.append([InlineKeyboardButton(text=nxt[0],
                                          callback_data=f"d:a:stage:{d}")])

    # Казначей і керівник заявок не ведуть — їх кличуть на конкретне
    # питання. Тому в них лише два кроки: відповісти коментарем і
    # повернути в роботу. Кнопки сапорта тут були б запрошенням зробити
    # чужу роботу, а кнопки оператора — надіслати щось клієнту від
    # чужого імені.
    if role in (StaffRole.TREASURER, StaffRole.BOSS):
        rows.append([InlineKeyboardButton(text="Комментарий к сделке 💬",
                                          callback_data=f"d:a:comment:{d}")])
        rows.append(drop)
        return InlineKeyboardMarkup(inline_keyboard=rows)

    if role is StaffRole.OPERATOR:
        # «Выполнена» просто на картці, без заходу в меню статусів.
        #
        # Це найчастіша дія оператора й остання в його частині роботи:
        # гроші видані, більше робити нічого. Три дотики до неї (меню →
        # статус → кнопка) означали, що заявки висіли виконаними, але не
        # закритими, і сапорт ходив питати, чи все вже зроблено.
        #
        # 26.10 замовник попросив рядок «Выполнена / Провалена» для всіх
        # у боті (див. нижче), тож окрема кнопка оператора тут більше не
        # потрібна: дві однакові кнопки на одній картці лише плутали б.

        # Підпис називає дію повністю. «Отправить клиенту» лишало
        # питання «що саме відправити» — а це єдина кнопка в системі,
        # після якої бот пише в чат клієнта, і думати над нею не має
        # бути потреби взагалі.
        rows.append([InlineKeyboardButton(
            text="Отправить сообщение клиенту ✅",
            callback_data=f"d:a:proof:{d}")])
        # Вихід із «у оператора». Без нього заявка лишалась за ним
        # назавжди: ознака рахується з доручення, а доручення нікуди не
        # зникає. Показуємо тільки коли вона справді в нього.
        if deal.at_operator:
            rows.append([InlineKeyboardButton(
                text="Передать саппорту ↩️", callback_data=f"d:a:tosup:{d}")])
    else:
        # Пачка PayPal: виправити платників, якщо бот прочитав не так.
        if (deal.requisites or {}).get("_payers"):
            rows.append([InlineKeyboardButton(
                text="Исправить плательщиков ✏️",
                callback_data=f"d:a:ppfix:{d}")])
        rows.append([InlineKeyboardButton(text="Задача оператору 📝",
                                          callback_data=f"d:a:task:{d}")])

    # Підпис кнопки залежить від того, що з заявкою.
    #
    # Коли бот її не розібрав, картка прямо каже «нажмите кнопку и
    # впишите недостающее» — і кнопка має називатись так само, слово в
    # слово. Інакше людина читає вказівку, дивиться на «Редактировать
    # данные» і не впевнена, чи це та сама кнопка.
    edit = ("Дописать, что бот не разобрал ✏️" if unclear_lines(deal)
            else "Редактировать данные ✏️")
    rows.append([InlineKeyboardButton(text=edit,
                                      callback_data=f"d:a:data:{d}")])

    # Рахунок робить чужа бібліотека з доступом до Google замовника.
    # Поки ключів немає, кнопки теж немає: кнопка, яка завжди відповідає
    # «не налаштовано», гірша за її відсутність.
    from fxcore import invoices
    if invoices.enabled():
        # Коли рахунки винесені в окремий бот, кнопка стає посиланням:
        # callback-кнопка належить тому боту, який надіслав повідомлення,
        # і чужий бот на неї не відповість. Посилання переносить людину
        # туди з уже відкритою заявкою.
        if (url := invoice_bot_link(d)):
            rows.append([InlineKeyboardButton(text="Выставить инвойс 🧾",
                                              url=url)])
        else:
            rows.append([InlineKeyboardButton(text="Выставить инвойс 🧾",
                                              callback_data=f"d:a:invoice:{d}")])

    # Закрити заявку одним дотиком, у сапорта, оператора й адміністратора
    # (26.10, просив замовник). Раніше це жило лише в «⏹ Статус заявки».
    # Після закриття картка зникає, а список заявок стає внизу чату.
    rows.append([
        InlineKeyboardButton(text="✅ Выполнена", callback_data=f"d:a:done:{d}"),
        InlineKeyboardButton(text="❌ Провалена", callback_data=f"d:a:fail:{d}"),
    ])

    # Коментар — унизу списку. Він потрібен рідше за дію етапу й за
    # відправку, а стоячи другим, забирав місце найпомітнішого рядка.
    rows.append([InlineKeyboardButton(text="Комментарий к сделке 💬",
                                      callback_data=f"d:a:comment:{d}")])
    if deal.chat_id:
        rows.append(_client_row(d))

    # Видалення на самій картці, а не в глибині «Данных» — так просив
    # замовник. Незворотну дію тримаємо останньою й окремим рядком:
    # промах пальцем у стовпчику коштує тут заявки, а не переходу.
    #
    # Усім ролям, зокрема оператору. Раніше оператора тут не було, і
    # виходило, що випадкову заявку, яку бот зліпив із звичайної репліки,
    # він бачить, але прибрати не може — йде просити сапорта. Кнопка
    # однаково перепитує перед видаленням, тому ціна помилки та сама.
    rows.append(drop)
    return InlineKeyboardMarkup(inline_keyboard=rows)


SCREENS = {
    "root": support_menu,
    "edit": edit_menu,
    "sums": sums_menu,
    "place": place_menu,
    "kind": kind_menu,
    "optype": optype_menu,
    # «prio» тут був окремим екраном вибору пріоритету. Пріоритет
    # переїхав двома кнопками в kind_menu, екран зник — і запис про нього
    # лишився вказувати на функцію, якої більше немає.
    "state": state_menu,
}


def _label(deal, field: str) -> str:
    """Назва поля плюс поточне значення, якщо воно є й коротке."""
    now = _field_preview(deal, field)
    name = EDITABLE_FIELDS[field]
    return f"{name}: {now}" if now and len(now) < 12 else name


def _field_preview(deal, field: str) -> str:
    v = getattr(deal, field, None)
    if v is None:
        return ""
    if field in ("from_amount", "to_amount"):
        return money(v)
    if field == "tariff":
        return f"{_pct(v)}%"
    if field == "rate":
        return _pct(v)
    return str(v)


def operator_keyboard(deal, client_chat_tg_id: int | None = None
                      ) -> InlineKeyboardMarkup | None:
    """Дошка операторів. Одна дія етапу плюс два переходи.

    Посилання в чат клієнта тут потрібне не менше, ніж у сапорта: саме
    оператор бачить гроші й найчастіше має звірити суму з тим, що клієнт
    писав своїми словами. До цього кнопки не було зовсім — недогляд.
    """
    d = deal.id
    rows = []

    if simple():
        if deal.status in DealStatus.terminal():
            return None
        rows = simple_buttons(deal, group=True)
        if client_chat_tg_id and (url := chat_link(client_chat_tg_id,
                                                  deal.source_msg_tg_id)):
            rows.append([InlineKeyboardButton(text="↗ В чат клиента", url=url)])
        return InlineKeyboardMarkup(inline_keyboard=rows)

    # Коли операція описана кроками, кнопка одна — та, що зараз доречна.
    #
    # П'ять кнопок на всі випадки означали, що оператор щоразу вирішує
    # сам, на якому він кроці, а між його діями заявка висить, і
    # домовляються про неї в чаті повз бота.
    from fxcore.enums import StaffRole    # локально: інакше кільце імпортів

    step = flow.current(deal)
    # Кроки пройдено, а борг висить — картка та сама, з «➕ Пришёл
    # остаток». Інакше після підтвердження оплати доплату не було чим
    # записати: картка падала на старі кнопки без кроків.
    if step is None and flow.done(deal):
        rows.extend(debt_buttons(deal, StaffRole.OPERATOR))
        rows.append([InlineKeyboardButton(text="💬 Комментарий",
                                          callback_data=f"cmt:{d}")])
        if BOT_USERNAME:
            rows.append([InlineKeyboardButton(
                text="📂 Открыть заявку у себя в боте",
                url=f"https://t.me/{BOT_USERNAME}?start=d{d}")])
        if (jump := _jump(deal, client_chat_tg_id)):
            rows.append([jump])
        return InlineKeyboardMarkup(inline_keyboard=rows)
    if step is not None:
        if step.button and step.actor is not None \
                and flow.may_press(step, StaffRole.OPERATOR):
            rows.append(_step_button(deal, StaffRole.OPERATOR))
        elif (paid := paid_buttons(deal)):
            rows.extend(paid)
        elif (step.writes or step.auto) and step.actor is StaffRole.OPERATOR:
            # Крок-запис: кнопки немає й бути не повинно. Рядок «⏳ Ждём
            # оператора» тут був би прямою брехнею — чекають якраз того,
            # хто дивиться на картку, і чекають від нього тексту.
            pass
        else:
            # Крок не наш. Кнопки немає навмисно: натиснути чужий крок
            # означало б відзвітувати за того, хто його не зробив.
            rows.append([InlineKeyboardButton(
                text=f"⏳ Ждём {step.waiting}", callback_data="inv:noop")])
        rows.extend(debt_buttons(deal, StaffRole.OPERATOR))
        rows.extend(skip_buttons(deal, StaffRole.OPERATOR))
        rows.extend(early_money_buttons(deal, StaffRole.OPERATOR))
        if flow.passed(deal):
            rows.append([InlineKeyboardButton(text="⋯ Шаги операции",
                                              callback_data=f"steps:{d}")])
        rows.append([InlineKeyboardButton(text="💬 Комментарий",
                                          callback_data=f"cmt:{d}")])
        if BOT_USERNAME:
            rows.append([InlineKeyboardButton(
                text="📂 Открыть заявку у себя в боте",
                url=f"https://t.me/{BOT_USERNAME}?start=d{d}")])
        if (jump := _jump(deal, client_chat_tg_id)):
            rows.append([jump])
        return InlineKeyboardMarkup(inline_keyboard=rows)

    # «Оплачено» першою й завжди, поки клієнту ще нічого не пішло.
    #
    # Це головна дія оператора, і вона ж — єдина, після якої щось
    # виходить за межі системи. Усе інше на картці допоміжне, тому стоїть
    # нижче: кнопка, якою користуються щоразу, не має шукатись поглядом.
    if deal.sent_to_client_at is None and deal.status not in DealStatus.terminal():
        rows.append([InlineKeyboardButton(text="💳 Оплачено",
                                          callback_data=f"paid:{d}")])

    nxt = next_stage("OPERATOR", deal.status)
    if nxt:
        rows.append([InlineKeyboardButton(text=nxt[0],
                                          callback_data=f"st:{d}:{nxt[1].value}")])

    # Три кнопки в один рядок Telegram стискає порівну, і найдовший підпис
    # обрізається: «💬 Комментарий» перетворювався на «💬 К…арий». Ту саму
    # помилку я вже виправляв на картці сапорта — і повторив тут, коли
    # додавав «В чат» третьою.
    #
    # Тому довгий підпис іде на власний рядок, а два коротких діляться
    # наступним: половини ширини їм вистачає із запасом.
    rows.append([InlineKeyboardButton(text="💬 Комментарий",
                                      callback_data=f"cmt:{d}")])

    # Міст у особистий чат.
    #
    # Решта дій оператора — надіслати повідомлення клієнту, виставити
    # рахунок, виправити дані — це діалоги: бот питає, людина відповідає
    # текстом. У групі такий діалог означав би, що реквізити платника й
    # суми клієнта друкуються при всіх, а дві людини, які натиснули
    # одночасно, відповідають в одну стрічку й плутають бота.
    #
    # Тому в групі лишається те, що робиться одним дотиком, а повний
    # набір відкривається там, де він і має бути, — в особистому чаті з
    # ботом, карткою тієї самої заявки.
    # Посиланням, а не callback: натискання має ПЕРЕНЕСТИ людину в її чат
    # із ботом, а не тихо надіслати туди картку й лишити стояти в групі.
    # Саме так це й виглядало: натиснув — нічого не сталось.
    #
    # Якщо імені бота ще немає (перші секунди після запуску), лишаємо
    # стару кнопку: вона хоч і не переносить, але картку все ж надішле.
    if BOT_USERNAME:
        rows.append([InlineKeyboardButton(
            text="📂 Открыть заявку у себя в боте",
            url=f"https://t.me/{BOT_USERNAME}?start=d{d}")])
    else:
        rows.append([InlineKeyboardButton(
            text="📂 Открыть заявку у себя в боте",
            callback_data=f"d:o:{d}")])

    # «Статус» звідси прибраний. Етап заявки веде сапорт, а оператор
    # робить одну річ — видає гроші й звітує про це. Меню станів у
    # спільній групі означало б, що будь-хто може перевести чужу заявку
    # куди завгодно одним дотиком, і слідів цього на картці не лишиться.
    if (jump := _jump(deal, client_chat_tg_id)):
        rows.append([jump])
    return InlineKeyboardMarkup(inline_keyboard=rows)
