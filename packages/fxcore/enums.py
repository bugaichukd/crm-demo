"""Перелічення. Значення мають збігатися з PG-типами з міграції 001."""

from enum import StrEnum


class UserRole(StrEnum):
    ADMIN = "ADMIN"
    HEAD = "HEAD"
    MANAGER = "MANAGER"
    VIEWER = "VIEWER"


class StaffRole(StrEnum):
    """Що людині можна. Роль тепер у людини, а не в чату.

    NONE — доступу немає. Це стан за замовчуванням і головна відмінність
    від старої схеми: приватний діалог може відкрити будь-хто, і сам факт
    того, що людина знайшла бота, прав їй не дає.
    """

    NONE = "NONE"
    SUPPORT = "SUPPORT"
    OPERATOR = "OPERATOR"

    # Старші. Задач вони не ведуть — їх кличуть, коли задача застрягла:
    # казначея на питання клієнта, керівника на проблему. Свій інтерфейс
    # у них буде окремо; поки що роль потрібна рівно для того, щоб було
    # кому надіслати виклик, і щоб цей список не тримався в голові.
    TREASURER = "TREASURER"
    BOSS = "BOSS"

    ADMIN = "ADMIN"


STAFF_ROLE_RU = {
    StaffRole.NONE: "без доступа",
    StaffRole.SUPPORT: "саппорт",
    StaffRole.OPERATOR: "оператор",
    StaffRole.TREASURER: "казначей",
    StaffRole.BOSS: "руководитель",
    StaffRole.ADMIN: "администратор",
}


class ChatRole(StrEnum):
    """Роль чату визначає, що бот у ньому робить. Див. docs/09_TASK_PIPELINE.md."""

    CLIENT = "CLIENT"      # чат із клієнтом: читаємо, пишемо лише підтвердження
    SUPPORT = "SUPPORT"    # дошка сапортів, етап 1
    OPERATOR = "OPERATOR"  # дошка операторів, етап 2


