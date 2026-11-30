"""Власні співробітники в Telegram.

Окрема легка таблиця, а не `users`: та вимагає email і пароля, бо створена
під веб-інтерфейс. Тут потрібне лише одне — відрізнити своїх від клієнта
в спільному чаті, і вимагати заради цього реєстрації безглуздо.
"""

from datetime import datetime

from sqlalchemy.dialects.postgresql import ENUM
from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, String, text
from sqlalchemy.orm import Mapped, mapped_column

from fxcore.enums import StaffRole
from fxcore.models.base import Base


staff_role_enum = ENUM(StaffRole, name="staff_role", create_type=False)


class TgStaff(Base):
    __tablename__ = "tg_staff"

    tg_user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str | None] = mapped_column(String(255))
    # у якому чаті-дошці вперше побачили — щоб було що дивитись,
    # якщо когось записало помилково
    seen_in_chat_id: Mapped[int | None] = mapped_column(BigInteger)

    # Роль людини. NONE — бачить лише «доступа нет»: приватний діалог
    # відкриває будь-хто, і знайти бота ще не означає мати права.
    role: Mapped[StaffRole] = mapped_column(
        staff_role_enum, nullable=False, server_default=StaffRole.NONE.value
    )
    # Її постійне повідомлення-таблиця та обраний фільтр.
    list_msg_id: Mapped[int | None] = mapped_column(BigInteger)
    list_filter: Mapped[str | None] = mapped_column(String(32))
    # Хто видав доступ. Питання «звідки в нього права» виникає рівно тоді,
    # коли шукати відповідь уже пізно.
    approved_by: Mapped[int | None] = mapped_column(BigInteger)

    # Режим перевірки: людина лишається своєю, але її повідомлення в
    # клієнтських чатах рахуються клієнтськими. Інакше перевірити
    # розпізнавання від імені клієнта неможливо — свої в сигнал не йдуть.
    acts_as_client: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )

    # Тимчасово подивитись очима іншої ролі. Ставить лише адміністратор
    # і лише собі.
    #
    # Просто перевидати собі роль не можна: видача ролей доступна
    # адміністраторам, і адміністратор, який зробив себе оператором,
    # позбавляє себе права зробити себе адміністратором назад. Двері
    # зачиняються зсередини, ключ лишається ззовні — рівно те, що вже
    # сталось із /fx_unstaff.
    #
    # Тому справжня роль не чіпається взагалі: view_as впливає на те, що
    # людина бачить і чим може працювати, і не впливає на те, чи може
    # вона це вимкнути.
    view_as: Mapped[StaffRole | None] = mapped_column(staff_role_enum)

    # Відкрита картка. Окремо від staff_state навмисно: там живе питання,
    # яке бот щойно поставив, і воно змінюється всередині роботи з тією
    # самою карткою. В одному полі вони затирали одне одного.
    # Нагадування, яке зараз висить у неї в діалозі. Одне на людину:
    # нове замінює попереднє, інакше за день їх набирається шістнадцять.
    remind_msg_id: Mapped[int | None] = mapped_column(BigInteger)

    # Коли нагадування пішло востаннє. Потрібне, щоб перезапуск бота не
    # перетворювався на ще один пінг: сторож починає роботу з повного
    # обходу, а в день оновлень їх десяток.
    remind_sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True))

    card_msg_id: Mapped[int | None] = mapped_column(BigInteger)
    card_deal_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("deals.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )

    @property
    def acting(self) -> StaffRole:
        """Роль, у якій людина зараз працює.

        Питання «що їй показати» і «що їй можна назавжди» — різні. Перше
        відповідає ця властивість, друге — role. Перевірки прав мають
        дивитись саме на role, інакше режим перегляду стане способом
        собі ж щось заборонити.
        """
        return self.view_as or self.role

    def __repr__(self) -> str:
        return f"<TgStaff {self.tg_user_id} {self.name!r}>"
