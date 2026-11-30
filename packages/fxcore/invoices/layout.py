"""Макет рахунка. Одна сторінка, намальована за координатами.

Звідки взялись числа. Замовник дав три справжні рахунки, зроблені їхнім
генератором у Google Slides. Я вийняв із PDF положення кожного рядка,
кожної заливки й кожної картинки і переніс сюди як є. Тому все, що нижче,
це не дизайн, а обмір: рухати ці числа можна тільки маючи перед очима
новий зразок від замовника.

Чому малюємо самі, а не через шаблон і LibreOffice. Попередній підхід був
саме такий, і він дав два уроки. Перший: LibreOffice переносить текст сам,
і будь-який довший рядок тихо ламав верстку — блок реквізитів перетікав у
сусідню колонку, підпис директора з'їжджав на другу сторінку. Другий: щоб
відтворити чужий макет, шаблон однаково довелось би переробляти майже
цілком, і кожна правка в Word непередбачувано розсипалась по XML.

Тут же нічого не тече. Кожен рядок стоїть там, куди його поставили, а
текст, який не вміщається, не псує сторінку мовчки, а зупиняє складання з
поясненням, що саме скоротити. Заодно зник п'ятисекундний запуск
LibreOffice на кожен рахунок.

Система координат reportlab рахує від низу сторінки, а обмір зроблено від
верху. Щоб не тримати в голові два відліки, усі числа нижче — від верху, а
переворот робить `_y()` в одному місці.
"""

from __future__ import annotations

import io
import re
from decimal import Decimal
from pathlib import Path

from reportlab.lib.colors import Color, HexColor
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from fxcore.logging import get_logger

log = get_logger("invoices.layout")

PAGE_W, PAGE_H = 612.0, 792.0          # Letter, як в оригіналі

# ── кольори, зняті з PDF замовника ──
INK = Color(0.29803923, 0.32156864, 0.34117648)      # основний текст
MUTED = Color(0.54901963, 0.5803922, 0.6)            # підпис «BILL TO»
RULE = Color(0.87058824, 0.8784314, 0.88235295)      # лінія під шапкою
LINK = Color(0, 0, 1)
WHITE = Color(1, 1, 1)

# ── шрифт ──
#
# В оригіналі Tahoma. Її немає ні в Debian, ні в правах на поширення, тому
# в образ ставиться fonts-wine: це метрично сумісна заміна, зроблена саме
# для таких випадків. Якщо її не буде, беремо найближче з наявного, але
# кажемо про це в лог: мовчазна підміна шрифту зміщує кожен рядок, і
# шукати причину потім довго.
FONT, FONT_BOLD = "InvoiceText", "InvoiceText-Bold"

# Де шукати шрифт і за якими іменами. Шукаємо файли, а не пакет: назви
# файлів у різних складаннях різні (в Debian це wine-tahoma.ttf, деінде
# просто tahoma.ttf), і саме на цьому ми вже один раз погоріли — пакет
# стояв, а шлях не збігся, і рахунок мовчки зібрався чужим шрифтом.
_FONT_DIRS = ("/usr/share/fonts", "/usr/local/share/fonts")
_WANTED: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
    ("Tahoma", ("tahoma.ttf", "wine-tahoma.ttf"),
     ("tahomabd.ttf", "wine-tahoma-bold.ttf")),
    ("Verdana", ("verdana.ttf", "Verdana.ttf"),
     ("verdanab.ttf", "Verdana_Bold.ttf", "Verdana-Bold.ttf")),
    ("DejaVu Sans", ("DejaVuSans.ttf",), ("DejaVuSans-Bold.ttf",)),
)
_loaded = ""


def _find(names: tuple[str, ...]) -> Path | None:
    lowered = {n.lower() for n in names}
    for root in _FONT_DIRS:
        base = Path(root)
        if not base.is_dir():
            continue
        for path in base.rglob("*.ttf"):
            if path.name.lower() in lowered:
                return path
    return None