class DealStatus(StrEnum):
    """Етапи задачі.

    Назви взяті з розбору живої переписки за 17 місяців
    (docs/11_CHAT_ANALYSIS.md), а не придумані. Ключова відмінність від
    першої версії: етап відповідає на питання «**чого зараз чекають**»,
    а не «хто тримає задачу». Саме на це дивиться людина, коли розуміє,
    чому справа досі не закрита.

    Проміжні етапи згорнуті в IN_PROGRESS міграцією 021: замовник
    домовлявся бачити чотири стани, а не сім. Старі значення лишились у
    типі БД — PostgreSQL не вміє видаляти значення enum, — але нових
    задач із ними більше не буває.
    """

    NEW = "NEW"                          # помічено, ніхто не взяв

    # Скасовано міграцією 024. Сапорт однаково відкриває кожну нову задачу
    # й однаково звіряє її з чатом, тому другий «новий» стан нічого не
    # економив, а ділив список надвоє. Сумніви розпізнавання лишились у
    # review_reasons і показуються підказкою на картці.
    #
    # Значення лишилось у типі БД — PostgreSQL не вміє видаляти значення
    # enum, — і в open_statuses, щоб рядок, який не доїхав до міграції,
    # не зник із дошки мовчки.
    REQUIRES_REVIEW = "REQUIRES_REVIEW"

    # У роботі. Один статус замість п'яти етапів: замовник домовлявся
    # бачити чотири стани, і сім кнопок «наступний крок» коштували
    # дорожче, ніж давала точність нагадувань за етапами.
    IN_PROGRESS = "IN_PROGRESS"

    # Гроші видані, підтвердження пішло клієнту, заявка ще не закрита.
    #
    # Відкритий етап, а не закритий, і це головне в ньому. Підтвердження
    # надсилає оператор, а відповідає за заявку перед клієнтом сапорт —
    # тому закриває її він, звіривши з чатом. Автоматичне закриття
    # забрало б цю звірку, і помилка оператора доїхала б до клієнта без
    # жодної пари очей між ними.
    PAID = "PAID"

    # ── згорнуті етапи: лишились у типі БД, у нових задачах не бувають ──
    NEED_INVOICE = "NEED_INVOICE"        # клієнт чекає реквізити від сапорта
    AWAIT_PAYMENT = "AWAIT_PAYMENT"      # реквізити надано, чекаємо гроші
    AWAIT_CREDIT = "AWAIT_CREDIT"        # клієнт заплатив, чекаємо зарахування
    PREPARING = "PREPARING"              # зайшло, оператор готує видачу
    ISSUED = "ISSUED"                    # код видачі надано, чекаємо клієнта
    ON_HOLD = "ON_HOLD"                  # затримка з причиною
    DONE = "DONE"                        # забрали, підтвердили обидва
    CLIENT_REFUSED = "CLIENT_REFUSED"    # клієнту не підійшло — не наша провина
    EMERGENCY = "EMERGENCY"              # екстрений скид за нашою підозрою
    CANCELLED = "CANCELLED"
    SPAM = "SPAM"

    # ── позначки поверх конвеєра ──
    # Не рухають задачу далі й не закривають її: вона чекає на іншу
    # людину. Тому статус, а не окреме поле — на дошці має бути одне
    # місце, куди дивитись.
    PROBLEM = "PROBLEM"                  # щось пішло не так, кличемо старших
    CONSULTATION = "CONSULTATION"        # питання клієнта, потрібен казначей

    # ── застаріле, лишається лише в типі БД ──
    TALKING = "TALKING"
    HANDED = "HANDED"
    EXTRA = "EXTRA"
    OP_DONE = "OP_DONE"

    @classmethod
    def open_statuses(cls) -> tuple["DealStatus", ...]:
        """Усе, що ще не закрито. Дублює умову індексу uq_open_deal_per_thread —
        при зміні цього списку треба міняти й індекс міграцією."""
        return (
            cls.NEW, cls.REQUIRES_REVIEW, cls.IN_PROGRESS, cls.PAID,
            cls.ON_HOLD, cls.PROBLEM, cls.CONSULTATION,
        )

    @classmethod
    def terminal(cls) -> tuple["DealStatus", ...]:
        """Закриті етапи. Дублює констрейнт ck_closed_consistency —
        при зміні цього списку треба міняти й констрейнт міграцією."""
        return (cls.DONE, cls.CLIENT_REFUSED, cls.EMERGENCY,
                cls.CANCELLED, cls.SPAM)

    @classmethod
    def at_operator(cls) -> tuple["DealStatus", ...]:
        """Порожньо: після згортання етапів статус більше не каже, у кого
        задача. Тепер це видно з того, чи оператор її взяв — див.
        Deal.at_operator. Метод лишився, щоб старі виклики не мовчали,
        а одразу давали порожній результат."""
        return ()


# Підписи для інтерфейсу. Мова інтерфейсу — російська (вимога замовника).
STATUS_LABEL: dict[DealStatus, str] = {
    DealStatus.NEW: "Новая",
    DealStatus.REQUIRES_REVIEW: "Новая",
    DealStatus.IN_PROGRESS: "В работе",
    DealStatus.PAID: "Оплачено, ждёт закрытия",
    DealStatus.NEED_INVOICE: "Нужны реквизиты",
    DealStatus.AWAIT_PAYMENT: "Ждём платёж",
    DealStatus.AWAIT_CREDIT: "Ждём зачисление",
    DealStatus.PREPARING: "Готовим выдачу",
    DealStatus.ISSUED: "Выдача передана",
    DealStatus.ON_HOLD: "Сделка на паузе",
    DealStatus.DONE: "Заявка выполнена",
    DealStatus.CLIENT_REFUSED: "Провалена",
    DealStatus.PROBLEM: "Проблема",
    DealStatus.CONSULTATION: "Консультация",
    DealStatus.EMERGENCY: "Экстренный сброс",
    DealStatus.CANCELLED: "Отменена",
    DealStatus.SPAM: "Не задача",
    DealStatus.TALKING: "В общении",
    DealStatus.HANDED: "Передана оператору",

    DealStatus.EXTRA: "Доп. действия",
    DealStatus.OP_DONE: "Оператор выполнил",
}

