"""«Побути клієнтом» більше не знищує доступ.

/fx_unstaff існує для перевірки системи від імені клієнта: поки людина в
списку своїх, її повідомлення в клієнтських чатах не стають заявками, і
перевірити розпізнавання неможливо.

Раніше команда просто видаляла рядок із таблиці. Поки роль була
властивістю чату, це нічого не коштувало. Відколи роль у людини, той
самий рядок тримає ще й доступ — і команда для тесту почала забирати
права назавжди.

Тому окремий прапорець: людина лишається собою й зі своєю роллю, але її
повідомлення тимчасово рахуються клієнтськими.
"""

from alembic import op
import sqlalchemy as sa

revision = "023"
down_revision = "022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tg_staff", sa.Column(
        "acts_as_client", sa.Boolean, nullable=False, server_default="false"))


def downgrade() -> None:
    op.drop_column("tg_staff", "acts_as_client")