def fonts() -> str:
    """Зареєструвати шрифт один раз. Повертає назву того, що взяли."""
    global _loaded
    if _loaded:
        return _loaded

    for name, regular, bold in _WANTED:
        found_r, found_b = _find(regular), _find(bold)
        if found_r and found_b:
            pdfmetrics.registerFont(TTFont(FONT, str(found_r)))
            pdfmetrics.registerFont(TTFont(FONT_BOLD, str(found_b)))
            _loaded = name
            _check_metrics(name)
            return name

    raise RuntimeError(
        "В образе нет ни одного шрифта для счетов. Должен стоять пакет "
        "fonts-wine или fonts-dejavu — проверьте Dockerfile и пересоберите "
        "образ.")


# Найдовший рядок опису послуг і його ширина в оригіналі замовника, у
# пунктах. Опис незмінний, тому це готова лінійка: якщо шрифт ширший,
# сьомий рядок налізе на колонку QUANTITY.
_RULER = ("(RLSA, Dynamic, Normal), Testing SMART strategies using AI", 268.83)


def _check_metrics(name: str) -> None:
    """Сказати в лог, яким шрифтом складаємо й наскільки він ширший.

    Раніше від цього залежала верстка: опис послуг був розбитий на рядки
    заздалегідь, під ширину Tahoma, і чужий шрифт налазив на сусідню
    колонку. Тепер опис переноситься по місцю, тому підміна шрифта
    псує вигляд, але не ламає таблицю.

    Повідомляти все одно треба: документ має виглядати як їхній, а не
    «майже як їхній».
    """
    sample, expected = _RULER
    actual = pdfmetrics.stringWidth(sample, FONT, SIZE)
    drift = (actual - expected) / expected
    if name != "Tahoma":
        log.warning("invoices.font_substituted", used=name, wanted="Tahoma",
                    wider=f"{drift:+.0%}",
                    hint="документ соберётся правильно, но выглядеть будет "
                         "не совсем как у заказчика; поставьте fonts-wine")
    else:
        log.info("invoices.font", used=name, width=round(actual, 1))


# ── розміри тексту ──
SIZE = 10.0
TITLE_SIZE = 30.0

# Відстань від верху рядка до базової лінії, на якій стоїть текст. Знята
# з того самого PDF: для десятки це 7.64 pt.
BASE = 7.64
STEP = 12.0            # висота рядка всередині абзацу
STEP_WIDE = 12.35      # між рядками шапки й блоку платника
STEP_NOTES = 15.35     # між рядками блоку реквізитів

# ── шапка ──
TITLE_RIGHT, TITLE_BASE = 584.5, 38.18
HEAD_RIGHT, HEAD_BASE = 591.0, 69.21
RULE_Y = 132.6

LOGO_CENTER, LOGO_HEIGHT = (81.9, 65.9), 114.48   # центр і висота

# ── кому виставляємо ──
LEFT = 21.5
BILL_LABEL_BASE = 145.73
BILL_NAME_BASE = 158.08
BILL_WIDTH = 303.0

# Нижче цього рядка блок платника заходить на смугу таблиці.
BILL_BOTTOM = 220.0

# Кегль, міжрядковий крок і висота, з якої починається назва платника.
#
# Блок дрібнішає замість того, щоб відмовити. Раніше тут стояла жорстка
# стеля в п'ять рядків, і бот відмовлявся складати рахунок, коли рядків
# виходило шість. Виглядало це як вередування: сапорт вставляв рівно те,
# що стоїть у їхньому ж справжньому рахунку, а бот казав «покороче».
#
# Причина була не в даних, а в шрифті. На сервері замість Tahoma стоїть
# DejaVu, вона на тринадцять відсотків ширша, і рядок «Company address:
# Unit D3 11/F…» перестає вміщатись у ширину й стає двома. Тобто
# відмовляла верстка через те, чого сапорт не бачить і виправити не може.
#
# Тому роль стелі перейшла до розміру: не влазить у десятку — беремо
# дев'ять із половиною, потім дев'ять. Назва при цьому піднімається на
# два з половиною пункти, і вище не йде: над нею стоїть підпис «BILL TO»,
# і вони почали налазити одне на одне, щойно я підняв назву на шість.
#
# Відмова лишилась, але тепер вона настає на сьомому рядку — там, де блок
# і справді ненормальний.
BILL_FIT: tuple[tuple[float, float, float], ...] = (
    (SIZE, STEP_WIDE, BILL_NAME_BASE),
    (9.5, 11.6, 155.5),
    (9.0, 11.0, 155.5),
    (8.5, 10.4, 155.5),
    (8.0, 9.8, 155.5),
)