# Словник замовника: чотири стани плюс дві зупинки. Саме він на видноті.
#
# Наші сім етапів нікуди не поділись — вони потрібні нагадуванням і
# кнопкам, — але на картці стоять уточненням дрібним, а не замість.
# Інакше сапорт бачить «Ждём зачисление» там, де замовник домовлявся
# бачити «В работе», і кожна розмова про статус починається з перекладу.
STATUS_SHORT: dict[DealStatus, str] = {
    DealStatus.NEW: "Новая",
    DealStatus.REQUIRES_REVIEW: "Новая",
    DealStatus.IN_PROGRESS: "В работе",
    DealStatus.PAID: "Оплачено",
    DealStatus.NEED_INVOICE: "В работе",
    DealStatus.AWAIT_PAYMENT: "В работе",
    DealStatus.AWAIT_CREDIT: "В работе",
    DealStatus.PREPARING: "В работе",
    DealStatus.ISSUED: "В работе",
    DealStatus.ON_HOLD: "На паузе",
    DealStatus.PROBLEM: "Проблема",
    DealStatus.CONSULTATION: "Консультация",
    DealStatus.DONE: "Выполнена",
    DealStatus.CLIENT_REFUSED: "Провалена",
    DealStatus.EMERGENCY: "Экстренный сброс",
    DealStatus.CANCELLED: "Отменена",
    DealStatus.SPAM: "Не задача",
    DealStatus.TALKING: "В работе",
    DealStatus.HANDED: "В работе",

    DealStatus.EXTRA: "В работе",
    DealStatus.OP_DONE: "В работе",
}


def status_line(status: DealStatus) -> str:
    """Стан і значок. Один рядок, без уточнень.

    Значок праворуч від слова, а не ліворуч: у стовпчику рядків ліві
    значки вишиковуються в колонку картинок, і рядок починають читати
    з неї, а не зі слова. Праворуч кожен значок належить своєму слову.

    До згортання етапів тут був ще й крок усередині — «В работе · ждём
    платёж». Тепер уточнювати нічим і не треба: чотири стани замовника
    самодостатні, а зайве слово в рядку списку коштує ширини екрана.
    """
    return f"{STATUS_SHORT.get(status, '')} {STATUS_ICON[status]}".strip()


STATUS_ICON: dict[DealStatus, str] = {
    # Значки за схемою замовника. Кружечки прибрані: він просив галочки,
    # і причина зрозуміла — кружечки різних кольорів між собою не
    # розрізняються з першого погляду, а на дошці рішення приймають саме
    # з першого погляду.
    #
    # Згорнуті етапи лишились у таблиці з тим самим ⏳ — задачі з ними
    # більше не створюються, але старі рядки в базі є, і без значка
    # рендер картки впав би на них.
    # Новий етап навмисно НЕ 💰: той самий знак стоїть на кнопці «Суммы»,
    # і два різних значення одного значка в сусідніх місцях читаються як
    # помилка інтерфейсу.
    DealStatus.NEW: "🆕",
    DealStatus.REQUIRES_REVIEW: "🆕",
    DealStatus.IN_PROGRESS: "⏳",
    DealStatus.PAID: "💸",
    DealStatus.NEED_INVOICE: "⏳",
    DealStatus.AWAIT_PAYMENT: "⏳",
    DealStatus.AWAIT_CREDIT: "⏳",
    DealStatus.PREPARING: "⏳",
    DealStatus.ISSUED: "⏳",
    DealStatus.ON_HOLD: "⏸",
    DealStatus.DONE: "✅",
    DealStatus.CLIENT_REFUSED: "❌",
    DealStatus.PROBLEM: "‼️",
    DealStatus.CONSULTATION: "🗣",
    DealStatus.EMERGENCY: "🛑",
    DealStatus.CANCELLED: "✖️",
    DealStatus.SPAM: "🚫",
    DealStatus.TALKING: "🟡",
    DealStatus.HANDED: "🔷",
    DealStatus.EXTRA: "🟣",
    DealStatus.OP_DONE: "🟢",
}


