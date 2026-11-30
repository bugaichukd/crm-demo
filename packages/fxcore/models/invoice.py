"""Виставлені інвойси. Наш власний журнал замість чужої таблиці."""

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from fxcore.models.base import Base


class Invoice(Base):
    __tablename__ = "invoices"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)

    # Номер іде контрагенту в призначенні платежу, тому він унікальний і
    # незмінний. Скасований рахунок номер не звільняє.
    number: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)

    company_code: Mapped[str] = mapped_column(String(16), nullable=False)
    issued_on: Mapped[date] = mapped_column(Date, nullable=False)

    client_name: Mapped[str] = mapped_column(String(255), nullable=False)
    client_address: Mapped[str] = mapped_column(Text, nullable=False, default="")

    total: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)

    # Позиції номенклатури — ті самі рядки, які надруковані в документі.
    #
    # Доти тут не було нічого, і «Переделать» на такому рахунку мовчки
    # перетворювало десять ліцензій Microsoft на «186 годин × 59»: номер
    # той самий, сума та сама, документ інший. Контрагент отримував би
    # другий файл під тим самим номером і з іншим змістом.
    #
    # Зберігаємо як є, а не посиланням на щось: рахунок має лишатись
    # відтворюваним і через рік, коли довідник уже інший.
    lines: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    currency: Mapped[str] = mapped_column(String(8), nullable=False)

    # Видалення заявки не стирає рахунок: він уже пішов контрагенту й
    # існує поза нашою базою.
    deal_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("deals.id", ondelete="SET NULL"))

    created_by: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    file_path: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    # Слід переробки. Рахунок із помилкою перескладається під тим самим
    # номером, старий файл замінюється — і без цих трьох полів такий
    # рахунок не відрізнити від звичайного.
    redone_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    redone_by: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    redone_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    def __repr__(self) -> str:
        return f"<Invoice {self.number} {self.total} {self.currency}>"


class InvoicePreset(Base):
    """Збережений набір реквізитів: валюта й текст блоку «Notes / Terms».

    Чому в базі, а не в companies.yml. Той файл редагує людина в nano, і
    бот, який його переписує, стер би коментарі, а при одночасній правці
    зіпсував би файл цілком. База ж і так резервується разом із рештою
    даних, і сапорт нічого не відкриває на сервері.

    Чому текст одним полем, а не сім колонок під отримувача, банк, SWIFT
    і решту. Такі колонки тут були, і три справжні рахунки замовника їх
    поховали: у доларовому сім рядків із Routing і Account type, у
    першому євровому шість із IBAN і BIC, у другому євровому чотири, де
    немає ні назви банку, ні адреси, зате перший рядок просто «EUR».
    Схема під це була б не точністю, а здогадкою.
    """

    __tablename__ = "invoice_presets"
    __table_args__ = (
        # Назва і є тим, що відрізняє один набір від іншого: саме її
        # сапорт бачить на кнопці. Повторне збереження під тією ж назвою
        # не плодить дублікат, а оновлює вміст — так виправляється описка
        # в номері рахунка.
        UniqueConstraint("company_code", "label", name="uq_invoice_presets"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    company_code: Mapped[str] = mapped_column(String(16), nullable=False)

    label: Mapped[str] = mapped_column(String(64), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False)
    notes: Mapped[str] = mapped_column(Text, nullable=False)

    # Хто зберіг і коли ним востаннє скористались. Перше потрібне, щоб
    # було в кого спитати про сумнівний набір, друге — щоб найчастіші
    # реквізити стояли в меню першими, а забуті опускались донизу.
    created_by: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    uses: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)

    def __repr__(self) -> str:
        return f"<InvoicePreset {self.company_code} {self.label}>"