NUM_X, NUM_BASE = 430.6, 145.73
DATE_BASE = 163.09

# ── таблиця ──
BAND_Y, BAND_H = 220.34, 44.05
BODY_TOP = BAND_Y + BAND_H   # де починається тіло таблиці

# Межі колонок, зняті із заливок шапки. Тепер це не лише межі заливки:
# по них ідуть розділювачі, тому число має бути одне на обидва вжитки.
COLS = (0.0, 41.9, 311.9, 419.9, 509.9, 612.0)

COL_NO_CENTER = 20.9
COL_DESC_X = 42.9
COL_DESC_HEAD_X = 63.4       # підпис колонки стоїть із власним відступом
COL_QTY_CENTER, COL_QTY_HEAD_RIGHT = 365.9, 396.24
COL_UNIT_RIGHT, COL_UNIT_CENTER = 482.12, 464.9
COL_TOTAL_RIGHT, COL_TOTAL_CENTER = 588.43, 561.0

HEAD_ROW_BASE = 238.26       # перший рядок шапки таблиці

# Скільки місця лишається над блоком «Notes / Terms». Далі таблиця не
# росте: замість того, щоб налізти на реквізити, дрібнішає опис.
TABLE_BOTTOM = 505.0

# Відступ від лінії до тексту всередині клітинки. Шість пунктів — це
# приблизно півстрічки: менше виглядає як текст, притиснутий до лінії,
# більше з'їдає рядок опису й змушує дрібнішати весь кегль.
PAD = 6.0
# Ширина колонки опису за вирахуванням відступів з обох боків.
DESC_WIDTH = COLS[2] - COL_DESC_X - 8

# Опис послуг живе не тут, а в довіднику компаній: у кожної він свій.
# Спершу текст був один на всіх, бо й компанія була одна; другий шаблон
# замовника показав, що це не константа документа, а дані — у нього
# розробка, перелічена списком, замість суцільного абзацу про рекламу.
#
# Розбиття на рядки рахується по місцю. До цього тут лежали готові
# тринадцять рядків, розрізані під ширину Tahoma, і логіка була та, що
# так низ сторінки не поїде. Вийшло навпаки: на сервері Tahoma не
# встановилась, рядки стали ширшими за колонку й налізли на QUANTITY.
# Тобто жорстке розбиття не захистило верстку, а лише сховало від нас,
# що шрифт інший.

# Рядок опису, що починається з дефіса, стає пунктом переліку — так у
# другому шаблоні замовника перелічені етапи розробки.
BULLET_INDENT = 14.0
BULLET_TEXT = 24.0

# ── низ сторінки ──
NOTES_LABEL_BASE = 517.10
NOTES_BASE = 532.45
NOTES_WIDTH = 294.0
NOTES_BOTTOM = 640.0         # далі починається блок повідомлення

NOTICE_BASE = 655.01
NOTICE = ("Please check the payment details carefully before paying "
          "this invoice.")

THANKS_BASE = 687.69
# Переносимо по місцю, а не готовими рядками. Текст ширший за колонку
# опису, і на чужому шрифті хвіст просто виїжджав за край сторінки —
# ту саму помилку ми вже виправляли в таблиці.
THANKS = ("Thank you for choosing us. If you have any questions about "
          "this invoice, please contact us at the email address above.")
FOOT_WIDTH = 572.0

SIGN_COMPANY_BASE = 741.97
SIGN_DIRECTOR_BASE = 757.32
SIGN_RULE = (283.95, 447.45)