# Скільки задача може простояти на етапі, поки це нормально. Години.
#
# Пороги — з медіан реальної переписки (docs/11_CHAT_ANALYSIS.md) із запасом,
# щоб спрацьовувало тільки те, що справді випадає з норми. Попередній сторож
# стояв на 15 хвилинах — у цьому бізнесі нормальна пауза доба й більше,
# і він давав би суцільні хибні спрацювання.
#
# Друге значення — кому нагадувати: SUPPORT чи OPERATOR.
# Скільки задача може стояти без жодного руху в чаті, поки це нормально.
#
# Раніше тут була таблиця порогів на кожен етап, зібрана з медіан реальної
# переписки. Етапи згорнулись — і разом із ними зникла підстава розрізняти
# «три доби чекаємо платіж» і «три доби чекаємо видачу».
#
# Лишилось одне правило замовника: у чаті тиша годину, а задача відкрита.
SILENT_HOURS = 1
STAGE_SLA: dict[DealStatus, tuple[int, str]] = {}


class OperationType(StrEnum):
    """Типи операцій. Нижній блок — коди з 1С замовника (docs/12).

    Старі узагальнені значення лишились: угоди з ними вже в базі, а
    видалити значення з enum PostgreSQL не вміє. У списку вибору їх
    немає — там тільки коди 1С, бо саме вони потім ідуть у звіт.
    """

    # успадковані, у нових задачах не проставляються
    EXCHANGE = "EXCHANGE"    # обмін
    CASHOUT = "CASHOUT"      # обнал
    TRANSFER = "TRANSFER"    # переказ між містами
    DEPOSIT = "DEPOSIT"
    WITHDRAW = "WITHDRAW"
    UNKNOWN = "UNKNOWN"

    # ── Прийом ────────────────────────────────────────────────────────
    IN_BANK = "IN_BANK"
    IN_BANK_CASH = "IN_BANK_CASH"
    IN_PAYONEER = "IN_PAYONEER"
    IN_PAYONEER_CASH = "IN_PAYONEER_CASH"
    IN_PAYPAL = "IN_PAYPAL"
    IN_UAH = "IN_UAH"
    IN_USDT_CASH = "IN_USDT_CASH"
    IN_CASH_CASH = "IN_CASH_CASH"
    IN_GOSHIK = "IN_GOSHIK"
    IN_OTHER = "IN_OTHER"

    # ── Продаж ────────────────────────────────────────────────────────
    OUT_BANK = "OUT_BANK"
    OUT_PAYONEER = "OUT_PAYONEER"
    OUT_CASH_USDT = "OUT_CASH_USDT"
    OUT_UAH = "OUT_UAH"
    OUT_CNY = "OUT_CNY"
    OUT_ZL = "OUT_ZL"


