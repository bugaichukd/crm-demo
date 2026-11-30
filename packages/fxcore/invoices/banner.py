"""Макети з картинковою шапкою.

Перші дві компанії — плаский бланк: смуга одного кольору, текст, лінії.
Усе це малюється кодом, і так і треба. Решта влаштована інакше: угорі
градієнт або фотографія, у ній QR, унизу водяний знак або смуга логотипів
партнерів. Перемальовувати таке кодом означає вгадувати градієнт і
домальовувати QR, який однаковий у кожному рахунку компанії.

Тому тут шапка й підвал беруться картинкою з оригіналу, а кодом
друкується рівно те, що міняється від рахунка до рахунка: номер, дата,
платник, рядки таблиці, суми. Печатка й підпис лишаються окремими
картинками, бо лягають поверх тексту.

Числа в профілях знято з оригіналів розбором PDF: координати тексту
через bbox, прямокутники й кольори — з потоку сторінки, картинки — з
ресурсів. Жодне з них не підібране на око, і міняти їх «щоб краще
виглядало» не можна: документ бачить контрагент, і він бачив попередній.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from decimal import Decimal
from pathlib import Path

from reportlab.lib.colors import Color, HexColor
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen import canvas

import re

from fxcore.invoices.models import Draft
from fxcore.logging import get_logger

log = get_logger("invoices.banner")


# ─────────────────────────── шрифти ───────────────────────────

# Чим замінюємо фірмові шрифти макета.
#
# Calibri й Arial на сервері не стоять і стояти не можуть — вони не
# вільні. Carlito й Liberation Sans зроблені саме як метрично сумісні
# заміни: та сама ширина кожного символу, тобто рядки лягають так само.
# DejaVu тут остання надія: він ширший приблизно на 13%, і довгий опис
# у нього налізе на сусідню колонку.
_FACES: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "Calibri": (("Carlito-Regular.ttf", "calibri.ttf"),
                ("Carlito-Bold.ttf", "calibrib.ttf")),
    "Arial": (("LiberationSans-Regular.ttf", "arial.ttf", "Arial.ttf"),
              ("LiberationSans-Bold.ttf", "arialbd.ttf", "Arial_Bold.ttf")),
    # Verdana. Метрично сумісного клону в природі немає — на відміну від
    # Arial і Calibri, під Verdana ніхто такого не робив. DejaVu Sans
    # найближчий: він походить від Bitstream Vera, яку малювали під ті
    # самі широкі пропорції. Рядки будуть трохи інші, але не вдвічі, як
    # із Arial.
    "Verdana": (("verdana.ttf", "Verdana.ttf", "DejaVuSans.ttf"),
                ("verdanab.ttf", "Verdana_Bold.ttf", "DejaVuSans-Bold.ttf")),
    # Montserrat вільний, але в системних пакетах Debian його немає.
    # Поки файл не покладуть у assets/fonts, береться Liberation Sans:
    # ширини інші, тому рядки трохи зсунуться, і в логу буде попередження.
    "Montserrat": (("Montserrat-Regular.ttf", "LiberationSans-Regular.ttf"),
                   ("Montserrat-Bold.ttf", "LiberationSans-Bold.ttf")),
}
# Де шукати шрифти. Перша тека — наша: туди кладуть те, чого немає в
# системних пакетах. Montserrat із макета LUMEN вільний, але в Debian
# його немає, і просити адміністратора збирати образ заради одного файла
# безглуздо — досить покласти ttf поруч із картинками компанії.
_DIRS = ("assets/fonts", "/usr/share/fonts", "/usr/local/share/fonts")
_ready: dict[str, str] = {}


def _file(names: tuple[str, ...]) -> Path | None:
    lowered = {n.lower() for n in names}
    for root in _DIRS:
        base = Path(root)
        if not base.is_dir():
            continue
        for path in base.rglob("*.ttf"):
            if path.name.lower() in lowered:
                return path
    return None


def fonts() -> dict[str, str]:
    """Зареєструвати шрифти один раз. Повертає, що чим замінили."""
    if _ready:
        return _ready

    from reportlab.pdfbase.ttfonts import TTFont

    for face, (regular, bold) in _FACES.items():
        found_r, found_b = _file(regular), _file(bold)
        if found_r is None or found_b is None:
            # Запасний шлях. DejaVu ширший приблизно на 13%, тому довгий
            # опис у ньому налізе на сусідню колонку — але документ усе
            # одно складеться, а в логу буде видно причину.
            found_r = _file(("DejaVuSans.ttf",))
            found_b = _file(("DejaVuSans-Bold.ttf",))
            if found_r is None or found_b is None:
                raise RuntimeError(
                    f"На сервере нет шрифтов для {face} и нет DejaVu. "
                    f"Поставьте fonts-crosextra-carlito, fonts-liberation и "
                    f"fonts-dejavu и пересоберите образ.")
            log.warning("banner.font_missing", face=face,
                        hint="поставьте fonts-crosextra-carlito и "
                             "fonts-liberation: DejaVu шире, строки поедут")

        pdfmetrics.registerFont(TTFont(face, str(found_r)))
        pdfmetrics.registerFont(TTFont(f"{face}-Bold", str(found_b)))
        _ready[face] = found_r.name
        log.info("banner.font", face=face, file=found_r.name)
    return _ready


# ─────────────────────────── профіль ───────────────────────────


@dataclass(frozen=True)
class Image:
    """Картинка й повна матриця її розміщення.

    Матриця, а не прямокутник, бо печатку в цих бланках ставлять під
    кутом — від руки, як на папері. Прямокутник кут не описує: якщо
    взяти його габарити й намалювати картинку рівно, печатка виходить
    помітно більшою за справжню й стоїть прямо. Саме так я її й зробив
    спершу, і це перше, що впало в око замовнику.

    Шість чисел — ті самі, що в операторі `cm` оригіналу: вони
    відображають одиничний квадрат у те місце, де картинка стоїть.
    """

    file: str
    a: float
    b: float
    c: float
    d: float
    e: float
    f: float

    @classmethod
    def flat(cls, file: str, x: float, y: float,
             width: float, height: float) -> "Image":
        """Картинка без повороту — шапка, підвал, водяний знак."""
        return cls(file, width, 0.0, 0.0, height, x, y)


@dataclass(frozen=True)
class Column:
    """Колонка таблиці позицій."""

    key: str            # no | desc | qty | cost | total
    x: float
    width: float
    label: str
    align: str = "center"
    # Чи заливати колонку кольором рядка. У макеті ORBITAL опис і
    # «unit cost» лишаються білими, і це не недогляд — так у їхньому файлі.
    fill: bool = True


@dataclass(frozen=True)
class Block:
    """Блок тексту: де починається й з яким кроком іде вниз."""

    x: float
    top: float          # від верху сторінки
    step: float
    size: float
    # Порожньо означає «той, що в профілі». Інакше неможливо відрізнити
    # «цьому блоку потрібен саме Arial» від «тут нічого не вказано».
    face: str = ""
    bold: bool = False

    # Вирівнювання самого блоку. Доти його можна було задати лише в
    # місці виклику, тобто профіль не міг сказати «цей рядок по центру» —
    # і рядок, якому це потрібно, доводилось би ставити окремим кодом.
    align: str = "left"
    width: float = 0.0


@dataclass(frozen=True)
class Profile:
    """Обміряний макет однієї компанії."""

    page: tuple[float, float]
    images: tuple[Image, ...]

    # Ліворуч — назва документа, номер і дата. Кожен рядок своїм блоком:
    # у макеті між ними нерівні проміжки, і один «крок» їх не опише.
    title: str
    title_at: Block
    number_at: Block
    date_at: Block

    # Праворуч — кому виставляємо.
    client_at: Block
    client_width: float

    columns: tuple[Column, ...]
    head_top: float
    head_height: float
    body_top: float
    total_height: float

    head_color: str
    row_color: str
    total_color: str
    head_text: str = "FFFFFF"
    ink: str = "000000"

    # Текст у шапці таблиці буває дворядковим: «TOTAL, EUR» і під ним
    # дрібним «VAT not applicable».
    head_note: str = ""

    # Шрифт усього бланка. Блок може його перебити, але майже ніколи не
    # потребує: бланк набрано одним шрифтом.
    #
    # KR набрано Calibri — це видно в самому PDF замовника. У нас усе
    # малювалось Arial, бо так стояло за замовчуванням, і кожен рядок
    # виходив на 10-13% ширший за їхній. На око це читається як «шрифт
    # не той», хоча літери схожі.
    face: str = "Arial"

    payment_title: str = "PAYMENT INFO:"
    payment_at: Block | None = None
    payment_lines_at: Block | None = None

    director_at: Block | None = None
    director_line_at: Block | None = None

    # Опис позицій. Перша позиція — дрібним суцільним текстом, перший
    # її рядок жирний; друга — великим жирним у два рядки. Так у їхньому
    # документі, і це не прикраса: перша позиція це перелік робіт, друга
    # одне речення про бюджет.
    desc_step: float = 9.2
    desc_size: float = 8.0
    item2_step: float = 11.5
    item2_size: float = 10.0
    item2_bold: bool = True

    # ── необовʼязкове, бо є не в кожному макеті ──

    # Назва документа й «кому» міняються місцями: у ORBITAL номер
    # ліворуч, у LUMEN — праворуч. Описуємо координатами, а не
    # прапорцем «дзеркально»: так видно, де саме що стоїть.

    # Значення номера й дати окремою колонкою (VERTEX: «Invoice #:»
    # ліворуч, сам номер за 130 пунктів правіше).
    value_x: float = 0.0

    # Рядок ПДВ над підсумком. У LUMEN він є й завжди нульовий.
    vat_label: str = ""
    total_label: str = "TOTAL"
    vat_height: float = 0.0

    # Межі замість заливки: у VERTEX рядки таблиці білі, з тонкою рамкою.
    row_border: str = ""

    # Сума словами під таблицею.
    words_at: Block | None = None

    # Застереження дрібним шрифтом під сумою.
    notices: tuple[str, ...] = ()
    notices_at: Block | None = None

    # Рядок підпису малюється не картинкою, а символами підкреслення —
    # у VERTEX він стоїть окремо від імені директора.
    sign_rule_at: Block | None = None
    sign_rule: str = ""

    # «TO:» власним рядком чи разом із назвою платника. Дрібниця, але
    # саме такі дрібниці відрізняють бланк від схожого на нього.
    client_label: str = "TO: "
    label_own_line: bool = False

    # Перший рядок першої позиції жирним. У ORBITAL це заголовок
    # переліку робіт, у решти — звичайний текст.
    first_bold: bool = True

    # Десятковий роздільник. У ORBITAL і VERTEX кома, у LUMEN
    # крапка. Це не дрібниця: суму звіряють із платіжкою.
    decimal: str = ","

    # Заголовок над платником («Invoice to:»). Де його немає, блок
    # починається одразу з назви.
    client_title: str = ""
    client_title_at: Block | None = None

    # Другий стовпчик реквізитів: ліворуч компанія, праворуч банк. У
    # VERTEX вони стоять поруч, і розділяє їх порожній рядок у наборі.
    bank_at: Block | None = None

    # Підкреслення заголовка реквізитів.
    payment_rule: bool = True

    # Підпис над іменем директора. {name} — назва компанії.
    director_title: str = "Director"

    # Окремий рядок над підписом — ввічливість, а не реквізит: «Thank you
    # for your cooperation…».
    #
    # Знадобився тому, що в KR під таблицею стоять ОБИДВА рядки: подяка
    # й назва компанії біля риски підпису. Поки поле було одне, подяка
    # займала слот назви, і назва з документа зникала зовсім. Помітити це
    # можна було, лише поклавши наш рахунок поряд з їхнім.
    extra: str = ""
    extra_at: Block | None = None

    # Вільний рядок під таблицею: «Payment according … dated …».
    footnote_at: Block | None = None

    # Де таблиця закінчувалась в оригіналі, з якого знято макет.
    #
    # Поки позицій рівно дві, усе під таблицею можна ставити абсолютними
    # координатами — вона завжди однакової висоти. З номенклатурою це
    # перестає працювати: сімнадцять рядків зсувають підсумок на півсто-
    # рінки, а сума прописом, застереження, підпис і печатка лишаються
    # там, де були, і налазять одне на одне.
    #
    # Тому все, що нижче таблиці, зсувається на різницю між тим, де вона
    # закінчилась насправді, і цим числом. Угору не зсуваємо ніколи:
    # рахунок на одну позицію має виглядати як оригінал, а не піднятись.
    table_bottom: float = 0.0

    # Наскільки можна підтягнути блоки вгору, коли позицій багато.
    #
    # Перше число — номер, дата й платник (ближче до шапки). Друге —
    # реквізити й таблиця (ближче до платника). Замовник попросив: на
    # дванадцять позицій SOLARIS виходив розтягнутим, підпис ліз до
    # підвалу, а між шапкою, платником і реквізитами стояли порожні смуги.
    # До чотирьох позицій бланк як в оригіналі; далі підтягуємо поступово,
    # на дванадцяти й більше — повністю.
    squeeze: tuple[float, float] = (0.0, 0.0)

    # Наскільки нижче за table_bottom може закінчитись таблиця, щоб
    # печатка й підпис ще не налізли на підвал. 0 означає «не стежити».
    fit_bottom: float = 0.0


# Праве поле сторінки. Те саме, яким закінчується таблиця в їхніх
# бланках: далі починається край аркуша.
MARGIN = 9.2


def _hex(value: str) -> Color:
    return HexColor("#" + value.lstrip("#"))


# Посилання й пошта всередині рядка. Шукаємо саме так, бо в реквізитах
# вони стоять не окремим рядком, а після підпису: «E-mail: finance@…».
_LINK = re.compile(r"(https?://\S+|www\.\S+|[\w.+-]+@[\w-]+\.[\w.]+)")
_BLUE = HexColor("#1155CC")


# ─────────────────────────── BAND ───────────────────────────
#
# Демо-бланк з картинковою шапкою й підвалом: номенклатура або одна
# позиція, сума прописом під таблицею, печатка під кутом.

BAND = Profile(
    page=(596.0, 842.0),
    face="Calibri",
    images=(
        Image.flat("header.png", 0.0, 785.0, 596.0, 57.0),
        Image.flat("footer.png", 0.0, 0.0, 596.0, 36.0),
        Image("stamp.png", 107.768, -34.808, 34.808, 107.768, 289.35, 85.42),
        Image.flat("signature.png", 248.85, 79.01, 137.25, 91.57),
    ),
    title="Invoice #:",
    title_at=Block(x=29.2, top=61.9, step=0, size=14, bold=True),
    number_at=Block(x=158.2, top=60.6, step=0, size=11, bold=True),
    date_at=Block(x=29.2, top=84.1, step=0, size=10, bold=True),
    value_x=158.2,
    client_title="Invoice to:",
    client_title_at=Block(x=273.0, top=61.9, step=0, size=14, bold=True),
    client_label="",
    client_at=Block(x=273.0, top=83.7, step=11.0, size=8),
    client_width=300.0,
    columns=(
        Column("no", 14.8, 27.8, "#"),
        Column("desc", 42.6, 314.2, "DESCRIPTION", align="left"),
        Column("cost", 356.8, 58.5, "UNIT COST"),
        Column("qty", 415.3, 45.0, "QUANTITY"),
        Column("total", 460.3, 120.0, "TOTAL, {currency}"),
    ),
    head_top=274.1, head_height=28.5, body_top=302.6,
    total_height=24.0, table_bottom=642.4,
    head_color="2F6FD6", row_color="FFFFFF", total_color="2F6FD6",
    head_note="VAT not applicable", row_border="BFBFBF",
    total_label="TOTAL, {currency}",
    payment_title="Payment info:",
    payment_at=Block(x=29.2, top=171.4, step=0, size=12, bold=True),
    payment_lines_at=Block(x=29.2, top=188.4, step=11.0, size=8),
    bank_at=Block(x=273.0, top=170.0, step=11.0, size=8),
    payment_rule=False,
    words_at=Block(x=120.0, top=651.4, step=0, size=10, bold=True),
    notices=("Please check the payment details carefully before paying "
             "this invoice.",),
    notices_at=Block(x=28.3, top=665.5, step=11.0, size=9, bold=True),
    footnote_at=Block(x=28.3, top=676.5, step=11.0, size=9, bold=True),
    extra="Thank you for your business.",
    extra_at=Block(x=49.3, top=698.5, step=0, size=9, bold=True),
    director_at=Block(x=49.3, top=720.4, step=0, size=11, bold=True),
    director_line_at=Block(x=237.4, top=741.8, step=0, size=11, bold=True),
    sign_rule_at=Block(x=244.3, top=720.4, step=0, size=11),
    sign_rule="___________________________",
    director_title="{name}",
    desc_step=11.0, desc_size=8.0, item2_step=11.0, item2_size=8.0,
    item2_bold=False, first_bold=False,
)

PROFILES: dict[str, Profile] = {"band": BAND}




# ─────────────────────────── малюнок ───────────────────────────


class Sheet:
    """Полотно з координатами від верху сторінки.

    Макет обміряний згори вниз — так його й читають. Переводити кожне
    число в координати PDF руками означає помилитись у тому, яке саме
    число ми зараз перевертаємо.
    """

    def __init__(self, pdf: canvas.Canvas, profile: Profile) -> None:
        self.pdf = pdf
        self.p = profile
        self.ink = _hex(profile.ink)

    def _font(self, block: Block) -> str:
        face = block.face or self.p.face
        return f"{face}-Bold" if block.bold else face

    def line(self, block: Block, text: str, *, top: float | None = None,
             color: Color | None = None, size: float | None = None,
             align: str = "left", width: float = 0.0) -> None:
        """Один рядок. `top` перекриває початок блоку, решта з блоку."""
        if not text:
            return
        y = self.p.page[1] - (block.top if top is None else top) - (
            size or block.size)
        self.pdf.setFont(self._font(block), size or block.size)
        self.pdf.setFillColor(color or self.ink)
        if align == "left" and block.align != "left":
            align, width = block.align, width or block.width
        if align == "center":
            self.pdf.drawCentredString(block.x + width / 2, y, text)
        elif align == "right":
            self.pdf.drawRightString(block.x + width, y, text)
        else:
            self.pdf.drawString(block.x, y, text)

    def rich(self, block: Block, text: str, top: float) -> None:
        """Рядок, у якому посилання й пошта сині з підкресленням.

        У їхніх реквізитах сайт і пошта виділені — це не прикраса: саме
        на них дивиться контрагент, коли шукає, куди писати. Чорний
        суцільний блок ховає їх серед номерів рахунків.
        """
        y = self.p.page[1] - top - block.size
        x = block.x
        font = self._font(block)
        self.pdf.setFont(font, block.size)
        for piece in _LINK.split(text):
            if not piece:
                continue
            width = pdfmetrics.stringWidth(piece, font, block.size)
            if _LINK.fullmatch(piece):
                self.pdf.setFillColor(_BLUE)
                self.pdf.drawString(x, y, piece)
                self.pdf.setStrokeColor(_BLUE)
                self.pdf.setLineWidth(0.4)
                self.pdf.line(x, y - 1.2, x + width, y - 1.2)
            else:
                self.pdf.setFillColor(self.ink)
                self.pdf.drawString(x, y, piece)
            x += width

    def block(self, block: Block, lines: list[str], *,
              color: Color | None = None) -> float:
        """Стовпчик рядків. Повертає, де він закінчився."""
        top = block.top
        for text in lines:
            self.line(block, text, top=top, color=color)
            top += block.step
        return top

    def box(self, x: float, top: float, width: float, height: float,
            color: str) -> None:
        self.pdf.setFillColor(_hex(color))
        self.pdf.rect(x, self.p.page[1] - top - height, width, height,
                      stroke=0, fill=1)

    def image(self, folder: Path, item: Image) -> None:
        path = folder / item.file
        if not path.is_file():
            # Відсутня картинка не привід не видати рахунок: контрагенту
            # потрібні цифри, а печатку можна долити наступним разом.
            # Але мовчати не можна — інакше документ без печатки поїде й
            # ніхто цього не помітить.
            log.error("banner.image_missing", file=str(path))
            return
        self.pdf.saveState()
        self.pdf.transform(item.a, item.b, item.c, item.d, item.e, item.f)
        # Одиничний квадрат: саму геометрію вже задала матриця.
        self.pdf.drawImage(ImageReader(str(path)), 0, 0, width=1, height=1,
                           mask="auto")
        self.pdf.restoreState()


# Відступ між міткою й значенням («Invoice #:  VTX…») і між стовпчиками
# реквізитів. Обидва — у пунктах, на око як у їхніх бланках.
LABEL_GAP = 12.0
COLUMN_GAP = 8.0
# Поле від правого краю аркуша для правого стовпчика реквізитів.
PAGE_MARGIN = 24.0


def value_column(p: Profile, s) -> float:
    """Де починається колонка значень: за довшою з міток плюс відступ."""
    title = pdfmetrics.stringWidth(p.title, s._font(p.title_at), p.title_at.size)
    date = pdfmetrics.stringWidth("Date:", s._font(p.date_at), p.date_at.size)
    return max(p.title_at.x + title, p.date_at.x + date) + LABEL_GAP


def wrap(text: str, width: float, face: str, size: float) -> list[str]:
    """Розбити рядок по ширині колонки. Міряємо шрифтом, а не символами."""
    out: list[str] = []
    for paragraph in (text or "").splitlines():
        words, line = paragraph.split(), ""
        for word in words:
            probe = f"{line} {word}".strip()
            if line and pdfmetrics.stringWidth(probe, face, size) > width:
                out.append(line)
                line = word
            else:
                line = probe
        out.append(line)
    return out


def money(value: Decimal, decimal: str = ",") -> str:
    """7179 → «7 179,00». Пробіл між тисячами, роздільник із профілю."""
    whole, _, cents = f"{Decimal(value):.2f}".partition(".")
    return f"{int(whole):,}".replace(",", " ") + f"{decimal}{cents}"


# ───────────────────────── сума прописом ─────────────────────────

_ONES = ("zero one two three four five six seven eight nine ten eleven "
         "twelve thirteen fourteen fifteen sixteen seventeen eighteen "
         "nineteen").split()
_TENS = ("", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy",
         "eighty", "ninety")
_SCALE = ((1_000_000_000, "billion"), (1_000_000, "million"), (1_000, "thousand"))


def _under_thousand(n: int) -> list[str]:
    out: list[str] = []
    if n >= 100:
        out += [_ONES[n // 100], "hundred"]
        n %= 100
    if n >= 20:
        out.append(_TENS[n // 10] + (f"-{_ONES[n % 10]}" if n % 10 else ""))
    elif n:
        out.append(_ONES[n])
    return out


def in_words(value: Decimal, currency: str) -> str:
    """«14850.00 USD» → «Fourteen thousand eight hundred fifty USD 00 cents».

    Рядок іде в документ, який читає контрагент, і в їхніх рахунках він
    написаний саме так: сума словами, код валюти, далі копійки цифрами.
    Копійки цифрами не наша примха — так у всіх трьох їхніх зразках.
    """
    whole = int(Decimal(value))
    cents = int((Decimal(value) - whole) * 100)

    if whole == 0:
        parts = ["zero"]
    else:
        parts, rest = [], whole
        for size, name in _SCALE:
            if rest >= size:
                parts += _under_thousand(rest // size) + [name]
                rest %= size
        parts += _under_thousand(rest) if rest else []

    text = " ".join(parts)
    return f"{text[:1].upper()}{text[1:]} {currency} {cents:02d} cents"


def _up(block: Block | None, by: float) -> Block | None:
    return None if block is None or not by else replace(block, top=block.top - by)


def _squeezed(p: Profile, draft: Draft) -> Profile:
    """Профіль із блоками, підтягнутими вгору під довгу номенклатуру.

    table_bottom не чіпаємо навмисно: таблиця починається вище, отже й
    закінчується вище, і все під нею (сума прописом, підпис, печатка)
    підіймається разом з нею.
    """
    top_max, mid_max = p.squeeze
    if not (top_max or mid_max):
        return p
    rows = len(_rows(draft, p.decimal))
    k = min(max((rows - 4) / 8, 0.0), 1.0)
    if not k:
        return p
    up_top, up_mid = top_max * k, mid_max * k

    # Реквізити не мають налізти на платника: у нього буває більше рядків,
    # ніж в оригіналі. Між ними лишаємо щонайменше 20 пунктів.
    c = p.client_at
    lines = 1 + sum(len(wrap(raw, p.client_width, c.face or p.face, c.size))
                    for raw in (draft.client_details or "").splitlines()
                    if raw.strip())
    if p.payment_at is not None:
        client_end = c.top - up_top + lines * c.step
        up_mid = max(min(up_mid, p.payment_at.top - client_end - 20.0), 0.0)

    return replace(
        p,
        title_at=_up(p.title_at, up_top),
        number_at=_up(p.number_at, up_top),
        date_at=_up(p.date_at, up_top),
        client_title_at=_up(p.client_title_at, up_top),
        client_at=_up(p.client_at, up_top),
        payment_at=_up(p.payment_at, up_mid),
        payment_lines_at=_up(p.payment_lines_at, up_mid),
        bank_at=_up(p.bank_at, up_mid),
        head_top=p.head_top - up_mid,
        body_top=p.body_top - up_mid,
    )


def draw(draft: Draft, folder: Path) -> bytes:
    """Скласти PDF за профілем компанії."""
    import io

    fonts()
    p = _squeezed(PROFILES[draft.company.layout], draft)

    buf = io.BytesIO()
    pdf = canvas.Canvas(buf, pagesize=p.page)
    s = Sheet(pdf, p)

    # ── шапка й фон ────────────────────────────────────────────────────
    #
    # Водяний знак малюємо до таблиці, печатку й підпис — після: один має
    # лишитись під текстом, інші лягти поверх нього.
    # Підвал теж тут: він стоїть унизу сторінки й ні з чим не
    # перетинається, а малювати його першим простіше, ніж памʼятати про
    # нього окремо.
    #
    # Доти його не малювали зовсім. У профілях KR, ARC і SOLARIS
    # footer.png був прописаний, файл лежав на місці — і не з'являвся в
    # жодному рахунку: у цьому переліку його просто забули. Унизу їхніх
    # бланків смуга логотипів партнерів, і наші рахунки виходили без неї.
    for item in p.images:
        if item.file in ("header.png", "watermark.png", "footer.png"):
            s.image(folder, item)

    # ── номер, дата, платник ───────────────────────────────────────────
    s.line(p.title_at, p.title)
    if p.value_x:
        # Мітка ліворуч, значення окремою колонкою — так у VERTEX.
        #
        # Колонка значень — одразу за довшою з міток («Invoice #:» чи
        # «Date:»), а не на зафіксованій позиції з оригіналу. Позиція з
        # оригіналу стояла далеко праворуч, і номер із датою відривались
        # від своїх підписів: замовник попросив підтягнути ближче. Далі
        # за позицію з оригіналу колонка не відсувається ніколи.
        x = min(p.value_x, value_column(p, s))
        s.line(p.date_at, "Date:")
        s.line(replace(p.number_at, x=x), draft.number)
        s.line(Block(x=x, top=p.date_at.top + 0.5, step=0,
                     size=p.number_at.size, bold=True,
                     face=p.number_at.face),
               f"{draft.issued_on:%d.%m.%Y}")
    else:
        s.line(p.number_at, f"Number: {draft.number}")
        s.line(p.date_at, f"Date: {draft.issued_on:%d.%m.%Y}")

    if p.client_title and p.client_title_at is not None:
        s.line(p.client_title_at, p.client_title)
    lines = ([p.client_label.strip(), draft.client_name]
             if p.label_own_line else [f"{p.client_label}{draft.client_name}"])
    for raw in (draft.client_details or "").splitlines():
        lines += wrap(raw, p.client_width,
                      p.client_at.face or p.face, p.client_at.size)
    s.block(p.client_at, [ln for ln in lines if ln.strip()])

    # ── реквізити ── (до таблиці: якщо низ переїде на другий аркуш,
    # реквізити мають лишитись на першому)
    if p.payment_at is not None:
        s.line(p.payment_at, p.payment_title)
    if p.payment_at is not None and p.payment_rule:
        # Підкреслення заголовка є в їхньому документі. Дрібниця, але
        # саме з таких дрібниць складається «схоже на наш бланк».
        w = pdfmetrics.stringWidth(p.payment_title, "Arial-Bold",
                                   p.payment_at.size)
        y = p.page[1] - p.payment_at.top - p.payment_at.size - 1.2
        pdf.setStrokeColor(s.ink)
        pdf.setLineWidth(0.5)
        pdf.line(p.payment_at.x, y, p.payment_at.x + w, y)
    if p.payment_lines_at is not None:
        # Набір реквізитів ділиться порожнім рядком: усе до нього —
        # лівий стовпчик (компанія), усе після — правий (банк). Так
        # влаштовано в VERTEX; де другого стовпчика немає, порожнього
        # рядка в наборі теж немає, і ділити нічого.
        raw = (draft.preset.notes or "").split("\n\n", 1)
        left = [ln for ln in raw[0].splitlines() if ln.strip()]
        right = ([ln for ln in raw[1].splitlines() if ln.strip()]
                 if len(raw) > 1 else [])

        # Лівий стовпчик не має залазити на правий. Довга адреса («Flat
        # Flat 1 10 Sample Road, London, England, E1 1…») у MERIDIAN йшла
        # одним рядком і лягала поверх «Bank name» у сусідній колонці.
        # Тепер рядок переноситься на ширину свого стовпчика.
        limit = ((p.bank_at.x - p.payment_lines_at.x - COLUMN_GAP)
                 if right and p.bank_at is not None else 0.0)
        top = p.payment_lines_at.top
        for note in left:
            parts = (wrap(note, limit, s._font(p.payment_lines_at),
                          p.payment_lines_at.size) if limit else [note])
            for part in parts:
                s.rich(p.payment_lines_at, part, top)
                top += p.payment_lines_at.step

        if right and p.bank_at is not None:
            # Правий стовпчик — до правого краю сторінки з полем. Адреса
            # банку в ARC і SOLARIS («1 North Wall Quay, International
            # Financial Services Centre (IFSC), Dublin 1, Ireland») інакше
            # виходила за край аркуша й обрізалась.
            edge = p.page[0] - p.bank_at.x - PAGE_MARGIN
            top = p.bank_at.top
            for note in right:
                for part in wrap(note, edge, s._font(p.bank_at), p.bank_at.size):
                    s.rich(p.bank_at, part, top)
                    top += p.bank_at.step

    # ── таблиця ────────────────────────────────────────────────────────
    end = _table(s, p, draft, folder)
    # Зсув може бути й відʼємним, тобто вгору.
    #
    # Спершу тут стояло max(0, …) з міркування «рахунок на одну позицію
    # має виглядати як оригінал, а не піднятись». Міркування вірне, та
    # оригінал у кожного макета свій: у KR його знято з рахунка на
    # сімнадцять позицій. Рахунок на одну позицію через це лишався з
    # піваркуша порожнечі між таблицею й підписом, а в їхньому
    # однопозиційному оригіналі підпис стоїть одразу під таблицею.
    #
    # Підняти безпечно: усе під таблицею їде на ту саму величину, на яку
    # таблиця вкоротилась, тому відстань від таблиці до першого рядка під
    # нею зберігається — хоч там одна позиція, хоч двадцять.
    shift = (end - p.table_bottom) if p.table_bottom else 0.0

    # Позицій так багато, що навіть стиснуті рядки не дають місця під
    # підпис: усе, що під таблицею, переносимо на другий аркуш, під ту
    # саму шапку. Таблиця з підсумком лишається цілою на першому.
    _, low = _tail(p, draft, folder)
    if p.table_bottom and low + shift > _floor(p, folder) + 0.5:
        pdf.showPage()
        for item in p.images:
            if item.file in ("header.png", "footer.png"):
                s.image(folder, item)
        heads = [p.page[1] - (im.f) for im in p.images
                 if im.file == "header.png"]
        first, _ = _tail(p, draft, folder)
        shift = (max(heads) if heads else 40.0) + 40.0 - first

    # ── сума прописом і застереження ───────────────────────────────────
    if p.words_at is not None:
        s.line(p.words_at, in_words(draft.total, draft.preset.currency),
               top=p.words_at.top + shift,
               align="right", width=p.page[0] - p.words_at.x - 21.6)
    if p.footnote_at is not None and draft.footnote:
        for n, line in enumerate(wrap(draft.footnote,
                                      p.page[0] - p.footnote_at.x - 45,
                                      "Arial-Bold", p.footnote_at.size)):
            s.line(p.footnote_at, line,
                   top=p.footnote_at.top + shift + n * p.footnote_at.step)
    if p.notices_at is not None:
        top = p.notices_at.top + shift
        for text in p.notices:
            for line in wrap(text, p.page[0] - p.notices_at.x - 45,
                             "Arial-Bold", p.notices_at.size):
                s.line(p.notices_at, line, top=top)
                top += p.notices_at.size * 1.25
            top += p.notices_at.step - p.notices_at.size * 1.25
    if p.sign_rule_at is not None:
        s.line(p.sign_rule_at, p.sign_rule, top=p.sign_rule_at.top + shift)

    # ── підпис і печатка ───────────────────────────────────────────────
    if p.extra and p.extra_at is not None:
        s.line(p.extra_at, p.extra, top=p.extra_at.top + shift)
    if p.director_at is not None:
        s.line(p.director_at, p.director_title.format(name=draft.company.name),
               top=p.director_at.top + shift)
    if p.director_line_at is not None:
        # Імʼя директора не має вилізти за поле сторінки.
        #
        # Воно єдине в бланку, чия довжина нічим не обмежена: назву
        # компанії й реквізити видно в довіднику, а імʼя буває і в три
        # слова, і в пʼять. У MERIDIAN воно доходило до 590,9 при ширині
        # 596 — пʼять пунктів до краю, і довше вже різалося б.
        #
        # Тому: не влазить — притискаємо до правого поля. Росте вліво,
        # у порожнє місце між рискою й краєм, а не за сторінку.
        blk = p.director_line_at
        name = draft.company.director_line
        wide = pdfmetrics.stringWidth(
            name, s._font(blk), blk.size) if name else 0.0
        if blk.align == "left" and blk.x + wide > p.page[0] - MARGIN:
            s.line(replace(blk, x=p.page[0] - MARGIN, align="right", width=0.0),
                   name, top=blk.top + shift)
        else:
            s.line(blk, name, top=blk.top + shift)
    for item in p.images:
        if item.file in ("stamp.png", "signature.png"):
            # Печатка й підпис їдуть разом із підписним блоком: у PDF
            # вісь дивиться вгору, тому зсув віднімається.
            s.image(folder, replace(item, f=item.f - shift))

    pdf.showPage()
    pdf.save()
    return buf.getvalue()


_INK: dict[str, list[tuple[float, float]]] = {}


def _ink(path: Path) -> list[tuple[float, float]]:
    """Точки, де в картинці є щось видиме, у частках (u вправо, v вгору).

    Печатка й підпис лежать у PNG із прозорими полями, а печатка ще й
    кругла й повернута. Рахувати від країв файла означало б вважати їх
    більшими, ніж вони є, і переносити низ на другий аркуш без потреби.
    """
    key = str(path)
    if key not in _INK:
        pts = [(0.0, 0.0), (1.0, 0.0), (0.0, 1.0), (1.0, 1.0)]
        try:
            from PIL import Image as _Pil
            n = 64
            im = _Pil.open(path).convert("RGBA").resize((n, n))
            px = im.load()
            got = [((x + 0.5) / n, 1 - (y + 0.5) / n)
                   for y in range(n) for x in range(n)
                   if px[x, y][3] > 24 and min(px[x, y][:3]) < 230]
            if got:
                pts = got
        except Exception:  # noqa: BLE001
            pass
        _INK[key] = pts
    return _INK[key]


def _span(item: Image, page_h: float, folder: Path | None) -> tuple[float, float]:
    """Верх і низ видимої частини картинки, у пунктах від верху аркуша."""
    pts = (_ink(folder / item.file) if folder
           else [(0.0, 0.0), (1.0, 0.0), (0.0, 1.0), (1.0, 1.0)])
    ys = [item.f + u * item.b + v * item.d for u, v in pts]
    return page_h - max(ys), page_h - min(ys)


def _floor(p: Profile, folder: Path | None = None) -> float:
    """Нижче цієї лінії під таблицею нічого не малюємо: там підвал."""
    h = p.page[1]
    foot = [_span(im, h, folder)[0] for im in p.images
            if im.file == "footer.png"]
    return (min(foot) if foot else h - 14.0) - 6.0


def _tail(p: Profile, draft: Draft,
          folder: Path | None = None) -> tuple[float, float]:
    """Що стоїть під таблицею: (перший верх, найнижчий низ) без зсуву.

    Рахується за тими самими блоками, які потім малює draw: сума
    прописом, примітки, підпис, імʼя директора, печатка й підпис.
    """
    h = p.page[1]
    tops: list[float] = []
    lows: list[float] = []

    def blk(b, lines: int = 1, step: float = 0.0):
        if b is None:
            return
        tops.append(b.top)
        lows.append(b.top + b.size * 1.3 + max(lines - 1, 0) * (step or b.step))

    blk(p.words_at)
    if p.footnote_at is not None and draft.footnote:
        n = len(wrap(draft.footnote, p.page[0] - p.footnote_at.x - 45,
                     "Arial-Bold", p.footnote_at.size))
        blk(p.footnote_at, n)
    if p.notices_at is not None and p.notices:
        n = sum(len(wrap(t, p.page[0] - p.notices_at.x - 45, "Arial-Bold",
                         p.notices_at.size)) for t in p.notices)
        tops.append(p.notices_at.top)
        lows.append(p.notices_at.top + n * p.notices_at.size * 1.25
                    + (len(p.notices) - 1) * p.notices_at.step)
    blk(p.sign_rule_at)
    if p.extra:
        blk(p.extra_at)
    blk(p.director_at)
    blk(p.director_line_at)
    for im in p.images:
        if im.file in ("stamp.png", "signature.png"):
            top, low = _span(im, h, folder)
            tops.append(top)
            lows.append(low)
    return (min(tops) if tops else p.table_bottom,
            max(lows) if lows else p.table_bottom)


def _end_max(p: Profile, draft: Draft, folder: Path | None = None) -> float:
    """Найнижче місце, де може закінчитись таблиця, щоб низ влазив."""
    if p.fit_bottom:
        return p.table_bottom + p.fit_bottom
    _, low = _tail(p, draft, folder)
    return _floor(p, folder) - (low - p.table_bottom)


def _table(s: Sheet, p: Profile, draft: Draft, folder: Path) -> None:
    """Шапка таблиці, дві позиції й підсумок."""
    # ── шапка ──
    def head_at(head_top: float) -> None:
        for col in p.columns:
            s.box(col.x, head_top, col.width, p.head_height, p.head_color)
        for col in p.columns:
            # Підпис колонки стоїть по центру її висоти, а не по верху: у
            # «TOTAL, EUR» під ним ще дрібний рядок про ПДВ, і вирівнювання
            # по верху розвело б підписи на різні рівні.
            top = head_top + (p.head_height - 8) / 2
            if col.key == "total" and p.head_note:
                top = head_top + 7.7
            s.line(Block(x=col.x + (5 if col.align == "left" else 0),
                         top=top, step=0, size=8, bold=True),
                   col.label.format(currency=draft.preset.currency),
                   color=_hex(p.head_text), align=col.align, width=col.width)
            if col.key == "total" and p.head_note:
                s.line(Block(x=col.x, top=head_top + 20.7, step=0, size=6,
                             bold=True),
                       p.head_note, color=_hex(p.head_text),
                       align="center", width=col.width)

    head_at(p.head_top)

    # ── позиції ──
    rows = _rows(draft, p.decimal)
    laid = []
    for i, (desc, qty, cost, total) in enumerate(rows, start=1):
        last = i == len(rows)
        size = p.item2_size if last else p.desc_size
        step = p.item2_step if last else p.desc_step
        bold = p.item2_bold if last else False
        wrapped: list[str] = []
        for raw in desc.splitlines():
            wrapped += wrap(raw, p.columns[1].width - 12,
                            "Arial-Bold" if bold else "Arial", size)
        laid.append((i, last, size, step, bold, wrapped, qty, cost, total))

    # Скільки місця під рядки, щоб підпис і печатка не залізли на підвал.
    #
    # Доти рядок мав сталу висоту, і на чотирнадцяти позиціях SOLARIS
    # печатка лягала на смугу логотипів унизу. Тепер, якщо рядки не
    # влазять, бот зменшує поля всередині рядка (не шрифт): спершу вони
    # 11 пунктів, найменше 4.
    pad = None
    if p.table_bottom:
        # Скільки місця під рядки: щоб сума прописом, підпис і печатка не
        # налізли на підвал. Для SOLARIS межа задана руками (fit_bottom),
        # для решти рахується з того, що стоїть під таблицею (20.11: на
        # 16 позиціях ARC низ ішов за край аркуша).
        bands = p.total_height + (p.vat_height if p.vat_label else 0.0)
        room = _end_max(p, draft, folder) - bands - p.body_top
        text = sum(len(w) * st for _, _, _, st, _, w, *_ in laid)
        natural = sum(max(len(w) * st + 11.0, 20.0)
                      for _, _, _, st, _, w, *_ in laid)
        if laid and natural > room:
            pad = max((room - text) / len(laid), 4.0)

    # Позицій більше, ніж уміщає аркуш навіть зі стиснутими рядками:
    # таблиця продовжується на наступному аркуші під тією ж шапкою
    # колонок (20.11). Рядки тоді звичайної висоти.
    floor = _floor(p, folder)
    bands = p.total_height + (p.vat_height if p.vat_label else 0.0)
    tight = sum(len(w) * st + (pad if pad is not None else 11.0)
                for _, _, _, st, _, w, *_ in laid)
    paged = bool(p.table_bottom) and p.body_top + tight + bands > floor
    if paged:
        pad = None
    gap = p.body_top - p.head_top
    heads = [p.page[1] - im.f for im in p.images if im.file == "header.png"]
    cont_head = (max(heads) if heads else 40.0) + 30.0

    def next_sheet() -> float:
        s.pdf.showPage()
        for item in p.images:
            if item.file in ("header.png", "footer.png"):
                s.image(folder, item)
        head_at(cont_head)
        return cont_head + gap

    top = p.body_top
    for i, last, size, step, bold, wrapped, qty, cost, total in laid:
        if paged and top + max(len(wrapped) * step + 11.0, 20.0) > floor:
            top = next_sheet()
        if pad is None:
            height = max(len(wrapped) * step + 11.0, 20.0)
            lift = 7.3
        else:
            height = len(wrapped) * step + pad
            # Текст по центру рядка, як у звичайному рядку на 11 пунктів
            # поля (там він стоїть на 7,3 від верху).
            lift = pad / 2 + 1.8

        for col in p.columns:
            if col.fill and not p.row_border:
                s.box(col.x, top, col.width, height, p.row_color)
        if p.row_border:
            # Білі рядки з тонкою рамкою — так у VERTEX. Рамка по
            # кожній колонці окремо, а не одна на рядок: між колонками
            # в їхньому бланку теж є лінія.
            s.pdf.setStrokeColor(_hex(p.row_border))
            s.pdf.setLineWidth(0.5)
            for col in p.columns:
                s.pdf.rect(col.x, p.page[1] - top - height, col.width, height,
                           stroke=1, fill=0)

        s.line(Block(x=p.columns[0].x, top=top + lift, step=0, size=8,
                     bold=False),
               str(i), align="center", width=p.columns[0].width)

        text_top = top + lift
        for n, line in enumerate(wrapped):
            s.line(Block(x=p.columns[1].x + 5.3, top=text_top, step=0,
                         size=size,
                         bold=bold or (n == 0 and not last and p.first_bold)),
                   line)
            text_top += step

        middle = top + height / 2 - 4.0
        values = {"qty": qty, "cost": cost, "total": total}
        for col in p.columns:
            if col.key in values:
                s.line(Block(x=col.x, top=middle, step=0, size=8, bold=True),
                       values[col.key], align="center", width=col.width)
        top += height

    # ── підсумок ──
    cur = draft.preset.currency
    left = p.columns[0].x
    width = p.columns[-2].x + p.columns[-2].width - left
    value = p.columns[-1]

    def band(top: float, height: float, label: str, amount: str) -> None:
        s.box(left, top, width, height, p.total_color)
        s.box(value.x, top, value.width, height, p.total_color)
        colour = _hex(p.head_text) if p.total_color != p.row_color else None
        s.line(Block(x=left, top=top + (height - 9) / 2, step=0, size=9,
                     bold=True),
               label, color=colour, align="right", width=width - 6)
        s.line(Block(x=value.x, top=top + (height - 9) / 2, step=0, size=9,
                     bold=True),
               amount, color=colour, align="center", width=value.width)

    if paged and top + bands > floor:
        top = next_sheet()

    # Рядок ПДВ є не в кожному макеті, але там, де він є, він завжди
    # нульовий: компанії замовника ПДВ не нараховують. Прибрати його
    # означало б зробити документ несхожим на попередні.
    if p.vat_label:
        band(top, p.vat_height, p.vat_label.format(currency=cur),
             f"0{p.decimal}00")
        top += p.vat_height

    band(top, p.total_height, p.total_label.format(currency=cur),
         money(draft.total, p.decimal))
    return top + p.total_height


def _qty(value) -> str:
    """12 → «12», 12.5 → «12,5». Зайвий нуль у кількості тільки заважає."""
    from decimal import Decimal
    v = Decimal(value)
    if v == v.to_integral_value():
        return str(int(v))
    return f"{v:f}".rstrip("0").rstrip(".").replace(".", ",")


def _rows(draft: Draft, decimal: str = ",") -> list[tuple[str, str, str, str]]:
    """Позиції рахунка так, як вони стоять у документі.

    Три випадки, і вибирає між ними довідник, а не код. Номенклатура —
    те, що вписав оператор рядками. Дві позиції — години реклами плюс
    бюджет, пораховані з суми. Одна — весь рахунок одним рядком.
    """
    if draft.lines:
        return [(ln.name, _qty(ln.quantity), money(ln.cost, decimal),
                 money(ln.total, decimal)) for ln in draft.lines]

    c = draft.company
    if not (c.item_2 or "").strip():
        return [(c.item_1, "1", money(draft.total, decimal),
                 money(draft.total, decimal))]
    return [
        (c.item_1, f"{draft.quantity} hours", money(c.hourly_rate, decimal),
         money(draft.item_1, decimal)),
        (c.item_2, "1", money(draft.item_2, decimal),
         money(draft.item_2, decimal)),
    ]