# Печатка й підпис.
#
# В оригіналі вони вдвічі більші: печатка 177 пунктів у поперечнику, це
# понад шість сантиметрів на папері, а підпис — майже десять у ширину.
# Справжня кругла печатка має близько чотирьох сантиметрів, і поруч із
# нею такий відбиток читається як картинка, наліплена поверх документа,
# а не як печатка. Замовник сказав те саме коротше: «вони ультра
# величезні».
#
# Тому обидві зменшені приблизно до натуральних розмірів і лишені там
# само — над лінією підпису, з нахилом печатки праворуч від нього.
# Числа тут уже не обмір, а єдине місце, де ми свідомо відходимо від
# їхнього макета.
STAMP_CENTER, STAMP_WIDTH = (446.0, 726.0), 113.0

# Розміри взяті з життя, а не з макета. У макеті замовника печатка
# займала понад шість сантиметрів — це вдвічі більше за справжню, і
# виглядало як наліплена картинка. Сто тринадцять пунктів це рівно
# сорок міліметрів: стандартний розмір круглої печатки юрособи, під який
# зроблено звичайні оснастки. Підпис сорок шість пунктів — шістнадцять
# міліметрів заввишки, теж як на папері.
#
# Підпис міряємо за висотою, а не за шириною. Підписи в директорів різні
# за розмахом: один розчерк удвічі ширший за інший при тій самій висоті
# літер. Якби ми задавали ширину, широкий підпис виходив би нормальним, а
# вузький — велетенським, бо його розтягнуло б на ту саму ширину.
SIGN_CENTER, SIGN_HEIGHT = (354.0, 748.0), 46.0

# Посилання й пошта всередині рядка. У першої компанії сайт стоїть
# окремим рядком, у другої — після підпису «Web: », а поруч у тому ж
# блоці «E-mail: …». Тому фарбуємо не рядок цілком, а саме адресу.
_LINK = re.compile(
    r"(https?://\S+|www\.\S+|[\w.+-]+@[\w-]+\.[\w.-]+)", re.IGNORECASE)


class LayoutError(RuntimeError):
    """Вміст не вміщається. Текст іде людині в чат як є."""


def _y(top: float) -> float:
    """Координата від верху → координата reportlab від низу."""
    return PAGE_H - top


def wrap(text: str, width: float, size: float = SIZE,
         bold: bool = False) -> list[str]:
    """Розбити рядок по ширині. Довге слово лишаємо як є.

    Різати слово посередині не можна: у цих блоках слова це IBAN, SWIFT і
    адреси сайтів, і рахунок із розірваним номером рахунка гірший за
    рахунок із рядком, що трохи виступає.
    """
    # Шрифт реєструємо тут, а не покладаємось на те, що хтось зробив це
    # на старті.
    #
    # Саме цього й бракувало: CRM реєструє шрифти при запуску, а новий
    # бот рахунків — ні, і перше ж вимірювання ширини падало з «немає
    # такого шрифта». Падало всередині обробника, тому зовні це виглядало
    # як «бот не відповідає»: людина вставила платника, і тиша.
    #
    # fonts() сама нічого не робить удруге, тож виклик тут безкоштовний.
    fonts()

    font = FONT_BOLD if bold else FONT
    words, out, line = text.split(), [], ""
    for word in words:
        trial = f"{line} {word}".strip()
        if line and pdfmetrics.stringWidth(trial, font, size) > width:
            out.append(line)
            line = word
        else:
            line = trial
    out.append(line)
    return out


def describe(text: str, size: float) -> list[tuple[float, str]]:
    """Опис послуги → рядки з відступами.

    Абзаци розділені переносом; той, що починається з дефіса, стає
    пунктом переліку. Так у другому шаблоні замовника: «IT development
    services:» і під ним вісім пунктів із дефісами. Суцільний абзац —
    теж законний вигляд, він у першої компанії.

    Повертаємо пари (відступ, текст), а не готові рядки: дефіс
    малюється окремо від тексту, інакше перенесений пункт починався б із
    дефіса вдруге.
    """
    out: list[tuple[float, str]] = []
    for para in (text or "").splitlines():
        para = para.strip()
        if not para:
            continue
        if para.startswith(("-", "–", "—", "•")):
            body = para[1:].strip()
            width = DESC_WIDTH - BULLET_TEXT
            out += [(BULLET_TEXT, line) for line in wrap(body, width, size)]
        else:
            out += [(0.0, line) for line in wrap(para, DESC_WIDTH, size)]
    return out or [(0.0, "")]