# Назви рівно ті, що в 1С — сапорт має впізнавати їх без перекладу.
OPERATION_LABEL = {
    OperationType.IN_BANK: "Прием БН",
    OperationType.IN_BANK_CASH: "БН CASH",
    OperationType.IN_PAYONEER: "Прием Payoneer",
    OperationType.IN_PAYONEER_CASH: "Payoneer CASH",
    OperationType.IN_PAYPAL: "Прием PayPal",
    OperationType.IN_UAH: "Прием UAH",
    OperationType.IN_USDT_CASH: "USDT CASH",
    OperationType.IN_CASH_CASH: "CASH CASH",
    OperationType.IN_GOSHIK: "гошик",
    OperationType.IN_OTHER: "Прочий доход",
    OperationType.OUT_BANK: "Продажа БН",
    OperationType.OUT_PAYONEER: "Пополнение Payoneer",
    OperationType.OUT_CASH_USDT: "CASH USDT",
    OperationType.OUT_UAH: "Оплата UAH",
    OperationType.OUT_CNY: "Оплата CNY",
    OperationType.OUT_ZL: "Оплата ZL",
    OperationType.EXCHANGE: "Обмен",
    OperationType.CASHOUT: "Обнал",
    OperationType.TRANSFER: "Перевод",
    OperationType.DEPOSIT: "Пополнение",
    OperationType.WITHDRAW: "Вывод",
    OperationType.UNKNOWN: "",
}

# Порядок кнопок у списку вибору — той самий, що у файлі замовника.
OPERATION_CHOICES = (
    OperationType.IN_BANK, OperationType.IN_BANK_CASH,
    OperationType.IN_PAYONEER, OperationType.IN_PAYONEER_CASH,
    OperationType.IN_PAYPAL, OperationType.IN_UAH,
    OperationType.IN_USDT_CASH, OperationType.IN_CASH_CASH,
    OperationType.IN_GOSHIK, OperationType.IN_OTHER,
    OperationType.OUT_BANK, OperationType.OUT_PAYONEER,
    OperationType.OUT_CASH_USDT, OperationType.OUT_UAH,
    OperationType.OUT_CNY, OperationType.OUT_ZL,
)


# ── Поля, які сапорт може правити руками ─────────────────────────────────
# Лежить тут, а не в репозиторії: назви потрібні і базі, і кнопкам, а
# картка не має тягнути за собою пів шару доступу до даних заради
# словника з п'яти рядків.
#
# Міста тут немає навмисно. Воно розпізнається з переписки, і правити
# його руками означало б домовлятись, що важливіше — сказане клієнтом чи
# набране сапортом. Якщо розпізналось не те, лікувати треба словник.
# Назви полів — з погляду обмінки, а не клієнта.
#
# Було навпаки, і це плутало: `from_amount` — це те, що надсилає КЛІЄНТ,
# тобто те, що МИ ОТРИМУЄМО. Замовник сформулював прямо: «сумма получения
# — что мы получили, сумма отправки — то что мы отправляем». Дані в базі
# ті самі, змінились лише підписи.
# «Получаем / Отдаём» — з боку обмінника (28.10). «Сумма получения»
# читалась по-різному: одні думали про клієнта, інші про нас, і в Продажі
# БН команда сперечалась, яка з двох сум правильна.
EDITABLE_FIELDS = {
    "from_amount": "Получаем (сумма)",
    "to_amount": "Отдаём (сумма)",
    "from_currency": "Получаем (валюта)",
    "to_currency": "Отдаём (валюта)",
    "rate": "Курс",
    "tariff": "Тариф",
}


# ── Пріоритет ────────────────────────────────────────────────────────────
# Число, а не enum: список активних задач сортується за ним, і порівняння
# чисел у SQL простіше за порядок значень перерахування.
# Нуль — «обычный», бо саме нуль стоїть у базі за замовчуванням. Коли
# нулем був «низкий», кожна нова задача виходила з дошки позначеною 🔽,
# хоча ніхто її не понижував.
PRIORITY_LOW = -1
PRIORITY_NORMAL = 0
PRIORITY_CRITICAL = 1

