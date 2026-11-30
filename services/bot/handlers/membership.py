"""Бота додали в чат або прибрали звідти.

До цього моменту поява бота в новому чаті була невидимою: він реєструвався
лише тоді, коли хтось напише повідомлення, а до того ні в логах, ні на
дошці не було жодного сліду. При підключенні тридцяти клієнтських чатів це
означає тридцять здогадок — додали чи ні, адміном чи ні, побачить він
переписку чи мовчатиме через privacy mode.

Тому кожна поява одразу лишає слід у двох місцях: рядок у лозі й коротке
повідомлення на дошці сапортів із id чату та тим, що ще треба зробити.

У сам клієнтський чат бот при цьому не пише нічого — там його присутність
має лишатись непомітною.
"""

from aiogram import Bot, Router
from aiogram.types import ChatMemberUpdated
from sqlalchemy.ext.asyncio import AsyncSession

from fxcore.enums import ChatRole
from fxcore.logging import get_logger
from fxcore.repositories import chat as chat_repo
from fxcore.repositories import staff as staff_repo
from services.bot import cards, notify, routing

log = get_logger("bot.membership")

router = Router(name="membership")

# Статуси, за яких бот справді в чаті
PRESENT = {"member", "administrator", "creator"}
GONE = {"left", "kicked", "restricted"}


@router.my_chat_member()
async def on_membership(event: ChatMemberUpdated, session: AsyncSession,
                        bot: Bot) -> None:
    chat = event.chat
    old = event.old_chat_member.status
    new = event.new_chat_member.status
    who = event.from_user.full_name if event.from_user else "—"

    if chat.type == "private":
        return                       # приватний діалог із ботом — не чат роботи

    if new in GONE:
        log.warning("bot.removed_from_chat", chat=chat.id, title=chat.title,
                    by=who, status=new)
        await _tell_board(bot, session,
                          f"⛔️ Бота убрали из «{chat.title}»\n"
                          f"<code>{chat.id}</code> · {who}")
        return

    if new not in PRESENT or old in PRESENT:
        # підвищення прав усередині чату — не поява; але про адмінство
        # варто сказати, бо саме його найчастіше забувають видати
        if new == "administrator" and old == "member":
            log.info("bot.promoted", chat=chat.id, title=chat.title, by=who)
            await _tell_board(bot, session,
                              f"✅ Бот стал админом в «{chat.title}»")
        return

    is_admin = new == "administrator"
    db_chat = await chat_repo.upsert(
        session,
        tg_chat_id=chat.id,
        title=chat.title or str(chat.id),
        chat_type=chat.type,
    )
    await session.commit()

    log.warning("bot.added_to_chat", chat=chat.id, title=chat.title, by=who,
                admin=is_admin, chat_type=chat.type,
                role=db_chat.role.value, enabled=db_chat.is_enabled)

    await _tell_board(bot, session, _summary(chat, db_chat, is_admin, who))


def _summary(chat, db_chat, is_admin: bool, who: str) -> str:
    """Що саме лишилось зробити з цим чатом.

    Список коротких «зроби це» замість «бот доданий»: сама подія нічого
    не вирішує, а забуті кроки — рівно ті, через які потім здається, що
    бот зламався.
    """
    lines = [
        f"➕ <b>Бот добавлен в «{chat.title}»</b>",
        f"<code>{chat.id}</code> · добавил: {who}",
        "",
    ]
    # Дошка сапорта чи операторів — не клієнтський чат. Роль у неї вже
    # стоїть з /fx_role і при повторному додаванні не скидається, тож
    # заявок звідси бот не збирає. Писати «заявки попадут на доску» й
    # радити /fx_off тут означало лякати людину на рівному місці.
    if db_chat.role is not ChatRole.CLIENT:
        board = ("доска операторов" if db_chat.role is ChatRole.OPERATOR
                 else "доска саппорта")
        lines.append(f"Это {board}: сюда приходят карточки, заявки отсюда "
                     f"бот не собирает. Ничего делать не нужно.")
        if not is_admin:
            lines.append("Сделайте бота <b>администратором</b> с правом "
                         "удалять сообщения, иначе он не сможет убирать "
                         "за собой служебные сообщения.")
        return "\n".join(lines)
    # Чат уже работает: роль «клиент» и сбор включаются сами. Список ниже —
    # только то, что бот сделать за человека не может.
    todo = []
    if not is_admin:
        todo.append("• сделать <b>администратором</b> с правом удалять сообщения")
    if not cards.supports_links(chat.id):
        todo.append("• это обычная группа, поэтому кнопка «В чат» "
                    "работать не будет. Чтобы починить: Настройки группы, "
                    "потом История чата, потом Видимая")

    if todo:
        lines.append("<b>Осталось:</b>")
        lines.extend(todo)
    else:
        lines.append("✅ Работает: заявки из этого чата попадут на доску.")

    lines.append("<i>Если этот чат не клиентский, наберите в нём "
                 "/fx_off, и бот перестанет из него читать.</i>")
    return "\n".join(lines)


async def _tell_board(bot: Bot, session: AsyncSession, text: str) -> None:
    """Повідомити своїх, що бота кудись додали чи звідкись прибрали.

    Раніше це йшло на дошку сапортів. Дошки-групи вимкнені, і без запасного
    адресата новина зникла б зовсім — а це саме та новина, через яку бот
    може мовчки почати читати чужий чат або перестати читати робочий.

    Тому за відсутності дошки пишемо адміністраторам особисто.
    """
    if board := await routing.board_id(session, ChatRole.SUPPORT):
        await notify.send(bot, board, text, None, "membership")
        return

    for admin in await staff_repo.admins(session):
        await notify.send(bot, admin.tg_user_id, text, None, "membership")