class Sheet:
    """Аркуш, на якому стоїть один рахунок."""

    def __init__(self, assets: Path) -> None:
        fonts()
        self.assets = Path(assets)
        self.buf = io.BytesIO()
        self.c = canvas.Canvas(self.buf, pagesize=(PAGE_W, PAGE_H))

    # ── дрібні помічники ──

    def text(self, x: float, top: float, value: str, *, bold: bool = False,
             size: float = SIZE, colour: Color = INK,
             align: str = "left") -> None:
        self.c.setFont(FONT_BOLD if bold else FONT, size)
        self.c.setFillColor(colour)
        if align == "right":
            self.c.drawRightString(x, _y(top), value)
        elif align == "center":
            self.c.drawCentredString(x, _y(top), value)
        else:
            self.c.drawString(x, _y(top), value)

    def rich(self, x: float, top: float, line: str, *,
             align: str = "left", size: float = SIZE) -> None:
        """Рядок, у якому адреси сайтів і пошти сині й підкреслені.

        Шматками, а не цілим рядком: «Web: https://…» це підпис звичайним
        кольором і адреса синім, і красити тут усе однаково означало б
        або втратити посилання, або пофарбувати підпис.

        Праве вирівнювання доводиться рахувати самим: reportlab уміє
        drawRightString лише для одного шматка, а в нас їх кілька, і
        кожен зі своїм кольором.
        """
        parts = [p for p in _LINK.split(line) if p]
        widths = [pdfmetrics.stringWidth(p, FONT, size) for p in parts]
        start = x - sum(widths) if align == "right" else x

        at = start
        for part, width in zip(parts, widths):
            link = bool(_LINK.fullmatch(part))
            self.text(at, top, part, size=size,
                      colour=LINK if link else INK)
            if link:
                self.c.setStrokeColor(LINK)
                self.c.setLineWidth(0.6)
                self.c.line(at, _y(top + 1.5), at + width, _y(top + 1.5))
            at += width

    def pair(self, x: float, top: float, label: str, value: str) -> None:
        """«Invoice Number: » жирним і значення звичайним, одним рядком."""
        self.text(x, top, label, bold=True)
        width = pdfmetrics.stringWidth(label, FONT_BOLD, SIZE)
        self.text(x + width, top, value)

    def image(self, name: str, centre: tuple[float, float], *,
              width: float | None = None, height: float | None = None) -> None:
        """Картинка за центром і одним розміром; другий — із пропорцій.

        Так, а не прямокутником. У кожної компанії свої логотип, печатка
        й підпис, і пропорції в них різні: підпис одного директора вдвічі
        ширший за підпис іншого. Жорсткий прямокутник або розтягнув би
        картинку, або лишив би поля з одного боку, і на кожну нову
        компанію довелось би підбирати числа заново. Центр лишається
        спільним, а решта рахується.
        """
        path = self.assets / name
        if not path.is_file():
            raise LayoutError(
                f"Нет файла {name} для этой компании. Он должен лежать в "
                f"образе вместе с кодом, в папке assets/invoice — похоже, "
                f"сборка прошла не полностью или в справочнике указана "
                f"чужая папка.")

        picture = ImageReader(str(path))
        iw, ih = picture.getSize()
        if width is None:
            width = height * iw / ih
        else:
            height = width * ih / iw

        cx, cy = centre
        self.c.drawImage(picture, cx - width / 2, _y(cy + height / 2),
                         width, height, mask="auto")

    def table(self, items, total: str, currency: str,
              grid: str = "") -> None:
        """Тіло таблиці: позиції, розділювачі колонок і підсумок.

        Замовник сказав, що не видно, де кінчається послуга й починається
        кількість. Він має рацію, і причина не в шрифті: у макеті колонки
        розділені лише пробілом, а опис — суцільна стіна тексту на
        тринадцять рядків. Поки все вміщалось, це якось читалось; щойно
        рядок дістав до сусідньої колонки, стало нечитабельно зовсім.

        Тому тут з'явилось дві речі, яких в оригіналі не було: тонкі
        вертикальні лінії між колонками й горизонтальні між позиціями.
        Це єдина зміна в самій таблиці — кольори, розміри й розташування
        колонок лишились їхні.

        Кегль опису добирається так, щоб таблиця вмістилась над блоком
        реквізитів. За Tahoma це звичайні десять; ширший шрифт дасть
        більше рядків і дев'ять або вісім. Дрібніший текст гірший за
        рівний, але обидва кращі за текст, який налазить на сусідній.
        """
        size, lines = self._fit(items)
        step = size * 1.2

        tops = [BODY_TOP]
        heights = [len(rows) * step + 2 * PAD for rows in lines]
        totals_h = 2 * STEP + 2 * PAD

        for h in heights:
            tops.append(tops[-1] + h)

        # ── розділювачі, якщо компанія їх просить ──
        if grid:
            bottom = tops[-1] + totals_h
            self.c.setStrokeColor(HexColor("#" + grid))
            self.c.setLineWidth(0.5)
            for x in COLS[1:-1]:
                self.c.line(x, _y(BODY_TOP), x, _y(bottom))
            for y in (*tops[1:], bottom):
                self.c.line(COLS[0], _y(y), COLS[-1], _y(y))

        # ── позиції ──
        for i, ((_text, qty, unit, sum_), rows) in enumerate(
                zip(items, lines), 0):
            top = tops[i] + PAD + size * 0.76
            self.text(COL_NO_CENTER, top, str(i + 1), align="center",
                      size=size)
            for j, (indent, line) in enumerate(rows):
                if indent:
                    self.text(COL_DESC_X + BULLET_INDENT, top + j * step,
                              "-", size=size)
                self.text(COL_DESC_X + indent, top + j * step, line, size=size)

            # Значення — по середині своєї клітинки, а не навпроти
            # першого рядка опису. Опис у першої позиції на тринадцять
            # рядків, і число, притиснуте до верху, читалось як підпис до
            # першого рядка, а не як кількість за всю послугу.
            middle = tops[i] + heights[i] / 2 + SIZE * 0.36
            for x, value in ((COL_QTY_CENTER, qty),
                             (COL_UNIT_CENTER, unit),
                             (COL_TOTAL_CENTER, sum_)):
                self.text(x, middle, value, align="center")

        # ── підсумок ──
        base = tops[-1] + PAD + SIZE * 0.76
        self.text(COL_UNIT_RIGHT, base, "Amount no", bold=True, align="right")
        self.text(COL_UNIT_RIGHT, base + STEP, f"VAT ({currency}):",
                  bold=True, align="right")
        self.text(COL_TOTAL_CENTER, base + STEP / 2, total, bold=True,
                  align="center")

    def _fit(self, items) -> tuple[float, list[list[tuple[float, str]]]]:
        """Кегль, за якого таблиця вміщається, і розбитий опис.

        Перебираємо зверху вниз і беремо перший, що влазить. Нижче восьми
        не опускаємось: дрібніше вже не читається, і краще хай документ
        вийде тісним, ніж нерозбірливим — тісноту людина побачить одразу,
        а нерозбірливість помітить контрагент.
        """
        for size in (SIZE, 9.5, 9.0, 8.5, 8.0):
            step = size * 1.2
            lines = [describe(text, size) for text, *_ in items]
            height = sum(len(r) * step + 2 * PAD for r in lines) \
                + 2 * STEP + 2 * PAD
            if BODY_TOP + height <= TABLE_BOTTOM:
                return size, lines
        return 8.0, [describe(text, 8.0) for text, *_ in items]

    def block(self, top: float, lines: list[str], step: float,
              width: float, size: float = SIZE) -> float:
        """Вільний текст, рядок за рядком. Повертає базову лінію останнього.

        Переноси всередині рядка йдуть щільніше за самі рядки: так у
        замовника, і так видно, що «Bank address» із двох рядків це одне
        поле, а не два.
        """
        base = top
        for i, line in enumerate(lines):
            if i:
                base += step
            for j, piece in enumerate(wrap(line, width, size)):
                if j:
                    base += size * 1.2
                self.rich(LEFT, base, piece, size=size)
        return base