# Рівнів два: звичайна задача й термінова.
#
# Було три, з «низьким» на додачу. Знижений пріоритет не означав нічого:
# задачу з ним однаково треба зробити сьогодні, а місце в списку він міняв.
# Значення -1 лишилось у базі заради старих рядків, у виборі його немає.
PRIORITY_LABEL = {
    PRIORITY_LOW: "Обычная задача",
    PRIORITY_NORMAL: "Обычная задача",
    PRIORITY_CRITICAL: "Срочная задача",
}
# Позначку показуємо лише там, де вона щось означає: «обычная» на кожній
# картці — це шум, який навчає не читати рядок узагалі.
PRIORITY_ICON = {
    PRIORITY_LOW: "",
    PRIORITY_NORMAL: "",
    PRIORITY_CRITICAL: "🔥",
}


class PaymentMethod(StrEnum):
    CASH = "CASH"                # нал / каса / готівка
    BANK_UAH = "BANK_UAH"        # моно / приват
    CARD = "CARD"
    IBAN = "IBAN"
    USDT_TRC20 = "USDT_TRC20"    # тезер / трц
    USDT_ERC20 = "USDT_ERC20"
    USDT_BEP20 = "USDT_BEP20"
    BTC = "BTC"
    OTHER_CRYPTO = "OTHER_CRYPTO"
    SWIFT = "SWIFT"
    # платіжні системи та біржові рахунки
    PAYONEER = "PAYONEER"
    WISE = "WISE"
    REVOLUT = "REVOLUT"
    PAYPAL = "PAYPAL"
    EXCHANGE_ACC = "EXCHANGE_ACC"
    UNKNOWN = "UNKNOWN"


class ReviewReason(StrEnum):
    LOW_CONFIDENCE = "LOW_CONFIDENCE"
    SUSPICIOUS_RECEIPT = "SUSPICIOUS_RECEIPT"
    INCOMPLETE = "INCOMPLETE"
    RATE_ANOMALY = "RATE_ANOMALY"
    CONFLICTING_UPDATE = "CONFLICTING_UPDATE"
    HIGH_VALUE = "HIGH_VALUE"
    AI_FAILURE = "AI_FAILURE"
    MANUAL = "MANUAL"
    # сторони визначені за порядком слів — оператор має підтвердити напрямок
    AMBIGUOUS_DIRECTION = "AMBIGUOUS_DIRECTION"


class FieldSource(StrEnum):
    AI = "AI"
    HUMAN = "HUMAN"
    RULE = "RULE"
    IMPORT = "IMPORT"


class OcrStatus(StrEnum):
    PENDING = "PENDING"
    PROCESSING = "PROCESSING"
    DONE = "DONE"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"


class InferenceKind(StrEnum):
    GATE = "GATE"
    EXTRACT = "EXTRACT"
    VISION = "VISION"
    OCR = "OCR"
    EMBED = "EMBED"


class OutboxStatus(StrEnum):
    PENDING = "PENDING"
    SENT = "SENT"
    FAILED = "FAILED"
    DEAD = "DEAD"


# ── Прапори форензики чеків ──────────────────────────────────────────────────

SUSPICIOUS_HARD = frozenset({"DUPLICATE_RECEIPT", "AMOUNT_MISMATCH", "COPY_MOVE"})
SUSPICIOUS_SOFT = frozenset({"BLURRY", "ELA_ANOMALY", "EDITED_METADATA", "STALE_DATE"})


def is_suspicious(flags: list[str]) -> bool:
    """Підозрілий, якщо є хоч один hard-прапор або ≥2 soft."""
    s = set(flags)
    return bool(s & SUSPICIOUS_HARD) or len(s & SUSPICIOUS_SOFT) >= 2


# ── Дозволені переходи між етапами ───────────────────────────────────────────
#
# Складено за реальним циклом із переписки: запит → реквізити → платіж →
# зарахування → видача → забрали. Кожен запис відповідає на питання
# «що має статись далі», і з нього ж малюється підпис кнопки.
#
# Живе тут, а не в шарі бота: це правило предметної області, а перевіряти
# його має репозиторій, який пише в базу, — інакше правило можна обійти,
# зайшовши з іншого боку.

