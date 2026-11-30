#!/usr/bin/env python3
"""Кроки «Продажа БН» і «Прием Payoneer»: ланцюжок, ролі, записи.

Перевіряється не бот — для нього потрібен Telegram, — а те, що ламається
мовчки: порядок кроків, хто чий, і чи закривається крок тим способом,
яким картка обіцяє його закрити.

Найдорожча помилка тут — крок, який картка пропонує закрити кнопкою, а
рушій чекає тексту (або навпаки). Зовні це «натиснув, нічого не
сталося», і шукати таке доводиться в логах.

Запуск: python3 scripts/check_outbank.py
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "packages"))


def load(path: Path, name: str) -> types.ModuleType:
    """Виконати модуль без Python 3.11: StrEnum зʼявився саме там.

    Той самий прийом, що в check_flow.py: перевірки ходять і на Маці, і
    на хості сервера, а там інша версія Python, ніж у контейнері.
    """
    src = path.read_text(encoding="utf-8").replace(
        "from enum import StrEnum",
        "from enum import Enum\n\n\nclass StrEnum(str, Enum):\n    pass\n")
    holder = types.ModuleType(name)
    holder.__name__ = name
    sys.modules[name] = holder
    exec(compile(src, str(path), "exec"), holder.__dict__)
    return holder


enums = load(ROOT / "packages/fxcore/enums.py", "fxcore.enums")
flow = load(ROOT / "packages/fxcore/flow.py", "fxcore.flow")
OperationType = enums.OperationType
StaffRole = enums.StaffRole

ok = True


def want(label: str, got, exp) -> None:
    global ok
    good = got == exp
    ok = ok and good
    print(("✓ " if good else "✗ ") + label)
    if not good:
        print("   отримано:", got, "\n   очікували:", exp)


class Deal:
    """Рівно стільки заявки, скільки бачить рушій кроків."""

    def __init__(self, op):
        self.operation_type = op
        self.requisites = {}


# ── ланцюжок «Продажа БН» ────────────────────────────────────────────
#
# Порядок узятий з переписки й має значення. Питати гаманець до того, як
# клієнт прислав інвойс, означає збирати USDT на операцію, якої ще
# немає; а закривати операцію на відправці означає не знати, чи гроші
# дійшли — у чатах про це питають окремо щоразу.
OUT = flow.FLOWS[OperationType.OUT_BANK]
want("кроків сім", len(OUT), 7)
want("порядок кроків", [s.code for s in OUT],
     ["company", "wallet", "client_invoice", "await_usdt",
      "payout", "proof", "client_ok"])

want("компанію й тариф пише оператор",
     (OUT[0].actor, bool(OUT[0].writes), OUT[0].button),
     (StaffRole.OPERATOR, True, ""))
want("гаманець пише оператор — одразу після компанії, до інвойса",
     (OUT[1].code, OUT[1].actor, bool(OUT[1].writes)),
     ("wallet", StaffRole.OPERATOR, True))
want("інвойс відзначає саппорт",
     (OUT[2].actor, OUT[2].writes, bool(OUT[2].button)),
     (StaffRole.SUPPORT, "", True))
want("підтвердження клієнта закриває саппорт",
     (OUT[6].actor, bool(OUT[6].button)), (StaffRole.SUPPORT, True))

# ── крок або кнопка, або запис, але не обидва й не жодного ───────────
#
# Крок без кнопки й без запису нічим не закрити: заявка стала б у нього
# назавжди, і зовні це виглядало б як зависання бота.
for name, steps in (("Прием БН", flow.FLOWS[OperationType.IN_BANK]),
                    ("Продажа БН", OUT)):
    for s in steps:
        want(f"{name} · «{s.code}» має рівно один спосіб закритися",
             bool(s.button) != bool(s.writes), True)

# ── Payoneer іде тим самим ланцюжком ─────────────────────────────────
want("Прием Payoneer = Прием БН без тарифу й інвойсу (+ свої реквізити)",
     flow.FLOWS[OperationType.IN_BANK][2:] == flow.FLOWS[OperationType.IN_UAH][1:],
     True)

# ── проходження ланцюжка ─────────────────────────────────────────────
deal = Deal(OperationType.OUT_BANK)
want("починаємо з першого кроку", flow.current(deal).code, "company")

seen = []
while (step := flow.current(deal)) is not None:
    seen.append(step.code)
    flow.advance(deal)
    if len(seen) > 20:
        break
want("ланцюжок проходиться до кінця", seen,
     ["company", "wallet", "client_invoice", "await_usdt",
      "payout", "proof", "client_ok"])
want("після останнього кроку операція пройдена", flow.done(deal), True)

# ── крок назад ───────────────────────────────────────────────────────
back = flow.back(deal)
want("з кінця відкочуємось на останній крок", back.code, "client_ok")

# ── повторювані ──────────────────────────────────────────────────────
#
# USDT приходить частинами, гаманець дають двічі — це з переписки.
# Повтор не має рухати позначку кроку вперед.
d2 = Deal(OperationType.OUT_BANK)
for _ in range(4):
    flow.advance(d2)          # дійшли до payout
want("стоїмо на виплаті", flow.current(d2).code, "payout")
want("повторити можна гаманець і USDT",
     sorted(s.code for s in flow.passed(d2)), ["await_usdt", "wallet"])

# ── незнайомий тип не отримує кроків ─────────────────────────────────
#
# Решта типів працює як раніше: немає опису — немає кроків, картка
# лишається звичайною. Інакше додавання типу в enum мовчки ламало б
# роботу по ньому.
want("неописаний тип лишається без кроків",
     flow.steps(Deal(OperationType.OUT_ZL)), ())


# ── картка мусить казати правду про те, як закрити крок ──────────────
#
# Найдорожча помилка тут не падіння. Картка пропонує закрити крок
# кнопкою, а рушій чекає тексту — зовні це «натиснув, нічого не
# сталося», і шукати таке доводиться в логах.
src_cards = (ROOT / "services/bot/cards.py").read_text(encoding="utf-8")

ns: dict = {"flow": flow}
start = src_cards.index("def step_line(step)")
exec(compile(src_cards[start:src_cards.index("def render_support(")],
             "cards.step_line", "exec"), ns)
step_line = ns["step_line"]

want("крок-запис каже, що писати",
     "Напишите" in step_line(OUT[0]) and "компанию, её баланс и тариф"
     in step_line(OUT[0]), True)
want("крок-запис не каже «ждём оператора»",
     "ждём" in step_line(OUT[0]), False)
want("крок-подія без підказки каже, кого чекають",
     "ждём оператора" in step_line(next(s for s in OUT if s.code == "payout")), True)
want("інвойс клієнта: підказка просить PDF у картку",
     "PDF" in step_line(next(s for s in OUT if s.code == "client_invoice")), True)

# На кроці-записі в оператора не має бути ні кнопки кроку, ні рядка
# «⏳ Ждём оператора»: чекають якраз того, хто дивиться на картку.
kb = src_cards[src_cards.index("def operator_keyboard("):]
want("клавіатура оператора знає про крок-запис",
     "(step.writes or step.auto) and step.actor is StaffRole.OPERATOR" in kb,
     True)
want("і робить це ДО рядка «Ждём»",
     kb.index("(step.writes or step.auto) and step.actor")
     < kb.index('f"⏳ Ждём'), True)

# Крок видно на обох дошках: саппорт чекає на двох кроках із семи, а
# решту часу має бачити, де стоїть операція.
want("крок видно й на картці саппорта",
     "step_line(step)" in src_cards[src_cards.index("def render_support("):
                                    src_cards.index("def render_operator(")],
     True)

# ── прив'язка запису до заявки ───────────────────────────────────────
#
# Тут можна зробити тихо-неправильно: покласти реквізити в чужу
# операцію. Помітить це той, кому гроші прийдуть не туди.
src_op = (ROOT / "services/bot/handlers/opflow.py").read_text(encoding="utf-8")
rec = src_op[src_op.index("async def _maybe_record("):
             src_op.index("@router.message()")]

want("відповідь на картку шукається за її id",
     "_by_card(session, db_chat, parent.message_id)" in rec, True)
# Група операторів — вільний чат: у картку пишуть лише відповіддю на неї.
# Без відповіді бот нічого не записує й нічого не питає.
want("без відповіді на картку — нічого не записуємо",
     "if parent is None:\n        return False" in rec, True)
want("не питаємо «к какой заявке»", "_ask_which(" in rec, False)
want("і не шукаємо кандидатів самі", "_awaiting(" in rec, False)
want("файл відповіддю на картку — до заявки й сапорту",
     "files.add(deal, attached" in rec and "file=row" in rec, True)
# Здогадка «остання заявка, з якою ти щось робив» тут заборонена
# навмисно: саме вона одного разу покладе текст не туди.
for guess in ("last_", "latest", "recent", "watching_deal"):
    want(f"немає здогадки «{guess}»", guess in rec, False)

# Кандидатами можуть бути лише заявки, що чекають САМЕ запису: інакше
# звичайна розмова в групі почала б закривати кроки-події.
awaiting = src_op[src_op.index("async def _awaiting("):
                  src_op.index("ASK_SHOWN = ")]
want("кандидат — лише крок-запис", "step.writes" in awaiting, True)
want("найсвіжіші першими (раніше обрізались саме вони)",
     "reverse=True" in awaiting, True)
ask = src_op[src_op.index("async def _ask_which("):src_op.index("async def _ping(")]
want("у кнопці номер і клієнт", "titles.get(d.id)" in ask, True)
want("оператору — лише заявки, що в нього", "not deal.at_operator" in awaiting, True)

# ── запис доходить до картки й до другої сторони ─────────────────────
record = src_op[src_op.index("async def record("):
                src_op.index('@router.callback_query(F.data.startswith("rec:"))')]
want("запис лягає коментарем у картку", "add_comment(" in record, True)
want("крок-запис закривається записом", "_move(bot, session, deal" in record,
     True)
want("другу сторону пінгуємо", record.count("_ping(") >= 2, True)

# Пінг — рядком до наявної картки, а не новою карткою. Нова картка на
# кожен запис — це потік дублів, який ми вже одного разу прибирали.
ping = src_op[src_op.index("async def _ping("):]
ping = ping[:ping.index("\nasync def ", 10)]
want("пінг іде відповіддю на картку", "reply_to_message_id=card" in ping, True)
want("пінг не створює картку", "boards.sync" in ping, False)

# ── обробник підключений ─────────────────────────────────────────────
want("запит «до якої заявки» має обробник",
     '@router.callback_query(F.data.startswith("rec:"))' in src_op, True)
want("запис викликається з групового обробника",
     "_maybe_record(bot, session, message, staff" in src_op, True)

# ── картка розкладена на секції ───────────────────────────────────
#
# Замовник: «дуже зливається». Картку тепер збирає `_compose` із секцій
# через порожній рядок, а крок і задача стоять у цитаті. Якщо хтось
# знову допише рядок напряму в загальний список, секції зіллються назад
# — і нічого при цьому не впаде.
sup = src_cards[src_cards.index("def render_support("):
                src_cards.index("# Значок стану обрамляє причину")]
opr = src_cards[src_cards.index("def render_operator("):
                src_cards.index("def _proof_kind_ru(")]
want("картка сапорта збирається секціями", "return _compose(" in sup, True)
want("картка оператора збирається секціями", "return _compose(" in opr, True)
want("крок і задача — у цитаті",
     sup.count("_quote(") == 2 and opr.count("_quote(") == 2, True)
want("рядки не вставляються за номером позиції",
     "lines.insert(" in sup + opr, False)
want("цитата закривається",
     'f"<blockquote>{chr(10).join(lines)}</blockquote>"' in src_cards, True)

# ── передача ходу доходить до людини ─────────────────────────────
#
# Оператор записав крок, хід перейшов до сапорта — а в сапорта нічого:
# ні повідомлення, ні оновленої картки. Причин було дві. Кликали тільки
# тих, у кого роль сапорта в базі, а не тих, хто зараз працює сапортом
# (адміністратор із view_as лишався поза списком). І картку, відкриту в
# особистому чаті з ботом, ніхто не перемальовував — оновлювались лише
# дошки.
src_boards = (ROOT / "services/bot/boards.py").read_text(encoding="utf-8")
src_desk = (ROOT / "services/bot/desk.py").read_text(encoding="utf-8")
src_staff = (ROOT / "packages/fxcore/repositories/staff.py").read_text(
    encoding="utf-8")
want("кличемо за роллю, в якій людина працює",
     "staff_repo.acting_as(session, role)" in src_op
     and "s.acting is role" in src_staff, True)
want("відкриті картки в приваті оновлюються разом із дошками",
     "desk.refresh_cards(bot, session, deal)" in src_boards
     and "watching_deal(session, deal.id)" in src_desk, True)

# «Список заявок» — вихід із картки: спершу закрити, потім показати.
src_priv = (ROOT / "services/bot/handlers/private.py").read_text(
    encoding="utf-8")
tasks_key = src_priv[src_priv.index('    if action == "tasks":'):]
tasks_key = tasks_key[:tasks_key.index("return")]
want("«Список заявок» закриває відкриту картку",
     tasks_key.index("desk.close_card(") < tasks_key.index("desk.refresh("),
     True)

# ── файл до задачі доходить до дошки операторів ──────────────────
#
# Сапорт приклав інвойс до задачі, картка оператора написала «файл
# пришёл отдельным сообщением» — а файлу на дошці не було: він ішов лише
# в особисті чати тих, у кого в базі роль оператора.
src_esc = (ROOT / "services/bot/escalate.py").read_text(encoding="utf-8")
want("файл задачі йде на дошку операторів відповіддю на картку",
     "async def file_to_board(" in src_esc
     and "escalate.file_to_board(bot, session, deal," in src_priv, True)
after_sync = src_priv[src_priv.index("    await boards.sync(bot, session, deal)\n"
                                     "    await session.commit()\n\n"
                                     "    # Файл до задачі"):]
want("файл іде ПІСЛЯ оновлення картки, щоб стати під нею",
     "file_to_board" in after_sync[:1200], True)
want("задачу оператору отримують усі, хто працює оператором",
     "staff_repo.acting_as(session, StaffRole.OPERATOR)" in src_esc, True)
want("підпис до файлу стає текстом задачі",
     "message.caption" in src_priv, True)

# ── у групі після повного кола не лишається сміття ───────────────
#
# Пройшли Продажу БН від початку до кінця — і в групі операторів
# лишились: текст, уже записаний у картку; пінг «💬 … кошелек тест» на
# власну ж дошку; питання «подтверждение для клиента» з кнопкою
# «Отмена», хоча підтвердження вже пішло.
src_op = (ROOT / "services/bot/handlers/opflow.py").read_text(encoding="utf-8")
src_proof = (ROOT / "services/bot/handlers/proof.py").read_text(
    encoding="utf-8")
want("записаний у картку текст прибирається з групи",
     src_op.count("await _tidy(bot, message, deal, warn)") == 1, True)
want("пінг лише коли хід перейшов до іншої сторони",
     "nxt.actor is not staff.acting" in src_op, True)
want("того, хто зробив крок, не кличемо",
     "if person.tg_user_id == skip:" in src_op, True)
reply = src_proof[src_proof.index("async def on_operator_reply"):
                  src_proof.index("async def _offer(")]
want("відповідь на питання підтвердження прибирає саме питання",
     "state.prompt_msg_id" in reply and "clear_state" in reply, True)

# ── сапорт дізнається про зміну картки ───────────────────────────────
#
# Оператор видав реквізити для зарахування в «Принять БН — выдать кэш» —
# а сапорт, який має переслати їх клієнту, нічого не отримав: наступний
# хід був знову за оператором, і кликали лише його. Картка в приваті
# сапорта оновлювалась тихо.
import re as _re  # noqa: E402
src_op = (ROOT / "services/bot/handlers/opflow.py").read_text(encoding="utf-8")
calls = [src_op[m.start():].split("\n")[:3]
         for m in _re.finditer(r"await _move\(", src_op)]
want("кожен перехід кроку знає, хто його зробив (by=)",
     [c[0].strip()[:50] for c in calls if "by=" not in "\n".join(c)], [])
want("переходів кроку знайдено всі", len(calls) >= 7, True)
move = src_op[src_op.index("async def _move("):src_op.index("def _payin_keyboard(")]
want("крок оператора — сповіщення сапорту, навіть якщо далі знову оператор",
     "tell_support(bot, session, deal, title, skip=by)" in move
     and "mover is not StaffRole.SUPPORT" in move, True)
want("повторні реквізити теж сповіщають",
     move.index("tell_support") < move.index("nxt = flow.advance(deal)"), True)
src_proof2 = (ROOT / "services/bot/handlers/proof.py").read_text(encoding="utf-8")
src_priv2 = (ROOT / "services/bot/handlers/private.py").read_text(encoding="utf-8")
want("підтвердження клієнту й коментар оператора — теж сповіщення сапорту",
     "opflow.tell_support(" in src_proof2 and "opflow.tell_support(" in src_priv2,
     True)
want("сповіщення йде тому сапорту, що веде заявку, з кнопкою «Открыть»",
     '"_support_uid"' in src_op and 'callback_data=f"d:o:{deal.id}"' in src_op,
     True)

# ── список, картка, файли, задача ────────────────────────────────────
src_desk2 = (ROOT / "services/bot/desk.py").read_text(encoding="utf-8")
src_priv3 = (ROOT / "services/bot/handlers/private.py").read_text(encoding="utf-8")
want("у списку старі зверху, нові знизу (але з бази — найсвіжіші)",
     "list(reversed(deals))" in src_desk2, True)
opn = src_priv3[src_priv3.index("async def on_open("):
                src_priv3.index('@router.callback_query(F.data == "d:cancel")')]
_pl = (ROOT / "services/bot/paypal_live.py").read_text(encoding="utf-8")
want("PayPal: посилання відповіддю на платника береться, навіть якщо вже було в іншого",
     "if token in given and target is None:" in _pl, True)
_cards = (ROOT / "services/bot/cards.py").read_text(encoding="utf-8")
_opf = (ROOT / "services/bot/handlers/opflow.py").read_text(encoding="utf-8")
want("кнопка кроку: спільний крок бачать обидві ролі",
     "flow.may_press(step, role)" in _cards
     and "flow.may_press(step, StaffRole.OPERATOR)" in _cards, True)
want("PayPal: «✅ … оплатил» на картці сапорта, оператора й дошці",
     _cards.count("paid_buttons(deal)") >= 3 and 'callback_data=f"ppd:' in _cards, True)
want("PayPal: обробник ppd ставить позначку й кличе іншу сторону",
     'F.data.startswith("ppd:")' in _opf and 'payers[i]["paid_msg"] = -1' in _opf
     and "tell_support(" in _opf, True)
want("на кнопці кроку права — через may_press (on_step і on_again)",
     _opf.count("flow.may_press(step, role)") >= 2, True)
want("сапорт закрив спільний крок оператора — оператору пінг",
     'f"Саппорт отметил: {title}"' in _opf, True)
_pr = (ROOT / "services/bot/handlers/private.py").read_text(encoding="utf-8")
want("«+»: відповідь на картку в групі, відкрита картка в приваті, питання суми",
     _opf.count("oprecord.is_plus(body)") >= 2
     and "await opflow.plus(bot, session, deal, staff)" in _pr, True)
want("«+»: PayPal — відповіддю на платника зайшла вся його сума",
     "oprecord.is_plus(text) and row.reply_to_tg_id" in _pl, True)
_cs = (ROOT / "services/bot/client_say.py").read_text(encoding="utf-8")
want("клієнту: реквізити, гаманець моношрифтом, «получили»",
     "Реквизиты для оплаты:" in _cs and "<code>{body}</code>" in _cs
     and "Ждём ещё" in _cs and "Получили всю сумму" in _cs
     and "Получили остаток" in _cs, True)
want("клієнту: текст екранується (html.escape)", "html.escape(body.strip())" in _cs, True)
want("під карткою — «🗑 Удалить у клиента»",
     'callback_data=f"cs:del:{deal.id}:{msg_id}"' in _cs
     and 'F.data.startswith("cs:del:")' in _opf, True)
want("реквізити не дублюються коментарем, якщо пішли клієнту",
     _opf.index("client_say.say(bot, session, deal,\n                                client_say.text_for(client_say.PAYIN")
     < _opf.index('f"Реквизиты для зачисления:\\n{body.strip()}"'), True)
want("гаманець/реквізити Payoneer з картки — клієнту",
     "step.code in client_say.TO_CLIENT_STEPS" in _opf, True)
want("«получили» клієнту: сума, вся сума, «+»",
     _opf.count("client_say.money_text(deal,") >= 4, True)
want("борг: кнопки, обробники, «+» і число закривають борг",
     'F.data.startswith("debt:")' in _opf and 'F.data.startswith("rest:")' in _opf
     and "debt_buttons(deal" in _cards and "Долг клиента" in _cards
     and "oprecord.debt(deal) is not None and (part := _plain_amount(body))" in _opf, True)
want("інвойс клієнта файлом закриває крок (приват і група)",
     "files.INVOICE if invoice else files.COMMENT" in _pr
     and "files.INVOICE if invoice else files.COMMENT" in _opf, True)
want("інвойс клієнта йде оператору разом із задачею",
     "files.all_of(deal, files.INVOICE)" in
     (ROOT / "services/bot/escalate.py").read_text(encoding="utf-8"), True)
want("перед відправкою клієнту — чернетка з «✅ Отправить клиенту»",
     'callback_data=f"cs:ok:{deal.id}"' in _opf and "return PREVIEW" in _opf
     and "await preview(bot, session, deal, message.chat.id, client_say.PAYIN" in _opf
     and "opflow.PREVIEW" in _pr, True)
want("помилка розмітки не повторюється тричі з паузами",
     "can't parse entities" in (ROOT / "services/bot/notify.py").read_text(encoding="utf-8"),
     True)
_inv = (ROOT / "services/bot/handlers/invoice.py").read_text(encoding="utf-8")
want("Прием БН: рахунок із бота рахунків закриває крок «выставить инвойс»",
     "step.code == flow.INVOICE_OUT" in _inv and '"_resync"' in _inv
     and "resync.run(bot)" in (ROOT / "services/bot/main.py").read_text(encoding="utf-8"),
     True)
want("інвойс клієнту: показати PDF і відправити після «✅» (картка, група, бот рахунків)",
     _opf.count("await preview_file(") >= 1 and "opflow.preview_file(" in _pr
     and "opflow.preview_file(" in (ROOT / "services/bot/resync.py").read_text(encoding="utf-8")
     and '"_resync_file"' in _inv and 'draft["code"] == "invoice"' in _opf, True)
want("під карткою лише останній пінг, попередній прибирається",
     "key = f\"_ping_{board.value}\"" in _opf and "await notify.delete(bot, target, int(old))" in _opf, True)
want("«получили» не дублюється рядком під карткою",
     _opf.count('what="получили", note=False') >= 4 and "if not note:" in _cs, True)
want("реквізити клієнта, дані заздалегідь, пропускають свій крок",
     'nxt.code == "client_req"' in _opf and 'F.data.startswith("ecreq:")' in _opf
     and 'now.code != "client_req"' in _opf, True)
want("частина грошей: «Ждём остальное» / «Выплачено в долг» / «меньше по договорённости»",
     'callback_data=f"debt:{deal.id}"' in _opf
     and "Клиент заплатил меньше по договорённости" in _opf, True)
want("«Выплачено в долг» лише оператору й лише з реквізитами клієнта",
     "Сначала нужны реквизиты клиента для выплаты" in _opf
     and "Выплату делает оператор." in _opf, True)
want("реквізити й гаманець клієнта — оператору окремо моноширинним",
     _opf.count("await mono_to_operator(") >= 3 and "<code>{_html.escape(body.strip()" in _opf,
     True)
_bd = (ROOT / "services/bot/boards.py").read_text(encoding="utf-8")
_ah = _opf[_opf.index("async def auto_hand("):_opf.index("async def mono_to_operator(")]
want("заявка сама йде оператору, коли черга дійшла до його кроку",
     "await opflow.auto_hand(bot, session, deal)" in _bd
     and "step.actor is not StaffRole.OPERATOR" in _ah
     and "deal.at_operator" in _ah, True)
want("автопередача не повертає заявку, яку оператор віддав сапорту, і не чіпає паузу",
     "deal.back_to_support_at is not None" in _ah
     and "deal.status is not DealStatus.IN_PROGRESS" in _ah, True)
want("останній крок без боргу закриває заявку; борг закрито — теж",
     "await auto_close(bot, session, deal, by=by, mover=mover)" in _opf
     and "await auto_close(bot, session, deal, by=uid, mover=acting)" in _opf
     and "oprecord.debt(deal) is not None" in _opf[_opf.index("async def auto_close("):], True)
want("перша дія: «В работе» й ім'я на картці самі",
     "await _claim(session, deal, by, mover)" in _opf
     and "DealStatus.IN_PROGRESS" in _opf[_opf.index("async def _claim("):_opf.index("async def auto_close(")],
     True)
want("картка оператора згортається в підсумок, службове навколо прибирається",
     "cards.operator_summary(deal, title, notes) if finished" in _bd
     and "await purge(bot, deal)" in _bd, True)
want("службові повідомлення під карткою запам'ятовуються, щоб прибрати",
     _opf.count("boards.track(deal,") >= 4 and "boards.track(deal, board" in _cs
     and "boards.track(deal, board, msg_id)" in
     (ROOT / "services/bot/files.py").read_text(encoding="utf-8"), True)
want("автопередача лише після того, як сапорт узяв заявку (не «Новая»)",
     "deal.status is not DealStatus.IN_PROGRESS" in _ah
     and "DealStatus.NEW" not in _ah, True)
want("автозадача — лише дії оператора, без кроків сапорта",
     "text = auto_task_text(deal, step)" in _opf
     and "if s.actor is StaffRole.OPERATOR]" in _opf, True)
want("крок грошей: сума відповіддю на картку або в приваті записує, скільки зайшло",
     "await credit(bot, session, deal, staff, part, message.chat.id)" in _opf
     and "await opflow.credit(bot, session, deal, staff, part, message.chat.id)" in _pr,
     True)
want("підтвердження оплати (останній крок) теж закриває заявку",
     "await opflow.auto_close(bot, session, deal, by=query.from_user.id," in
     (ROOT / "services/bot/handlers/proof.py").read_text(encoding="utf-8"), True)
want("тариф/розрахунок із чату клієнта: groups → opflow.from_client_chat",
     "await opflow.from_client_chat(message.bot, session, db_chat," in
     (ROOT / "services/bot/handlers/groups.py").read_text(encoding="utf-8")
     and 'source="из чата клиента"' in _opf, True)
want("кроки тарифу можна пропустити кнопкою",
     'F.data.startswith("skip:")' in _opf and _cards.count("skip_buttons(deal,") >= 3,
     True)
want("інвойс клієнта (Продажа БН): кнопка просить PDF, PDF закриває крок",
     'step.asks == "client_inv"' in _opf and 'F.data.startswith("cinv:")' in _opf
     and "step.code in flow.FILE_STEPS" in _pr, True)
want("гроші заздалегідь: записуються, крок грошей потім пропускається сам",
     'F.data.startswith("emoney:")' in _opf and "(заранее)" in _opf
     and "oprecord.credited(deal) >= oprecord.expected(deal)" in _opf, True)
_pf = (ROOT / "services/bot/handlers/proof.py").read_text(encoding="utf-8")
want("файл відповіддю на картку — підтвердження лише на кроці підтвердження",
     '_skip("not_proof_step"' in _pf, True)
want("підтвердження вже пішло — крок підтвердження просто закривається",
     "📄 Подтверждение уже было отправлено клиенту" in _opf, True)
_fc = _opf[_opf.index("async def from_client_chat("):_opf.index("async def record(")]
want("тариф із чату на «Новой» заявці лише записується: не бере в роботу й не передає",
     "if deal.status is DealStatus.NEW:" in _fc and "_move(" not in _fc.split("if deal.status is DealStatus.NEW:")[1].split("return True")[0],
     True)
want("прибрану руками заявку бот оператору знову не передає",
     '"_no_auto_hand"' in _ah, True)
_rs = (ROOT / "packages/fxcore/services/resolver.py").read_text(encoding="utf-8")
want("новий запит з сумою при відкритій заявці в роботі — нова заявка",
     "async def _new_ask(" in _rs and "if new_ask:" in _rs
     and "new_ask=new_ask" in _rs, True)
want("новий запит шукаємо лише серед ще не прив'язаних повідомлень",
     "fresh = [i for i in ids if i not in linked]" in _rs, True)
want("наші дії в чаті клієнта: гаманець, «+ / сума», оплата інвойсу",
     "async def _chat_action(" in _opf and "_WALLET_RX" in _opf, True)
want("Payoneer: інвойси клієнта з чату й з картки; «Оплачиваем» пропускається, якщо все оплачено",
     "async def invoices_from_client(" in _opf and "_paid_total(deal) >= deal.to_amount" in _opf
     and "opflow.invoices_from_client(" in
     (ROOT / "services/bot/handlers/groups.py").read_text(encoding="utf-8"), True)
want("гаманець клієнта з чату — реквізити для виплати й оператору моноширинним",
     "async def wallet_from_client(" in _opf and "opflow.wallet_from_client(" in
     (ROOT / "services/bot/handlers/groups.py").read_text(encoding="utf-8"), True)
want("PayPal: «💰 … зашло» кнопкою записує суму й кличе на виплату",
     'F.data.startswith("ppg:")' in _opf and 'payers[i]["got"] = payers[i]["amount"]' in _opf,
     True)
want("без нових слів клієнта (лише розрахунок наших) заявка не створюється й не міняється",
     "async def _client_spoke(" in _rs and "if not spoke:" in _rs
     and 'log.info("resolver.skip_staff_only"' in _rs, True)
want("вибір заявки: картка на місці списку, без посилань у браузер",
     "into=query.message.message_id" in opn and "query.answer(url=" not in opn, True)
_st = src_priv3[src_priv3.index("async def on_start("):src_priv3.index("async def _ask_admins(")]
want("/start d<id>: прибирає команду й список до картки",
     _st.index("notify.delete(bot, message.chat.id, message.message_id)")
     < _st.index("row.list_msg_id = None") < _st.index("desk.open_card("), True)
want("список не з'являється знову під відкритою карткою",
     "staff.card_msg_id is not None and staff.list_msg_id is None" in src_desk2,
     True)
med = src_priv3[src_priv3.index("async def on_media("):
                src_priv3.index("async def _file_to_deal(")]
want("файл при відкритій картці не відкидається — іде до заявки",
     "staff.card_deal_id" in med and "_file_to_deal(" in med
     and "не знает, к какой" not in med, True)
task = src_priv3[src_priv3.index('    elif state.kind == "task":'):
                 src_priv3.index('    elif state.kind == "field":')]
want("задачу можна міняти: оператор отримує «Задачу изменили»",
     "edited=had_task" in task, True)
want("до задачі можна докладати кілька файлів",
     "files.add(" in task and "new_files=new_files" in task, True)
src_adm = (ROOT / "services/bot/handlers/admin.py").read_text(encoding="utf-8")
unst = src_adm[src_adm.index("async def cmd_unstaff("):]
want("режим перевірки скидає кеш своїх і після коміту",
     unst.index("await session.commit()") < unst.index("staff_repo.invalidate()"),
     True)

print("\nПІДСУМОК:", "усе зійшлося" if ok else "Є РОЗБІЖНОСТІ")
sys.exit(0 if ok else 1)