def bill_lines(details: str, size: float = SIZE) -> list[str]:
    """Рядки під назвою платника — після перенесення по ширині."""
    out: list[str] = []
    for raw in (details or "").splitlines():
        if raw.strip():
            out += wrap(raw.strip(), BILL_WIDTH, size)
    return out


def bill_fit(details: str) -> tuple[float, float, float, list[str]] | None:
    """Кегль, крок, верх і рядки, за яких блок платника вміщається.

    None означає, що не вміщається навіть найдрібнішим — тобто рядків
    справді забагато, і це вже не питання шрифта.
    """
    attempt = None
    for size, step, top in BILL_FIT:
        lines = bill_lines(details, size)
        attempt = (size, step, top, lines)
        if top + len(lines) * step <= BILL_BOTTOM:
            return attempt
    return None


def check(draft) -> None:
    """Чи складеться документ узагалі. Не малює нічого.

    Потрібна тому, що номер рахунка видається ДО складання: він друкується
    в самому документі, тож інакше ніяк. Через це провалене складання
    з'їдало номер назавжди — описка в адресі платника пробивала дірку в
    нумерації, яку потім нікому було пояснити.

    Тепер усе, що може не влізти, перевіряється тут, до видачі номера. Ці
    самі перевірки лишаються й у малюванні: там вони остання лінія, а тут
    перша, і дешевша.
    """
    # Перевірка описує саме цей бланк: його ширину, його місце під
    # реквізитами. Для макетів із картинковою шапкою в неї немає сенсу —
    # там інша сторінка й інші межі, і вона відмовляла б на рахунках,
    # які насправді складаються.
    #
    if draft.company.layout != "classic":
        return

    if bill_fit(draft.client_details) is None:
        got = len(bill_lines(draft.client_details, BILL_FIT[-1][0]))
        raise LayoutError(
            f"Данные плательщика не помещаются: получается {got} строк, а "
            f"дальше начинается таблица. Бот уже уменьшил их настолько, "
            f"насколько можно.\n\n"
            f"Уберите лишнее — обычно хватает убрать одну из ссылок или "
            f"свести адрес в одну строку. Номер счёта при этом ещё не "
            f"выдан, всё остальное останется на месте.")

    notes = [ln.strip() for ln in draft.preset.notes.splitlines() if ln.strip()]
    base = NOTES_BASE
    for i, line in enumerate(notes):
        if i:
            base += STEP_NOTES
        base += STEP * (len(wrap(line, NOTES_WIDTH)) - 1)
    if base > NOTES_BOTTOM:
        raise LayoutError(
            f"Реквизиты «{draft.preset.label}» не помещаются: под них на "
            f"листе около семи строк, а нужно больше. Уберите лишние строки "
            f"или сократите адрес банка.")