# Що можна зробити із задачі одним натисканням.
#
# Після згортання етапів переходів лишилось два: взяти в роботу й
# повернути з зупинки. Решта — закриття та зупинки — доступна з будь-якого
# стану й живе в меню, бо це не «наступний крок», а зміна напрямку.
SUPPORT_NEXT: dict[DealStatus, tuple[str, DealStatus]] = {
    DealStatus.NEW: ("✋ Взять в работу", DealStatus.IN_PROGRESS),
    DealStatus.REQUIRES_REVIEW: ("✋ Взять в работу", DealStatus.IN_PROGRESS),
    DealStatus.ON_HOLD: ("▶️ Вернуть в работу", DealStatus.IN_PROGRESS),
    DealStatus.PROBLEM: ("▶️ Вернуть в работу", DealStatus.IN_PROGRESS),
    DealStatus.CONSULTATION: ("▶️ Вернуть в работу", DealStatus.IN_PROGRESS),
    # Оператор видав гроші й надіслав підтвердження. Сапортові лишилось
    # звірити це з чатом і закрити — тому крок із «Оплачено» веде одразу
    # в «Выполнена», без проміжних питань.
    DealStatus.PAID: ("✅ Подтвердить и закрыть", DealStatus.DONE),
}

OPERATOR_NEXT: dict[DealStatus, tuple[str, DealStatus]] = {
    DealStatus.NEW: ("✋ Взять на себя", DealStatus.IN_PROGRESS),
    DealStatus.REQUIRES_REVIEW: ("✋ Взять на себя", DealStatus.IN_PROGRESS),
    DealStatus.ON_HOLD: ("▶️ Вернуть в работу", DealStatus.IN_PROGRESS),
    DealStatus.PROBLEM: ("▶️ Вернуть в работу", DealStatus.IN_PROGRESS),
    DealStatus.CONSULTATION: ("▶️ Вернуть в работу", DealStatus.IN_PROGRESS),
}


# Кого кличе кожен зі станів-зупинок.
#
# Розподіл не наш — він у самих назвах статусів зі схеми замовника:
# «консультація» це питання клієнта, на яке відповідає казначей;
# «проблема» це «щось пішло не так, кличемо старших».
#
# Таблицею, а не умовою в коді: коли з'явиться третій такий стан, його
# додадуть сюди, а не шукатимуть по гілках, де ще треба вписати роль.
# Розподіл — від замовника, з його ж таблиці дошки. Спершу я вивів його
# з назв статусів і вивів навпаки: здавалось, що «проблема» це виклик
# старших, а «консультація» — питання до казначея. Насправді проблема
# майже завжди про гроші, тому нею займається казначей, а консультація
# доходить до керівника, бо там вирішують, робимо ми таку операцію чи ні.
ESCALATE_TO: dict[DealStatus, StaffRole] = {
    DealStatus.PROBLEM: StaffRole.TREASURER,
    # «Консультация» тепер — розмова з клієнтом, а не питання керівнику
    # (09.11, просила команда). Нікого не кличемо.
}

# Як роль підписана в таблиці. Замовник називає казначея ACCOUNTANT, і
# на дошці має стояти його слово; усередині роль лишається TREASURER, бо
# перейменування типу в базі коштувало б міграції заради підпису.
STAFF_ROLE_TAG = {
    StaffRole.SUPPORT: "@SUPPORT",
    StaffRole.OPERATOR: "@OPERATOR",
    StaffRole.TREASURER: "@ACCOUNTANT",
    StaffRole.BOSS: "@BOSS",
    StaffRole.ADMIN: "@SUPPORT",
}


def next_stage(board: str, current: DealStatus) -> tuple[str, DealStatus] | None:
    """Що можна зробити із задачі на цьому етапі з цієї дошки."""
    table = OPERATOR_NEXT if board == "OPERATOR" else SUPPORT_NEXT
    return table.get(current)