def draw(draft, assets: Path) -> bytes:
    """Скласти PDF одного рахунка."""
    s = Sheet(assets)
    c = s.c
    company, preset = draft.company, draft.preset
    cur = preset.currency

    # ── шапка ──
    s.image("logo.png", LOGO_CENTER, height=LOGO_HEIGHT)
    s.text(TITLE_RIGHT, TITLE_BASE, "INVOICE", size=TITLE_SIZE, align="right")

    s.text(HEAD_RIGHT, HEAD_BASE, company.name.upper(), bold=True,
           align="right")
    base = HEAD_BASE
    for line in company.details.splitlines():
        if not line.strip():
            continue
        base += STEP_WIDE
        s.rich(HEAD_RIGHT, base, line.strip(), align="right")

    c.setStrokeColor(RULE)
    c.setLineWidth(1)
    c.line(0, _y(RULE_Y), PAGE_W, _y(RULE_Y))

    # ── кому виставляємо ──
    s.text(LEFT, BILL_LABEL_BASE, "BILL TO", colour=MUTED)

    check(draft)
    size, step, top, lines = bill_fit(draft.client_details)
    s.text(LEFT, top, draft.client_name, bold=True, size=size)
    s.block(top + step, lines, step, BILL_WIDTH, size)

    s.pair(NUM_X, NUM_BASE, "Invoice Number: ", draft.number)
    s.pair(NUM_X, DATE_BASE, "Invoice Date: ",
           draft.issued_on.strftime("%B %d, %Y"))

    # ── таблиця ──
    c.setFillColor(HexColor("#" + company.band))
    c.rect(0, _y(BAND_Y + BAND_H), PAGE_W, BAND_H, stroke=0, fill=1)

    s.text(COL_NO_CENTER, HEAD_ROW_BASE, "#", bold=True, colour=WHITE,
           align="center")
    s.text(COL_DESC_HEAD_X, HEAD_ROW_BASE, "DESCRIPTION", bold=True,
           colour=WHITE)
    s.text(COL_QTY_HEAD_RIGHT, HEAD_ROW_BASE, "QUANTITY", bold=True,
           colour=WHITE, align="right")
    s.text(COL_UNIT_RIGHT, HEAD_ROW_BASE, "UNIT COST,", bold=True,
           colour=WHITE, align="right")
    s.text(COL_UNIT_RIGHT, HEAD_ROW_BASE + STEP, cur, bold=True, colour=WHITE,
           align="right")
    s.text(COL_UNIT_RIGHT, HEAD_ROW_BASE + 2 * STEP, "no VAT", bold=True,
           colour=WHITE, align="right")
    s.text(COL_TOTAL_RIGHT, HEAD_ROW_BASE, f"TOTAL, {cur}", bold=True,
           colour=WHITE, align="right")
    s.text(COL_TOTAL_RIGHT, HEAD_ROW_BASE + STEP, "no VAT", bold=True,
           colour=WHITE, align="right")

    items = (
        (company.item_1, f"{draft.quantity} hour",
         money(company.hourly_rate), money(draft.item_1)),
        (company.item_2, "1", money(draft.item_2), money(draft.item_2)),
    )
    s.table(items, money(draft.total), cur, company.grid)

    # ── реквізити ──
    s.text(LEFT, NOTES_LABEL_BASE, "Notes / Terms", bold=True)
    notes = [ln.strip() for ln in preset.notes.splitlines() if ln.strip()]
    last = s.block(NOTES_BASE, notes, STEP_NOTES, NOTES_WIDTH)
    if last > NOTES_BOTTOM:
        raise LayoutError(
            f"Реквизиты «{preset.label}» не помещаются: под них на листе "
            f"около семи строк, а нужно больше. Уберите лишние строки или "
            f"сократите адрес банка, иначе они налезут на текст ниже.")

    # ── низ ──
    for i, line in enumerate(wrap(NOTICE, FOOT_WIDTH)):
        s.text(LEFT, NOTICE_BASE + i * STEP, line)
    for i, line in enumerate(wrap(THANKS, FOOT_WIDTH)):
        s.text(LEFT, THANKS_BASE + i * STEP, line)

    s.image("stamp.png", STAMP_CENTER, width=STAMP_WIDTH)
    s.image("signature.png", SIGN_CENTER,
            height=float(company.sign_height or SIGN_HEIGHT))

    s.text(LEFT, SIGN_COMPANY_BASE, company.name.upper(), bold=True)
    s.text(LEFT, SIGN_DIRECTOR_BASE, company.director_line)
    c.setStrokeColor(INK)
    c.setLineWidth(0.8)
    c.line(SIGN_RULE[0], _y(SIGN_DIRECTOR_BASE + 1.5),
           SIGN_RULE[1], _y(SIGN_DIRECTOR_BASE + 1.5))

    c.setTitle(f"Invoice {draft.number}")
    c.setAuthor(company.name)
    c.showPage()
    c.save()
    return s.buf.getvalue()


def money(value) -> str:
    """12800 → «12 800,00». Пробіл між тисячами, кома перед центами.

    Кома, а не крапка: так у всіх трьох рахунках замовника. Для документа,
    який читає європейський банк, це звичний запис, і міняти його на
    крапку заради нашої звички не варто.
    """
    whole, _, cents = f"{Decimal(value):.2f}".partition(".")
    grouped = f"{int(whole):,}".replace(",", " ")
    return f"{grouped},{cents}"
